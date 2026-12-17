"""受控期货数据包的标准记录。成交量为手,成交额为人民币元。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import TYPE_CHECKING, Self
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_EXCHANGE_ALIASES = {
    "CFFEX": "CFFEX",
    "CFX": "CFFEX",
    "SHFE": "SHFE",
    "SHF": "SHFE",
    "INE": "INE",
    "DCE": "DCE",
    "CZCE": "CZCE",
    "CZC": "CZCE",
    "ZCE": "CZCE",
    "GFEX": "GFEX",
    "GFE": "GFEX",
}
_CONTRACT = re.compile(r"([A-Z]{1,3})([0-9]{3,4})\.([A-Z]+)")
_FRACTIONAL_SECONDS = re.compile(r"\d{2}:\d{2}:\d{2}[.,](\d{7,})")
_SHANGHAI = ZoneInfo("Asia/Shanghai")


class FuturesTradingStatus(StrEnum):
    TRADING = "trading"
    CLOSE_ONLY = "close_only"
    SUSPENDED = "suspended"
    NO_TRADE = "no_trade"


class FuturesEventKind(StrEnum):
    MINUTE_BAR = "minute_bar"
    L1_SNAPSHOT = "l1_snapshot"


def normalize_futures_exchange(value: str) -> str:
    exchange = _EXCHANGE_ALIASES.get(value.strip().upper())
    if exchange is None:
        raise ValueError(f"futures_unknown_exchange: {value}")
    return exchange


def normalize_futures_symbol(symbol: str, *, delivery_month: date | None = None) -> str:
    """统一六所月份合约。三位郑商所代码须附交易所公布的交割月份。"""
    value = symbol.strip().upper()
    prefix, separator, contract = value.partition(".")
    if separator and prefix in _EXCHANGE_ALIASES:
        value = f"{contract}.{prefix}"
    match = _CONTRACT.fullmatch(value)
    if match is None:
        raise ValueError(f"futures_monthly_contract_required: {symbol}")
    product, month, raw_exchange = match.groups()
    exchange = normalize_futures_exchange(raw_exchange)
    if len(month) == 3:
        if (
            exchange != "CZCE"
            or delivery_month is None
            or delivery_month.strftime("%y%m")[1:] != month
        ):
            raise ValueError(f"futures_delivery_month_required: {symbol}")
        month = delivery_month.strftime("%y%m")
    if not 1 <= int(month[-2:]) <= 12:
        raise ValueError(f"futures_invalid_contract_month: {symbol}")
    if delivery_month is not None and delivery_month.strftime("%y%m") != month:
        raise ValueError(f"futures_contract_month_mismatch: {symbol}")
    return f"{product}{month}.{exchange}"


def _source(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"futures_source_required: {field}")
    return value


def _time(value: object, field: str) -> datetime:
    if isinstance(value, str):
        fractional = _FRACTIONAL_SECONDS.search(value)
        if fractional is not None and fractional.group(1)[6:].rstrip("0"):
            raise ValueError(f"futures_timestamp_precision_unsupported: {field}")
    try:
        stamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        if stamp.utcoffset() is not None:
            return stamp
    except (TypeError, ValueError):
        pass
    raise ValueError(f"futures_timezone_required: {field}")


def _date(value: object) -> date:
    if type(value) is date:
        return value
    return date.fromisoformat(str(value))


def _number(value: object, field: str, *, optional: bool = False) -> Decimal | None:
    if value is None and optional:
        return None
    try:
        result = Decimal(str(value))
        if result.is_finite():
            return result
    except InvalidOperation:
        pass
    raise ValueError(f"futures_invalid_number: {field}")


def _decimal(value: object, field: str) -> Decimal:
    result = _number(value, field)
    assert result is not None
    return result


def _count(value: object, field: str) -> int:
    number = _decimal(value, field)
    if number < 0 or number != number.to_integral_value() or number > 2**63 - 1:
        raise ValueError(f"futures_invalid_lot_count: {field}")
    return int(number)


def _check_ohlc(
    open_: Decimal | None,
    high: Decimal | None,
    low: Decimal | None,
    close: Decimal | None,
    *,
    required: bool,
) -> None:
    if open_ is None or high is None or low is None or close is None:
        if required or any(value is not None for value in (open_, high, low, close)):
            raise ValueError("futures_incomplete_ohlc")
        return
    if low <= 0 or not low <= min(open_, close) <= max(open_, close) <= high:
        raise ValueError("futures_invalid_ohlc")


@dataclass(frozen=True, slots=True)
class FuturesExecutionDaily:
    """一个交易日的结算与执行证据。来源独立记录行情与有效规则。"""

    symbol: str
    source: str
    rules_source: str
    trade_date: date
    session_open_at: datetime
    session_close_at: datetime
    available_at: datetime
    rules_available_at: datetime
    last_trade_date: date
    delivery_start_date: date | None
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    settlement_price: Decimal
    previous_settlement_price: Decimal
    volume: int
    amount: Decimal
    open_interest: int
    upper_limit: Decimal
    lower_limit: Decimal
    multiplier: Decimal
    tick_size: Decimal
    margin_rate: Decimal
    open_fee_rate: Decimal
    open_fee_per_lot: Decimal
    close_fee_rate: Decimal
    close_fee_per_lot: Decimal
    close_today_fee_rate: Decimal
    close_today_fee_per_lot: Decimal
    trading_status: FuturesTradingStatus

    def __post_init__(self) -> None:
        if self.symbol != normalize_futures_symbol(self.symbol) or not (
            self.source.strip() and self.rules_source.strip()
        ):
            raise ValueError(f"futures_invalid_daily_identity: {self.symbol}")
        for field in ("session_open_at", "session_close_at", "available_at", "rules_available_at"):
            _time(getattr(self, field), field)
        if not self.rules_available_at <= self.session_open_at < self.session_close_at <= self.available_at:
            raise ValueError(f"futures_daily_time_order: {self.symbol} {self.trade_date}")
        if self.session_close_at.astimezone(_SHANGHAI).date() != self.trade_date:
            raise ValueError(f"futures_session_trade_date_mismatch: {self.symbol} {self.trade_date}")
        if self.trade_date > self.last_trade_date:
            raise ValueError(f"futures_daily_after_contract_cutoff: {self.symbol} {self.trade_date}")
        traded = self.volume > 0
        _check_ohlc(self.open, self.high, self.low, self.close, required=traded)
        if (
            (traded and self.trading_status in {FuturesTradingStatus.SUSPENDED, FuturesTradingStatus.NO_TRADE})
            or (not traded and self.trading_status is FuturesTradingStatus.TRADING)
            or (not traded and self.amount != 0)
        ):
            raise ValueError(f"futures_volume_status_mismatch: {self.symbol} {self.trade_date}")
        if (
            min(self.settlement_price, self.previous_settlement_price, self.multiplier, self.tick_size) <= 0
            or not 0 < self.lower_limit <= self.upper_limit
            or not 0 < self.margin_rate <= 1
            or min(self.volume, self.open_interest) < 0 or self.amount < 0
        ):
            raise ValueError(f"futures_invalid_daily_rules: {self.symbol} {self.trade_date}")
        if traded and self.low is not None and self.high is not None and not (
            self.lower_limit <= self.low <= self.high <= self.upper_limit
        ):
            raise ValueError(f"futures_daily_price_outside_limits: {self.symbol} {self.trade_date}")
        if min(
            self.open_fee_rate,
            self.open_fee_per_lot,
            self.close_fee_rate,
            self.close_fee_per_lot,
            self.close_today_fee_rate,
            self.close_today_fee_per_lot,
        ) < 0:
            raise ValueError(f"futures_invalid_fee: {self.symbol} {self.trade_date}")

    @classmethod
    def from_dict(cls, row: Mapping[str, object]) -> Self:
        delivery = row["delivery_start_date"]
        return cls(
            symbol=normalize_futures_symbol(str(row["symbol"])),
            source=_source(row["source"], "source"),
            rules_source=_source(row["rules_source"], "rules_source"),
            trade_date=_date(row["trade_date"]),
            session_open_at=_time(row["session_open_at"], "session_open_at"),
            session_close_at=_time(row["session_close_at"], "session_close_at"),
            available_at=_time(row["available_at"], "available_at"),
            rules_available_at=_time(row["rules_available_at"], "rules_available_at"),
            last_trade_date=_date(row["last_trade_date"]),
            delivery_start_date=_date(delivery) if delivery is not None else None,
            open=_number(row["open"], "open", optional=True),
            high=_number(row["high"], "high", optional=True),
            low=_number(row["low"], "low", optional=True),
            close=_number(row["close"], "close", optional=True),
            settlement_price=_decimal(row["settlement_price"], "settlement_price"),
            previous_settlement_price=_decimal(row["previous_settlement_price"], "previous_settlement_price"),
            volume=_count(row["volume"], "volume"),
            amount=_decimal(row["amount"], "amount"),
            open_interest=_count(row["open_interest"], "open_interest"),
            upper_limit=_decimal(row["upper_limit"], "upper_limit"),
            lower_limit=_decimal(row["lower_limit"], "lower_limit"),
            multiplier=_decimal(row["multiplier"], "multiplier"),
            tick_size=_decimal(row["tick_size"], "tick_size"),
            margin_rate=_decimal(row["margin_rate"], "margin_rate"),
            open_fee_rate=_decimal(row["open_fee_rate"], "open_fee_rate"),
            open_fee_per_lot=_decimal(row["open_fee_per_lot"], "open_fee_per_lot"),
            close_fee_rate=_decimal(row["close_fee_rate"], "close_fee_rate"),
            close_fee_per_lot=_decimal(row["close_fee_per_lot"], "close_fee_per_lot"),
            close_today_fee_rate=_decimal(row["close_today_fee_rate"], "close_today_fee_rate"),
            close_today_fee_per_lot=_decimal(row["close_today_fee_per_lot"], "close_today_fee_per_lot"),
            trading_status=FuturesTradingStatus(str(row["trading_status"])),
        )


@dataclass(frozen=True, slots=True)
class FuturesMarketEvent:
    """收齐时点后的 1 分钟 bar 或一档快照,数量口径随事件种类显式区分。"""

    symbol: str
    source: str
    trade_date: date
    kind: FuturesEventKind
    event_at: datetime
    available_at: datetime
    sequence: int
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    close: Decimal | None = None
    volume: int | None = None
    amount: Decimal | None = None
    last_price: Decimal | None = None
    cumulative_volume: int | None = None
    bid_price: Decimal | None = None
    bid_size: int | None = None
    ask_price: Decimal | None = None
    ask_size: int | None = None

    def __post_init__(self) -> None:
        if self.symbol != normalize_futures_symbol(self.symbol) or not self.source.strip():
            raise ValueError(f"futures_invalid_intraday_identity: {self.symbol}")
        _time(self.event_at, "event_at")
        _time(self.available_at, "available_at")
        if (
            self.event_at > self.available_at
            or self.event_at.astimezone(_SHANGHAI).date() > self.trade_date
            or self.sequence < 0
        ):
            raise ValueError(f"futures_intraday_time_order: {self.symbol} {self.trade_date}")
        snapshots = (
            self.last_price, self.cumulative_volume, self.bid_price, self.bid_size, self.ask_price, self.ask_size
        )
        _check_ohlc(
            self.open, self.high, self.low, self.close, required=self.kind is FuturesEventKind.MINUTE_BAR
        )
        if self.kind is FuturesEventKind.MINUTE_BAR:
            if self.volume is None or self.amount is None or self.volume < 0 or self.amount < 0 or any(
                value is not None for value in snapshots
            ):
                raise ValueError("futures_minute_fields_mismatch")
            if self.event_at.second or self.event_at.microsecond:
                raise ValueError("futures_minute_timestamp_not_aligned")
        else:
            if (
                self.open is not None
                or self.volume is not None
                or self.amount is not None
                or self.cumulative_volume is None
                or self.cumulative_volume < 0
            ):
                raise ValueError("futures_snapshot_fields_mismatch")
            for price, size in ((self.bid_price, self.bid_size), (self.ask_price, self.ask_size)):
                if (price is None) != (size is None) or (
                    price is not None and size is not None and (price <= 0 or size <= 0)
                ):
                    raise ValueError("futures_snapshot_book_invalid")
            if self.last_price is not None and self.last_price <= 0:
                raise ValueError("futures_snapshot_price_invalid")
            if self.bid_price is not None and self.ask_price is not None and self.bid_price > self.ask_price:
                raise ValueError("futures_snapshot_book_crossed")

    @classmethod
    def from_dict(cls, row: Mapping[str, object]) -> Self:
        def count(field: str) -> int | None:
            value = row.get(field)
            return _count(value, field) if value is not None else None

        return cls(
            symbol=normalize_futures_symbol(str(row["symbol"])),
            source=_source(row["source"], "source"),
            trade_date=_date(row["trade_date"]),
            kind=FuturesEventKind(str(row["kind"])),
            event_at=_time(row["event_at"], "event_at"),
            available_at=_time(row["available_at"], "available_at"),
            sequence=_count(row["sequence"], "sequence"),
            open=_number(row.get("open"), "open", optional=True),
            high=_number(row.get("high"), "high", optional=True),
            low=_number(row.get("low"), "low", optional=True),
            close=_number(row.get("close"), "close", optional=True),
            volume=count("volume"),
            amount=_number(row.get("amount"), "amount", optional=True),
            last_price=_number(row.get("last_price"), "last_price", optional=True),
            cumulative_volume=count("cumulative_volume"),
            bid_price=_number(row.get("bid_price"), "bid_price", optional=True),
            bid_size=count("bid_size"),
            ask_price=_number(row.get("ask_price"), "ask_price", optional=True),
            ask_size=count("ask_size"),
        )


FUTURES_EXECUTION_DAILY_FIELDS = tuple(
    field for field in FuturesExecutionDaily.__dataclass_fields__ if field not in {"source", "symbol"}
)
FUTURES_INTRADAY_FIELDS = tuple(
    field for field in FuturesMarketEvent.__dataclass_fields__ if field not in {"source", "symbol"}
)


def validate_futures_daily_sequence(
    records: Sequence[FuturesExecutionDaily], *, symbol: str, source: str,
) -> None:
    previous: FuturesExecutionDaily | None = None
    for record in records:
        if record.symbol != symbol or record.source != source:
            raise ValueError(f"futures_daily_identity_mismatch: {symbol} {record.trade_date}")
        if previous is not None and (
            record.trade_date <= previous.trade_date
            or record.session_open_at < previous.session_close_at
            or record.last_trade_date != previous.last_trade_date
            or record.delivery_start_date != previous.delivery_start_date
        ):
            raise ValueError(f"futures_daily_sequence_invalid: {symbol} {record.trade_date}")
        if previous is not None and record.previous_settlement_price != previous.settlement_price:
            raise ValueError(f"futures_previous_settlement_mismatch: {symbol} {record.trade_date}")
        previous = record


def validate_futures_market_sequence(
    records: Sequence[FuturesMarketEvent], *, symbol: str, source: str,
) -> None:
    previous: FuturesMarketEvent | None = None
    for record in records:
        if record.symbol != symbol or record.source != source:
            raise ValueError(f"futures_intraday_identity_mismatch: {symbol} {record.trade_date}")
        if previous is not None and (
            record.trade_date < previous.trade_date
            or record.event_at < previous.event_at
            or record.kind != previous.kind
        ):
            raise ValueError(f"futures_intraday_sequence_invalid: {symbol} {record.trade_date}")
        if previous is not None and record.trade_date == previous.trade_date and (
            record.sequence <= previous.sequence
            or (
                record.kind is FuturesEventKind.MINUTE_BAR and record.event_at == previous.event_at
            )
            or (
                record.cumulative_volume is not None
                and previous.cumulative_volume is not None
                and record.cumulative_volume < previous.cumulative_volume
            )
        ):
            raise ValueError(f"futures_intraday_sequence_invalid: {symbol} {record.trade_date}")
        previous = record
