"""持久化模拟交易领域契约(issue #83)。

所有外部输入均为白名单结构化数据。这里不接受 Python、模块路径、Broker
凭据、实盘账户 ID 或外部生成的模拟订单 ID。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from finboard_backtest.config import FillTiming
from finboard_shared.models import Bar
from finboard_shared.types import (
    InstrumentType,
    Market,
    OrderType,
    PositionSide,
    TimeInForce,
)

SIMULATION_SCHEMA_VERSION = "v1"
SIMULATION_MODE = "simulation"
FUTURES_REPLAY_EVIDENCE_KIND = "futures_research_replay_v1"


class SimulationError(RuntimeError):
    """模拟域基础错误。"""


class SimulationConflictError(SimulationError):
    """幂等内容、状态或并发写入冲突。"""


class SimulationNotFoundError(SimulationError):
    """模拟实体不存在。"""


class SimulationTransitionError(SimulationError):
    """模拟账户、会话或订单状态迁移非法。"""


class SimulationRiskError(SimulationError):
    """模拟下单前风险检查失败。"""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class SimulationIsolationError(SimulationError):
    """请求试图突破模拟与实盘边界。"""


class SimulationAccountStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class SimulationSourceMode(StrEnum):
    HISTORICAL_REPLAY = "historical_replay"
    READONLY_MARKET = "readonly_market"


class SimulationSessionStatus(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"
    ARCHIVED = "archived"


class SimulationPromotionStatus(StrEnum):
    NOT_EVALUATED = "not_evaluated"
    ELIGIBLE = "eligible"
    FAILED = "failed"


class SimulationPositionEffect(StrEnum):
    OPEN = "open"
    CLOSE = "close"


class SimulationMarketPhase(StrEnum):
    OPEN = "open"
    CONTINUOUS = "continuous"
    CLOSE = "close"
    SETTLEMENT = "settlement"


class SimulationCorporateActionKind(StrEnum):
    CASH_RECORD = "cash_record"
    CASH_PAYMENT = "cash_payment"
    SPLIT = "split"


class SimulationMarketEventStatus(StrEnum):
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class SimulationRiskLimits:
    max_order_value: Decimal = Decimal("100000")
    max_symbol_position_value: Decimal = Decimal("150000")
    max_gross_exposure: Decimal = Decimal("1")
    max_margin_usage: Decimal = Decimal("0.8")
    max_active_orders: int = 20
    allow_short: bool = False

    def __post_init__(self) -> None:
        if self.max_order_value <= 0 or self.max_symbol_position_value <= 0:
            raise ValueError("模拟订单与单标的金额上限必须为正")
        if self.max_gross_exposure <= 0:
            raise ValueError("模拟总敞口上限必须为正")
        if not Decimal("0") < self.max_margin_usage <= Decimal("1"):
            raise ValueError("模拟保证金占用上限必须位于 (0, 1]")
        if self.max_active_orders < 1:
            raise ValueError("max_active_orders 必须 >= 1")

    def as_dict(self) -> dict[str, object]:
        return {
            "max_order_value": str(self.max_order_value),
            "max_symbol_position_value": str(self.max_symbol_position_value),
            "max_gross_exposure": str(self.max_gross_exposure),
            "max_margin_usage": str(self.max_margin_usage),
            "max_active_orders": self.max_active_orders,
            "allow_short": self.allow_short,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> SimulationRiskLimits:
        return cls(
            max_order_value=Decimal(str(raw["max_order_value"])),
            max_symbol_position_value=Decimal(str(raw["max_symbol_position_value"])),
            max_gross_exposure=Decimal(str(raw["max_gross_exposure"])),
            max_margin_usage=Decimal(str(raw["max_margin_usage"])),
            max_active_orders=int(str(raw["max_active_orders"])),
            allow_short=bool(raw["allow_short"]),
        )


@dataclass(frozen=True, slots=True)
class SimulationMatchingConfig:
    fill_timing: FillTiming = FillTiming.NEXT_BAR_OPEN
    next_bar_only: bool = True
    max_participation: Decimal = Decimal("0.1")
    allow_partial_fill: bool = True
    honour_gaps: bool = True
    enforce_suspension: bool = True
    enforce_price_limit: bool = True
    enforce_lot_rounding: bool = True
    slippage_bps: Decimal = Decimal("5")
    market_price_buffer_bps: Decimal = Decimal("200")
    max_prior_turnover_share: Decimal | None = None
    max_open_trading_days: int | None = None
    minimum_slippage_ticks: Decimal | None = None
    defer_sale_proceeds: bool = False
    etf_commission_rate: Decimal | None = None
    etf_commission_min: Decimal | None = None
    etf_exchange_fee_rate: Decimal | None = None

    def __post_init__(self) -> None:
        if not Decimal("0") < self.max_participation <= Decimal("1"):
            raise ValueError("max_participation 必须位于 (0, 1]")
        if self.slippage_bps < 0:
            raise ValueError("slippage_bps 不能为负")
        if self.market_price_buffer_bps < self.slippage_bps:
            raise ValueError("市价预占缓冲不得小于滑点假设")
        if not self.next_bar_only:
            raise ValueError("产品模拟盘强制 next-bar 撮合")
        if self.max_prior_turnover_share is not None and not (
            Decimal("0") < self.max_prior_turnover_share <= Decimal("1")
        ):
            raise ValueError("max_prior_turnover_share 必须位于 (0, 1]")
        if self.max_open_trading_days is not None and not 1 <= self.max_open_trading_days <= 5:
            raise ValueError("max_open_trading_days 必须位于 1 至 5")
        for value in (
            self.minimum_slippage_ticks,
            self.etf_commission_rate,
            self.etf_commission_min,
            self.etf_exchange_fee_rate,
        ):
            if value is not None and (not value.is_finite() or value < 0):
                raise ValueError("模拟滑点与佣金参数必须是非负有限值")
        if (self.etf_commission_rate is None) != (self.etf_commission_min is None):
            raise ValueError("ETF 费表必须同时声明佣金费率与每笔最低佣金")
        if self.etf_exchange_fee_rate is not None and (
            self.etf_exchange_fee_rate > Decimal("1")
            or (
                self.etf_commission_rate is not None
                and self.etf_exchange_fee_rate > self.etf_commission_rate
            )
        ):
            raise ValueError("ETF 经手费率不能超过生效全佣费率或 1")

    @property
    def uses_event_rules(self) -> bool:
        return self.defer_sale_proceeds or any(
            item is not None
            for item in (
                self.max_prior_turnover_share,
                self.max_open_trading_days,
                self.minimum_slippage_ticks,
                self.etf_commission_rate,
                self.etf_exchange_fee_rate,
            )
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "fill_timing": self.fill_timing.value,
            "next_bar_only": self.next_bar_only,
            "max_participation": str(self.max_participation),
            "allow_partial_fill": self.allow_partial_fill,
            "honour_gaps": self.honour_gaps,
            "enforce_suspension": self.enforce_suspension,
            "enforce_price_limit": self.enforce_price_limit,
            "enforce_lot_rounding": self.enforce_lot_rounding,
            "slippage_bps": str(self.slippage_bps),
            "market_price_buffer_bps": str(self.market_price_buffer_bps),
            **(
                {"max_prior_turnover_share": str(self.max_prior_turnover_share)}
                if self.max_prior_turnover_share is not None
                else {}
            ),
            **(
                {"max_open_trading_days": self.max_open_trading_days}
                if self.max_open_trading_days is not None
                else {}
            ),
            **(
                {"minimum_slippage_ticks": str(self.minimum_slippage_ticks)}
                if self.minimum_slippage_ticks is not None
                else {}
            ),
            **({"defer_sale_proceeds": True} if self.defer_sale_proceeds else {}),
            **(
                {
                    "etf_commission_rate": str(self.etf_commission_rate),
                    "etf_commission_min": str(self.etf_commission_min),
                }
                if self.etf_commission_rate is not None
                else {}
            ),
            **(
                {"etf_exchange_fee_rate": str(self.etf_exchange_fee_rate)}
                if self.etf_exchange_fee_rate is not None
                else {}
            ),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> SimulationMatchingConfig:
        return cls(
            fill_timing=FillTiming(str(raw["fill_timing"])),
            next_bar_only=bool(raw["next_bar_only"]),
            max_participation=Decimal(str(raw["max_participation"])),
            allow_partial_fill=bool(raw["allow_partial_fill"]),
            honour_gaps=bool(raw["honour_gaps"]),
            enforce_suspension=bool(raw["enforce_suspension"]),
            enforce_price_limit=bool(raw["enforce_price_limit"]),
            enforce_lot_rounding=bool(raw["enforce_lot_rounding"]),
            slippage_bps=Decimal(str(raw["slippage_bps"])),
            market_price_buffer_bps=Decimal(str(raw["market_price_buffer_bps"])),
            max_prior_turnover_share=_optional_decimal(raw, "max_prior_turnover_share"),
            max_open_trading_days=(
                int(str(raw["max_open_trading_days"]))
                if raw.get("max_open_trading_days") is not None
                else None
            ),
            minimum_slippage_ticks=_optional_decimal(raw, "minimum_slippage_ticks"),
            defer_sale_proceeds=raw.get("defer_sale_proceeds") is True,
            etf_commission_rate=_optional_decimal(raw, "etf_commission_rate"),
            etf_commission_min=_optional_decimal(raw, "etf_commission_min"),
            etf_exchange_fee_rate=_optional_decimal(raw, "etf_exchange_fee_rate"),
        )


def _optional_decimal(raw: dict[str, object], name: str) -> Decimal | None:
    value = raw.get(name)
    return Decimal(str(value)) if value is not None else None


@dataclass(frozen=True, slots=True)
class SimulationConfig:
    matching: SimulationMatchingConfig = field(default_factory=SimulationMatchingConfig)
    risk: SimulationRiskLimits = field(default_factory=SimulationRiskLimits)
    clock_speed: Decimal = Decimal("1")
    schema_version: str = SIMULATION_SCHEMA_VERSION
    forward_decisions: bool = False

    def __post_init__(self) -> None:
        if self.clock_speed <= 0 or self.clock_speed > Decimal("1000"):
            raise ValueError("clock_speed 必须位于 (0, 1000]")
        if self.schema_version not in {SIMULATION_SCHEMA_VERSION, "v2"}:
            raise ValueError("不支持的模拟配置版本")
        if (
            self.forward_decisions or self.matching.uses_event_rules
        ) and self.schema_version != "v2":
            raise ValueError("时点执行规则与前瞻决策要求模拟配置 v2")
        if (
            self.schema_version == "v2"
            and self.matching.fill_timing is not FillTiming.NEXT_BAR_OPEN
        ):
            raise ValueError("时点行情撮合使用 next_bar_open")

    def as_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "clock_speed": str(self.clock_speed),
            "matching": self.matching.as_dict(),
            "risk": self.risk.as_dict(),
            **({"forward_decisions": True} if self.forward_decisions else {}),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> SimulationConfig:
        matching = raw.get("matching")
        risk = raw.get("risk")
        if not isinstance(matching, dict) or not isinstance(risk, dict):
            raise ValueError("模拟配置缺少 matching/risk")
        return cls(
            matching=SimulationMatchingConfig.from_dict(matching),
            risk=SimulationRiskLimits.from_dict(risk),
            clock_speed=Decimal(str(raw["clock_speed"])),
            schema_version=str(raw["schema_version"]),
            forward_decisions=raw.get("forward_decisions") is True,
        )


@dataclass(frozen=True, slots=True)
class SimulationTarget:
    """策略 runner 消费的目标仓位, 而不是订单。"""

    symbol: str
    market: Market
    instrument_type: InstrumentType
    asset_rule_key: str
    position_side: PositionSide
    target_quantity: Decimal
    signal_trace_id: str
    reason: str
    order_type: OrderType = OrderType.MARKET
    limit_price: Decimal | None = None
    time_in_force: TimeInForce = TimeInForce.GFD

    def __post_init__(self) -> None:
        if not self.symbol or not self.signal_trace_id or not self.reason:
            raise ValueError("目标仓位必须包含 symbol、信号 trace 和原因")
        if self.target_quantity < 0:
            raise ValueError("target_quantity 不能为负; 空头用 position_side 表达")
        if self.order_type is OrderType.LIMIT and (
            self.limit_price is None or self.limit_price <= 0
        ):
            raise ValueError("限价目标必须提供正 limit_price")
        if self.order_type is OrderType.MARKET and self.limit_price is not None:
            raise ValueError("市价目标不能提供 limit_price")
        if (
            self.position_side is PositionSide.SHORT
            and self.instrument_type is not InstrumentType.FUTURES
        ):
            raise ValueError("只有期货模拟目标可以声明空头")

    def as_dict(self) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "market": self.market.value,
            "instrument_type": self.instrument_type.value,
            "asset_rule_key": self.asset_rule_key,
            "position_side": self.position_side.value,
            "target_quantity": str(self.target_quantity),
            "signal_trace_id": self.signal_trace_id,
            "reason": self.reason,
            "order_type": self.order_type.value,
            "limit_price": (str(self.limit_price) if self.limit_price is not None else None),
            "time_in_force": self.time_in_force.value,
        }


@dataclass(frozen=True, slots=True)
class SimulationDecision:
    """由已完成机器验证 run 产生的可幂等目标仓位决策。"""

    decision_id: str
    source_run_id: str
    source_decision_id: str
    targets: tuple[SimulationTarget, ...]
    actor: str
    forward_evidence: dict[str, object] | None = None

    def __post_init__(self) -> None:
        if not self.decision_id or not self.source_decision_id or not self.actor:
            raise ValueError("模拟决策标识、来源决策和 actor 不能为空")
        if not self.source_run_id.startswith("RR-"):
            raise ValueError("模拟决策必须引用 RR- 机器验证运行")
        if not self.targets and not self.is_historical_futures_replay:
            raise ValueError("模拟决策必须包含至少一个目标仓位")
        keys = [(item.symbol, item.position_side) for item in self.targets]
        if len(keys) != len(set(keys)):
            raise ValueError("同一决策不能重复声明 symbol/position_side")

    @property
    def is_historical_futures_replay(self) -> bool:
        return (
            self.forward_evidence is not None
            and self.forward_evidence.get("kind") == FUTURES_REPLAY_EVIDENCE_KIND
        )

    @property
    def checksum(self) -> str:
        return stable_checksum(
            {
                "decision_id": self.decision_id,
                "source_run_id": self.source_run_id,
                "source_decision_id": self.source_decision_id,
                "targets": [item.as_dict() for item in self.targets],
                "actor": self.actor,
                **({"forward_evidence": self.forward_evidence} if self.forward_evidence else {}),
            }
        )


@dataclass(frozen=True, slots=True)
class SimulationBarEvent:
    source_event_id: str
    bar: Bar
    actor: str = "market-data"
    contract_id: str | None = None
    trade_date: date | None = None
    available_at: datetime | None = None
    phase: SimulationMarketPhase | None = None
    tradable: bool | None = None
    observable_volume: Decimal | None = None
    settlement_price: Decimal | None = None
    iopv: Decimal | None = None
    iopv_available_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.source_event_id or not self.actor:
            raise ValueError("行情事件 ID 与 actor 不能为空")
        if self.bar.timestamp.tzinfo is None:
            raise ValueError("模拟行情时间必须带时区")
        prices = (self.bar.open, self.bar.high, self.bar.low, self.bar.close)
        if any(item <= 0 for item in prices):
            raise ValueError("模拟 OHLC 必须为正")
        if self.bar.low > min(self.bar.open, self.bar.close, self.bar.high):
            raise ValueError("bar.low 超出 OHLC 范围")
        if self.bar.high < max(self.bar.open, self.bar.close, self.bar.low):
            raise ValueError("bar.high 超出 OHLC 范围")
        if self.bar.volume < 0 or self.bar.amount < 0:
            raise ValueError("bar.volume 与 bar.amount 不能为负")
        if self.phase is None and any(
            item is not None
            for item in (
                self.trade_date,
                self.available_at,
                self.tradable,
                self.observable_volume,
                self.settlement_price,
                self.iopv,
                self.iopv_available_at,
            )
        ):
            raise ValueError("有时点证据的行情必须声明 phase")
        if self.phase is not None:
            if (
                self.trade_date is None
                or self.available_at is None
                or self.available_at.tzinfo is None
                or self.available_at < self.bar.timestamp
            ):
                raise ValueError("时点行情必须声明交易日及不早于行情时间的带时区 available_at")
            if self.phase in {SimulationMarketPhase.OPEN, SimulationMarketPhase.CONTINUOUS} and (
                self.tradable is None or (self.tradable and self.observable_volume is None)
            ):
                raise ValueError("执行行情必须提供可交易状态和当时可见数量")
            if self.observable_volume is not None and (
                not self.observable_volume.is_finite() or self.observable_volume < 0
            ):
                raise ValueError("当时可见数量必须是非负有限值")
        if (self.iopv is None) != (self.iopv_available_at is None):
            raise ValueError("IOPV 与发布时间必须同时声明")
        if self.iopv is not None:
            assert self.iopv_available_at is not None
            if (
                self.bar.symbol.market is not Market.A_SHARE
                or not self.iopv.is_finite()
                or self.iopv <= 0
                or self.iopv_available_at.tzinfo is None
                or self.iopv_available_at > self.market_at
            ):
                raise ValueError("IOPV 必须为正且在现货事件可见时点之前已发布")
        if self.phase is SimulationMarketPhase.SETTLEMENT:
            if (
                self.bar.symbol.market is not Market.FUTURE
                or self.settlement_price is None
                or not self.settlement_price.is_finite()
                or self.settlement_price <= 0
            ):
                raise ValueError("期货结算事件必须声明正的正式结算价")
        elif self.settlement_price is not None:
            raise ValueError("只有期货结算事件可以携带正式结算价")
        if self.bar.symbol.market is Market.FUTURE:
            expected_contract = self.bar.symbol.code.split(".", 1)[0]
            if self.contract_id != expected_contract:
                raise ValueError(
                    "期货行情必须声明与 symbol 一致的具体 contract_id,模拟盘禁止静默连续合约换月"
                )

    @property
    def market_at(self) -> datetime:
        return self.available_at if self.available_at is not None else self.bar.timestamp

    @property
    def business_date(self) -> date:
        return self.trade_date if self.trade_date is not None else self.bar.timestamp.date()

    def as_dict(self) -> dict[str, object]:
        return {
            "source_event_id": self.source_event_id,
            "symbol": self.bar.symbol.code,
            "market": self.bar.symbol.market.value,
            "period": self.bar.period.value,
            "timestamp": self.bar.timestamp.isoformat(),
            "open": str(self.bar.open),
            "high": str(self.bar.high),
            "low": str(self.bar.low),
            "close": str(self.bar.close),
            "volume": str(self.bar.volume),
            "amount": str(self.bar.amount),
            "actor": self.actor,
            "contract_id": self.contract_id,
            **({"event_version": "v2", "phase": self.phase.value} if self.phase else {}),
            **({"trade_date": self.trade_date.isoformat()} if self.trade_date else {}),
            **({"available_at": self.available_at.isoformat()} if self.available_at else {}),
            **({"tradable": self.tradable} if self.tradable is not None else {}),
            **(
                {"observable_volume": str(self.observable_volume)}
                if self.observable_volume is not None
                else {}
            ),
            **(
                {"settlement_price": str(self.settlement_price)}
                if self.settlement_price is not None
                else {}
            ),
            **(
                {
                    "iopv": str(self.iopv),
                    "iopv_available_at": self.iopv_available_at.isoformat(),
                }
                if self.iopv_available_at is not None
                else {}
            ),
        }

    @property
    def checksum(self) -> str:
        return stable_checksum(self.as_dict())


@dataclass(frozen=True, slots=True)
class SimulationCorporateAction:
    symbol: str
    action_id: str
    kind: SimulationCorporateActionKind
    trade_date: date
    available_at: datetime
    source: str
    actor: str
    net_cash_per_unit: Decimal | None = None
    split_ratio: Decimal | None = None

    def __post_init__(self) -> None:
        if not all(text.strip() for text in (self.symbol, self.action_id, self.source, self.actor)):
            raise ValueError("公司行为缺少标的、公告流水或来源")
        if self.available_at.utcoffset() is None:
            raise ValueError("公司行为可用时间必须带时区")
        if self.kind is SimulationCorporateActionKind.CASH_PAYMENT:
            if (
                self.net_cash_per_unit is None
                or not self.net_cash_per_unit.is_finite()
                or self.net_cash_per_unit <= 0
            ):
                raise ValueError("现金到账事件需要正的每份净到账金额")
        elif self.net_cash_per_unit is not None:
            raise ValueError("每份净到账金额仅用于现金到账事件")
        if self.kind is SimulationCorporateActionKind.SPLIT:
            if (
                self.split_ratio is None
                or not self.split_ratio.is_finite()
                or self.split_ratio <= 0
                or self.split_ratio == Decimal("1")
            ):
                raise ValueError("份额拆分必须声明拆分后的每份份额数")
        elif self.split_ratio is not None:
            raise ValueError("拆分比例仅用于份额拆分事件")

    def event_id(self, kind: SimulationCorporateActionKind | None = None) -> str:
        return f"corporate-{stable_checksum((self.symbol, self.action_id, kind or self.kind))[:48]}"

    def as_dict(self) -> dict[str, object]:
        return {
            "event_version": "v2",
            "source_event_id": self.event_id(),
            "phase": self.kind.value,
            "symbol": self.symbol,
            "action_id": self.action_id,
            "trade_date": self.trade_date.isoformat(),
            "available_at": self.available_at.isoformat(),
            "source": self.source,
            "actor": self.actor,
            **(
                {"net_cash_per_unit": str(self.net_cash_per_unit)}
                if self.net_cash_per_unit is not None
                else {}
            ),
            **({"split_ratio": str(self.split_ratio)} if self.split_ratio is not None else {}),
        }


@dataclass(frozen=True, slots=True)
class SimulationProcessResult:
    source_event_id: str
    duplicate: bool
    fill_ids: tuple[str, ...]
    rejected_order_ids: tuple[str, ...]
    equity: Decimal
    clock_at: datetime


def new_simulation_id(kind: str) -> str:
    """生成只属于模拟域的本地 ID。"""

    allowed = {"A", "S", "O", "F", "L", "X"}
    if kind not in allowed:
        raise ValueError("未知模拟 ID 类型")
    today = datetime.now(UTC).strftime("%Y%m%d")
    return f"SIM-{kind}-{today}-{secrets.token_hex(8)}"


def stable_checksum(value: object) -> str:
    normalized = _json_value(value)
    payload = json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(payload).hexdigest()


def _json_value(value: object) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, StrEnum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return _json_value(asdict(value))
    if isinstance(value, dict):
        return {
            str(key): _json_value(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    raise TypeError(f"不支持 checksum 类型: {type(value)!r}")


__all__ = [
    "SIMULATION_MODE",
    "SIMULATION_SCHEMA_VERSION",
    "SimulationAccountStatus",
    "SimulationBarEvent",
    "SimulationConfig",
    "SimulationConflictError",
    "SimulationDecision",
    "SimulationError",
    "SimulationIsolationError",
    "SimulationMarketEventStatus",
    "SimulationMarketPhase",
    "SimulationMatchingConfig",
    "SimulationNotFoundError",
    "SimulationPositionEffect",
    "SimulationProcessResult",
    "SimulationPromotionStatus",
    "SimulationRiskError",
    "SimulationRiskLimits",
    "SimulationSessionStatus",
    "SimulationSourceMode",
    "SimulationTarget",
    "SimulationTransitionError",
    "new_simulation_id",
    "stable_checksum",
]
