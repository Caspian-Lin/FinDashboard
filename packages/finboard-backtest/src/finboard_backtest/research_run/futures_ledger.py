"""交易所结算价驱动的研究账本。仅由冻结行情回放调用。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal

from finboard_data.futures_inputs import FuturesExecutionDaily, FuturesTradingStatus

from .contracts import (
    LedgerSnapshot,
    RebalanceInstruction,
    ResearchConstraintViolationError,
    ResearchFill,
    ResearchFillAction,
    ResearchOrder,
    ResearchOrderStatus,
    ResearchPosition,
    ResearchPositionSide,
)

ZERO = Decimal()
ONE = Decimal(1)
CENT = Decimal("0.01")
BPS = Decimal("10000")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def signed_position_side(quantity: int) -> ResearchPositionSide:
    return ResearchPositionSide.LONG if quantity > 0 else ResearchPositionSide.SHORT


def settlement_exit_date(row: FuturesExecutionDaily) -> date:
    if row.delivery_start_date is not None:
        return min(row.delivery_start_date, row.last_trade_date)
    return row.last_trade_date


@dataclass(slots=True)
class _Holding:
    quantity: int
    cost: Decimal
    mark: Decimal
    margin: Decimal = ZERO
    notional: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class FuturesLimits:
    gross: Decimal
    per_contract: Decimal
    per_exchange: Decimal
    margin: Decimal
    participation: Decimal


@dataclass(slots=True)
class FuturesLedger:
    """现金含已占用保证金, 保证金单列为其中的受限部分。"""

    cash: Decimal
    positions: dict[str, _Holding] = field(default_factory=dict)
    realized: dict[tuple[str, ResearchPositionSide], Decimal] = field(default_factory=dict)
    fees: Decimal = ZERO
    slippage: Decimal = ZERO
    shortfall: Decimal = ZERO

    def quantity(self, symbol: str) -> int:
        position = self.positions.get(symbol)
        return position.quantity if position is not None else 0

    def mark_to_exchange(self, rows: Mapping[str, FuturesExecutionDaily]) -> None:
        for symbol, position in self.positions.items():
            row = rows.get(symbol)
            if row is None:
                raise ResearchConstraintViolationError(f"futures_settlement_missing: {symbol}")
            if row.trade_date >= settlement_exit_date(row):
                raise ResearchConstraintViolationError(
                    f"futures_delivery_unresolved: {symbol} {row.trade_date}"
                )
            self._book(symbol, position.quantity, row.settlement_price, position.mark, row)
            position.mark = row.settlement_price
            position.notional = row.settlement_price * abs(position.quantity) * row.multiplier
            position.margin = money(
                row.settlement_price * abs(position.quantity) * row.multiplier * row.margin_rate
            )
        if self.cash <= 0:
            raise ResearchConstraintViolationError("futures_nonpositive_equity")
        if self.margin > self.cash:
            raise ResearchConstraintViolationError("futures_margin_call_not_modelled")

    def _book(
        self,
        symbol: str,
        quantity: int,
        price: Decimal,
        reference: Decimal,
        row: FuturesExecutionDaily,
    ) -> None:
        side = signed_position_side(quantity)
        gain = money((price - reference) * quantity * row.multiplier)
        self.realized[symbol, side] = self.realized.get((symbol, side), ZERO) + gain
        self.cash += gain

    @property
    def margin(self) -> Decimal:
        return sum((item.margin for item in self.positions.values()), ZERO)

    def snapshots(
        self, rows: Mapping[str, FuturesExecutionDaily]
    ) -> tuple[tuple[ResearchPosition, ...], LedgerSnapshot]:
        positions: list[ResearchPosition] = []
        keys = set(self.realized)
        keys.update(
            (symbol, signed_position_side(item.quantity)) for symbol, item in self.positions.items()
        )
        for symbol, side in sorted(keys):
            current = self.positions.get(symbol)
            held = (
                current
                if current is not None and side is signed_position_side(current.quantity)
                else None
            )
            row = rows.get(symbol)
            positions.append(
                ResearchPosition(
                    symbol,
                    side,
                    Decimal(abs(held.quantity)) if held else ZERO,
                    held.cost if held else ZERO,
                    row.settlement_price if row else ZERO,
                    ZERO,
                    self.realized.get((symbol, side), ZERO),
                    ZERO,
                    held.margin if held else ZERO,
                )
            )
        ledger = LedgerSnapshot(
            cash=self.cash,
            market_value=ZERO,
            margin_used=self.margin,
            realized_pnl=sum(self.realized.values(), ZERO),
            unrealized_pnl=ZERO,
            equity=self.cash,
            fees_paid=self.fees,
            tax_paid=ZERO,
            slippage_paid=self.slippage,
            fill_shortfall=self.shortfall,
        )
        return tuple(positions), ledger

    def record_fill(
        self,
        *,
        row: FuturesExecutionDaily,
        quantity: int,
        direction: int,
        opening: bool,
        price: Decimal,
        fee: Decimal,
        slip: Decimal,
    ) -> None:
        symbol = row.symbol
        self.cash -= fee
        self.fees += fee
        self.slippage += slip
        if opening:
            holding = self.positions.get(symbol)
            if holding is None:
                self.positions[symbol] = _Holding(
                    quantity * direction,
                    price,
                    price,
                    money(price * quantity * row.multiplier * row.margin_rate),
                    price * quantity * row.multiplier,
                )
                return
            before = abs(holding.quantity)
            after = before + quantity
            holding.cost = (holding.cost * before + price * quantity) / after
            holding.mark = (holding.mark * before + price * quantity) / after
            holding.quantity += quantity * direction
            holding.margin += money(price * quantity * row.multiplier * row.margin_rate)
            holding.notional += price * quantity * row.multiplier
            return
        holding = self.positions[symbol]
        self._book(symbol, direction * quantity, price, holding.mark, row)
        before = abs(holding.quantity)
        if quantity == before:
            del self.positions[symbol]
        else:
            holding.quantity -= quantity * direction
            holding.margin = money(holding.margin * (before - quantity) / before)
            holding.notional = holding.notional * (before - quantity) / before


@dataclass(frozen=True, slots=True)
class FuturesOrderIntent:
    symbol: str
    current: int
    desired: int
    opening: bool
    direction: int

    @property
    def action(self) -> ResearchFillAction:
        if self.direction > 0:
            return ResearchFillAction.OPEN_LONG if self.opening else ResearchFillAction.CLOSE_LONG
        return ResearchFillAction.OPEN_SHORT if self.opening else ResearchFillAction.CLOSE_SHORT


def plan_orders(
    ledger: FuturesLedger, targets: Mapping[str, int]
) -> tuple[FuturesOrderIntent, ...]:
    closes: list[FuturesOrderIntent] = []
    opens: list[FuturesOrderIntent] = []
    for symbol in sorted(set(targets) | set(ledger.positions)):
        current = ledger.quantity(symbol)
        desired = targets.get(symbol, 0)
        for direction in (1, -1):
            before = max(current * direction, 0)
            after = max(desired * direction, 0)
            if after < before:
                closes.append(FuturesOrderIntent(symbol, before, after, False, direction))
            if after > before:
                opens.append(FuturesOrderIntent(symbol, before, after, True, direction))
    return (*closes, *opens)


def contract_product(symbol: str) -> tuple[str, str]:
    contract, exchange = symbol.split(".")
    return (contract.rstrip("0123456789"), exchange)


def _opening_limit(
    ledger: FuturesLedger,
    row: FuturesExecutionDaily,
    price: Decimal,
    limits: FuturesLimits,
    rate: Decimal,
    fixed: Decimal,
) -> int:
    per_lot_margin = price * row.multiplier * row.margin_rate
    lot_value = price * row.multiplier
    per_lot_fee = lot_value * rate + fixed + CENT
    held = ledger.positions.get(row.symbol)
    existing = price * abs(held.quantity) * row.multiplier if held else ZERO
    same_market = contract_product(row.symbol)[1]
    exchange_gross = existing + sum(
        (
            item.notional
            for code, item in ledger.positions.items()
            if code != row.symbol and contract_product(code)[1] == same_market
        ),
        ZERO,
    )
    gross = existing + sum(
        (item.notional for code, item in ledger.positions.items() if code != row.symbol),
        ZERO,
    )
    # 已持有的其他合约按上次结算估值, 避免读到尚未开市市场的未来价格。
    return int(
        max(
            ZERO,
            min(
                (ledger.cash - ledger.margin) / (per_lot_margin + per_lot_fee),
                (ledger.cash * limits.margin - ledger.margin)
                / (per_lot_margin + per_lot_fee * limits.margin),
                (ledger.cash * limits.per_contract - existing)
                / (lot_value + per_lot_fee * limits.per_contract),
                (ledger.cash * limits.per_exchange - exchange_gross)
                / (lot_value + per_lot_fee * limits.per_exchange),
                (ledger.cash * limits.gross - gross) / (lot_value + per_lot_fee * limits.gross),
            ),
        )
    )


def match_next_open(
    ledger: FuturesLedger,
    *,
    references: Mapping[str, FuturesExecutionDaily],
    execution_rows: Mapping[str, FuturesExecutionDaily],
    intents: tuple[FuturesOrderIntent, ...],
    decision_at: datetime,
    decision_key: str,
    slippage_bps: Decimal,
    limits: FuturesLimits,
    fee_multiplier: Decimal,
) -> tuple[tuple[RebalanceInstruction, ...], tuple[ResearchOrder, ...], tuple[ResearchFill, ...]]:
    instructions: list[RebalanceInstruction] = []
    orders: list[ResearchOrder] = []
    fills: list[ResearchFill] = []
    used: dict[str, int] = {}

    def queue_key(entry: tuple[int, FuturesOrderIntent]) -> tuple[datetime, bool, int]:
        index, order = entry
        row = execution_rows.get(order.symbol)
        return (row.session_open_at if row is not None else decision_at, order.opening, index)

    # 市场开盘时间可能相差一晚, 早开市的订单不能使用随后平仓腾出的保证金。
    for index, intent in sorted(enumerate(intents), key=queue_key):
        symbol = intent.symbol
        reference = references[symbol]
        requested = abs(intent.desired - intent.current)
        instruction_id = f"RR-I-{decision_key}-{index}"
        order_id = f"RR-O-{decision_key}-{index}"
        unit = reference.settlement_price * reference.multiplier
        reasons = "增加具体合约头寸" if intent.opening else "减少或移出具体合约头寸"
        instructions.append(
            RebalanceInstruction(
                instruction_id,
                symbol,
                intent.action,
                Decimal(intent.desired),
                Decimal(intent.current),
                Decimal(intent.desired - intent.current),
                1,
                money(unit * requested),
                reasons,
            )
        )
        row = execution_rows.get(symbol)
        quantity, reason = _matchable_quantity(
            ledger,
            intent,
            row,
            reference,
            decision_at,
            requested,
            used.get(symbol, 0),
            limits.participation,
        )
        fill = None
        if quantity and row is not None and row.open is not None:
            buy = (intent.direction > 0) == intent.opening
            factor = ONE + (slippage_bps / BPS if buy else -slippage_bps / BPS)
            rounding = ROUND_CEILING if buy else ROUND_FLOOR
            tick = row.tick_size
            price = (row.open * factor / tick).to_integral_value(rounding=rounding) * tick
            if price <= ZERO or price < row.lower_limit or price > row.upper_limit:
                quantity, reason = 0, "slippage_outside_price_limits"
            else:
                rate = (
                    row.open_fee_rate if intent.opening else row.close_fee_rate
                ) * fee_multiplier
                fixed = (
                    row.open_fee_per_lot if intent.opening else row.close_fee_per_lot
                ) * fee_multiplier
                if intent.opening:
                    allowed = _opening_limit(ledger, row, price, limits, rate, fixed)
                    quantity = min(quantity, allowed)
                    if quantity == 0:
                        reason = "opening_exposure_or_margin_unavailable"
                if quantity:
                    fee = money((price * row.multiplier * rate + fixed) * quantity)
                    slip = money(abs(price - row.open) * quantity * row.multiplier)
                    ledger.record_fill(
                        row=row,
                        quantity=quantity,
                        direction=intent.direction,
                        opening=intent.opening,
                        price=price,
                        fee=fee,
                        slip=slip,
                    )
                    fill = ResearchFill(
                        f"RR-F-{decision_key}-{index}",
                        order_id,
                        symbol,
                        intent.action,
                        Decimal(quantity),
                        price,
                        commission=fee,
                        slippage=slip,
                        filled_at=row.session_open_at,
                        trading_date=row.trade_date,
                        contract_multiplier=row.multiplier,
                    )
                    fills.append(fill)
                    used[symbol] = used.get(symbol, 0) + quantity
        ledger.shortfall += money(unit * (requested - quantity))
        status = (
            ResearchOrderStatus.FILLED
            if quantity == requested
            else ResearchOrderStatus.PARTIALLY_FILLED
            if quantity
            else ResearchOrderStatus.REJECTED
        )
        orders.append(
            ResearchOrder(
                order_id,
                instruction_id,
                symbol,
                intent.action,
                Decimal(requested),
                status,
                reject_reason=reason if fill is None else None,
            )
        )
    return tuple(instructions), tuple(orders), tuple(fills)


def _matchable_quantity(
    ledger: FuturesLedger,
    intent: FuturesOrderIntent,
    row: FuturesExecutionDaily | None,
    reference: FuturesExecutionDaily,
    decision_at: datetime,
    requested: int,
    used: int,
    participation: Decimal,
) -> tuple[int, str]:
    if row is None or row.session_open_at <= decision_at:
        return 0, "next_open_missing_or_not_after_decision"
    if row.open is None or row.trading_status in {
        FuturesTradingStatus.SUSPENDED,
        FuturesTradingStatus.NO_TRADE,
    }:
        return 0, "session_untradable"
    if intent.opening:
        if (
            row.trading_status is FuturesTradingStatus.CLOSE_ONLY
            or row.trade_date >= settlement_exit_date(row)
        ):
            return 0, "open_not_allowed"
        product = contract_product(intent.symbol)
        if any(
            (symbol != intent.symbol and contract_product(symbol) == product)
            or (symbol == intent.symbol and holding.quantity * intent.direction < 0)
            for symbol, holding in ledger.positions.items()
        ):
            return 0, "old_leg_not_closed"
    buy = (intent.direction > 0) == intent.opening
    if (buy and row.open >= row.upper_limit) or (not buy and row.open <= row.lower_limit):
        return 0, "limit_price_blocks_trade"
    # 开盘时只能使用上一可见交易日的成交量作为上限估计。
    capacity = max(0, int(reference.volume * participation) - used)
    if capacity == 0:
        return 0, "lagged_capacity_unavailable"
    return min(requested, capacity), "lagged_capacity"
