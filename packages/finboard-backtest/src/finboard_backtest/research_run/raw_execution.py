"""Frozen A-share session-price simulation and corporate-action evidence."""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from functools import lru_cache
from typing import Any, cast

import pyarrow.parquet as pq
from pyarrow import compute as pc

from finboard_backtest.research_run.contracts import JsonValue
from finboard_data.releases import FrozenReleaseProvider, ReleaseDatasetKind
from finboard_shared.types import BarPeriod, InstrumentType

RAW_EXECUTION_KINDS = {
    "raw_bars": ReleaseDatasetKind.BARS,
    "daily_constraints": ReleaseDatasetKind.EQUITY_EXECUTION_DAILY,
    "corporate_actions": ReleaseDatasetKind.CORPORATE_ACTIONS,
}


def uses_verified_raw(parameters: Mapping[str, object]) -> bool:
    return parameters.get("execution_price_mode") == "verified_raw"


def frozen_execution_refs(parameters: Mapping[str, JsonValue]) -> dict[str, tuple[str, str]]:
    if not uses_verified_raw(parameters):
        return {}
    refs = parameters.get("raw_execution_inputs")
    if not isinstance(refs, dict) or set(refs) != set(RAW_EXECUTION_KINDS):
        raise ValueError("unadjusted_execution_inputs_unavailable")
    result = {}
    for role, ref in refs.items():
        if not isinstance(ref, dict):
            raise ValueError(f"invalid_raw_execution_ref: {role}")
        release_id, checksum = ref.get("release_id"), ref.get("checksum")
        if not isinstance(release_id, str) or not isinstance(checksum, str) or len(checksum) != 64:
            raise ValueError(f"invalid_raw_execution_ref: {role}")
        result[role] = release_id, checksum
    return result


def _decimal(value: object) -> Decimal:
    amount = Decimal(str(value)) if value is not None else Decimal()
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"invalid_execution_numeric_value: {value}")
    return amount


def _day(value: date | datetime | str) -> date:
    if isinstance(value, datetime):
        return value.date()
    return value if isinstance(value, date) else date.fromisoformat(value)


@dataclass(frozen=True, slots=True)
class Distribution:
    kind: str
    announced: date | None
    record: date
    ex: date | None
    pay: date | None
    listing: date | None
    cash: Decimal
    shares: Decimal


@dataclass(slots=True)
class Entitlement:
    symbol: str
    action: Distribution
    cash: Decimal
    shares: Decimal
    basis: Decimal = Decimal()
    ex_processed: bool = False


@dataclass(slots=True)
class ActionAccount:
    pending: list[Entitlement] = field(default_factory=list)
    factors: dict[str, Decimal] = field(default_factory=dict)


class VerifiedExecutionMarket:
    """Read the exact release refs bound at submission, with a bounded symbol cache."""

    def __init__(
        self,
        provider_for: Callable[[str], FrozenReleaseProvider],
        parameters: Mapping[str, JsonValue],
        calendar: list[date],
    ) -> None:
        self.calendar = calendar
        self._providers: dict[str, FrozenReleaseProvider] = {}
        for role, (release_id, checksum) in frozen_execution_refs(parameters).items():
            provider = provider_for(release_id)
            release = provider.release
            if (not provider.verify_files or release.release_checksum != checksum
                    or release.dataset_kind != RAW_EXECUTION_KINDS[role]
                    or (role == "raw_bars" and (release.adjustment != "none"
                                               or release.period != BarPeriod.D1))):
                raise ValueError(f"raw_execution_release_mismatch: {role} {release_id}")
            self._providers[role] = provider
        self._instruments = {
            role: {item.code: item for item in provider.release.instruments}
            for role, provider in self._providers.items()
        }
        self._bars = lru_cache(maxsize=256)(self._read_bars)
        self.constraints = lru_cache(maxsize=256)(self._read_constraints)
        self.actions = lru_cache(maxsize=256)(self._read_actions)

    def _rows(self, role: str, symbol: str, columns: list[str]) -> list[dict[str, Any]]:
        item = self._instruments[role].get(symbol)
        if item is None:
            return []
        path = self._providers[role].verified_artifact_path(item)
        return cast(list[dict[str, Any]], pq.read_table(path, columns=columns).to_pylist())

    def _read_bars(self, symbol: str) -> tuple[list[date], dict[date, dict[str, Any]]]:
        raw = self._instruments["raw_bars"].get(symbol)
        if raw is not None and raw.instrument_type != InstrumentType.STOCK:
            raise ValueError(f"raw_execution_stock_required: {symbol}")
        rows = self._rows("raw_bars", symbol, ["timestamp", "open", "close", "volume"])
        by_day = {_day(row["timestamp"]): row for row in rows}
        if len(by_day) != len(rows):
            raise ValueError(f"duplicate_raw_execution_day: {symbol}")
        return sorted(by_day), by_day

    def _read_constraints(self, symbol: str) -> dict[date, dict[str, Any]]:
        rows = self._rows("daily_constraints", symbol, [
            "trade_date", "limit_status", "up_limit", "down_limit", "suspension_events", "adj_factor",
        ])
        by_day = {_day(row["trade_date"]): row for row in rows}
        if len(by_day) != len(rows):
            raise ValueError(f"duplicate_raw_constraint_day: {symbol}")
        return by_day

    def _read_actions(self, symbol: str) -> dict[date, tuple[Distribution, ...]]:
        by_day: dict[date, list[Distribution]] = defaultdict(list)
        rows = self._rows("corporate_actions", symbol, [
            "action_type", "announcement_date", "record_date", "ex_date", "pay_date", "listing_date",
            "cash_per_share_pre_tax", "bonus_per_share", "capitalization_per_share",
        ])
        for row in rows:
            announced, record, ex = (
                _day(row[key]) if row[key] is not None else None
                for key in ("announcement_date", "record_date", "ex_date")
            )
            record = record or ex
            if record is None:
                raise ValueError(f"raw_execution_action_dates_unverified: {symbol}")
            cash = _decimal(row["cash_per_share_pre_tax"])
            shares = _decimal(row["bonus_per_share"]) + _decimal(row["capitalization_per_share"])
            pay = _day(row["pay_date"]) if row["pay_date"] is not None else None
            listing = _day(row["listing_date"]) if row["listing_date"] is not None else None
            action = Distribution(row["action_type"], announced, record, ex, pay, listing, cash, shares)
            if action not in by_day[record]:
                by_day[record].append(action)
        return {day: tuple(actions) for day, actions in by_day.items()}

    def bar_price(self, symbol: str, day: date, field: str) -> Decimal | None:
        _, bars = self._bars(symbol)
        row = bars.get(day)
        return (_decimal(row[field]) or None) if row and _decimal(row["volume"]) > 0 else None

    def suspended(self, symbol: str, day: date) -> bool:
        row = self.constraints(symbol).get(day, {})
        return any(event.startswith("S:") for event in row.get("suspension_events") or ())

    def full_session_halts(self) -> list[tuple[date, str, datetime]]:
        records = []
        provider = self._providers["daily_constraints"]
        for symbol, item in self._instruments["daily_constraints"].items():
            path = provider.verified_artifact_path(item)
            rows = pq.read_table(path, columns=["trade_date", "suspension_events"])
            populated = rows.filter(pc.greater(pc.list_value_length(rows["suspension_events"]), 0))
            for row in populated.to_pylist():
                events = row["suspension_events"] or ()
                if "S:" in events and not any(event.startswith("R:") for event in events):
                    day = _day(row["trade_date"])
                    records.append((day, symbol, datetime.combine(day, time(1, 30), UTC)))
        return records

    def mark(self, symbol: str, day: date) -> Decimal:
        price = self.bar_price(symbol, day, "close")
        if price is not None:
            return price
        dates, bars = self._bars(symbol)
        row = self.constraints(symbol).get(day, {})
        events = row.get("suspension_events") or ()
        if "S:" in events and not any(event.startswith("R:") for event in events):
            for bar_day in reversed(dates[:bisect_right(dates, day)]):
                if _decimal(bars[bar_day]["volume"]) > 0:
                    return _decimal(bars[bar_day]["close"])
        raise ValueError(f"unverified_raw_mark: {symbol} {day}")

    def reject_reason(
        self, symbol: str, day: date, price: Decimal | None, *, buy: bool,
    ) -> str | None:
        if self.suspended(symbol, day):
            return "停牌或时段未核实(execution_suspended)"
        if price is None:
            return "执行日缺少原始成交行情(execution_bar_missing)"
        row = self.constraints(symbol).get(day, {})
        status = row.get("limit_status")
        if status in {"verified_no_limit", "reported"} and not self.factor(symbol, day):
            return "缺失公司行动核对基准(execution_adjustment_factor_missing)"
        if status == "verified_no_limit":
            return None
        if status != "reported":
            return "执行日涨跌停证据未核实(execution_limit_unverified)"
        lower, upper = _decimal(row["down_limit"]), _decimal(row["up_limit"])
        if not 0 < lower < upper or not lower <= price <= upper:
            return "原价与冻结涨跌停价不一致(execution_limit_inconsistent)"
        if (buy and price == upper) or (not buy and price == lower):
            return "触及涨跌停且排队成交不可验证(execution_price_limit)"
        return None

    def prior_volume(self, symbol: str, day: date) -> int:
        """Use prior traded sessions only, in shares, for the liquidity estimate."""
        dates, bars = self._bars(symbol)
        prior = dates[:bisect_right(dates, day)]
        volumes = []
        for session in reversed(prior):
            volume = _decimal(bars[session]["volume"])
            if session < day and volume:
                volumes.append(volume)
            if len(volumes) == 20:
                break
        if not volumes:
            return 0
        return int(sum(volumes, Decimal()) / len(volumes))

    def size_cap(self, symbol: str, day: date, participation: float) -> int:
        return int(self.prior_volume(symbol, day) * Decimal(str(participation)))

    def factor(self, symbol: str, day: date) -> Decimal:
        return _decimal(self.constraints(symbol).get(day, {}).get("adj_factor"))
