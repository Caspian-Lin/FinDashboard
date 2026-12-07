"""Frozen A-share session-price simulation and corporate-action evidence."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from functools import lru_cache
from itertools import batched, islice
from typing import Any, cast

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from numpy.typing import NDArray
from pyarrow import compute as pc

from finboard_backtest.research_run.contracts import JsonValue
from finboard_data.cache import utc_timestamp_days
from finboard_data.releases import (
    FrozenReleaseProvider,
    ReleaseDatasetKind,
    ReleasedInstrument,
    research_etf_catalog_entry,
)
from finboard_shared.types import AssetClass, BarPeriod, EtfCategory, InstrumentType, Market

RAW_EXECUTION_KINDS = {
    "raw_bars": ReleaseDatasetKind.BARS,
    "daily_constraints": ReleaseDatasetKind.EQUITY_EXECUTION_DAILY,
    "corporate_actions": ReleaseDatasetKind.CORPORATE_ACTIONS,
}
_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()
_MIN_DAY_NUMBER = date.min.toordinal() - _EPOCH_ORDINAL
_MAX_DAY_NUMBER = date.max.toordinal() - _EPOCH_ORDINAL
_BAR_COLUMNS = ("open", "close", "volume")
_BAR_PREFETCH_WORKERS = 4
_BAR_PREFETCH_WINDOW = 2 * _BAR_PREFETCH_WORKERS
_HALT_SCAN_WORKERS = 4
_HALT_SCAN_BATCH = 4 * _HALT_SCAN_WORKERS
_CONSTRAINT_COLUMN_TYPES = {
    "trade_date": (pa.date32(),),
    "limit_status": (pa.string(), pa.large_string(), pa.null()),
    "up_limit": (pa.float64(), pa.null()),
    "down_limit": (pa.float64(), pa.null()),
    "suspension_events": (pa.list_(pa.string()), pa.large_list(pa.large_string()), pa.null()),
    "adj_factor": (pa.float64(), pa.null()),
}
_NO_FULL_SESSION_HALTS: frozenset[date] = frozenset()
RAW_OPEN_POLICY_VERSION = "settled_open_retry_v1"
RAW_OPEN_CALENDAR_KEY = "raw_open_calendar"
ETF_EXECUTION_EVIDENCE_CONTRACT = "etf_execution_evidence_v1"


def supports_verified_raw_etf(item: ReleasedInstrument) -> bool:
    known = research_etf_catalog_entry(item.code)
    asset_class = (
        AssetClass.COMMODITY if item.etf_category is EtfCategory.COMMODITY else AssetClass.EQUITY
    )
    return (
        item.market is Market.A_SHARE
        and item.instrument_type is InstrumentType.ETF
        and item.etf_category in (EtfCategory.CROSS_BORDER, EtfCategory.COMMODITY)
        and item.asset_class is asset_class
        and (known is None or item.etf_category is known.category)
        and item.execution.lot_size == 100
        and item.execution.price_tick == Decimal("0.001")
        and item.execution.settlement_days == 0
        and item.execution.multiplier == 1
        and item.execution.margin_rate is None
        and not item.execution.allows_short
        and item.execution.stamp_tax_rate == 0
    )


def uses_verified_raw(parameters: Mapping[str, object]) -> bool:
    return parameters.get("execution_price_mode") == "verified_raw"


@dataclass(frozen=True, slots=True)
class RawOpenPolicy:
    delay_sessions: int

    def sessions(self, calendar: list[date] | tuple[date, ...], decision: date) -> tuple[date, date]:
        first = bisect_right(calendar, decision) + self.delay_sessions
        if first + 1 >= len(calendar):
            raise ValueError(f"raw_open_retry_window_uncovered: {decision}")
        return calendar[first], calendar[first + 1]

    def validate_schedule(self, calendar: list[date], decisions: list[date]) -> None:
        retry_day: date | None = None
        for decision in decisions:
            if retry_day is not None and decision < retry_day:
                raise ValueError(f"raw_open_retry_overlaps_next_decision: {decision}")
            _, retry_day = self.sessions(calendar, decision)


def raw_open_policy(parameters: Mapping[str, object]) -> RawOpenPolicy | None:
    if "raw_open_policy" not in parameters:
        return None
    policy = parameters["raw_open_policy"]
    if (
        not uses_verified_raw(parameters)
        or not isinstance(policy, dict)
        or set(policy) - {"version", "delay_sessions"}
        or policy.get("version") != RAW_OPEN_POLICY_VERSION
    ):
        raise ValueError("raw_open_policy_invalid")
    delay = policy.get("delay_sessions", 0)
    if type(delay) is not int or delay not in (0, 1):
        raise ValueError("raw_open_policy_delay_invalid")
    return RawOpenPolicy(delay)


def frozen_raw_open_calendar(parameters: Mapping[str, object]) -> list[date] | None:
    if RAW_OPEN_CALENDAR_KEY not in parameters:
        return None
    raw = parameters[RAW_OPEN_CALENDAR_KEY]
    if not isinstance(raw, list) or not raw or any(not isinstance(day, str) for day in raw):
        raise ValueError("raw_open_calendar_invalid")
    dates = [date.fromisoformat(day) for day in raw]
    if dates != sorted(set(dates)):
        raise ValueError("raw_open_calendar_invalid")
    return dates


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


def _bar_day_numbers(timestamps: pa.ChunkedArray, symbol: str) -> NDArray[np.int32]:
    days = utc_timestamp_days(timestamps)
    if days is not None:
        return cast(NDArray[np.int32], days.astype(np.int32))
    dates = pc.cast(pc.cast(timestamps, pa.date32()), pa.int32())
    if dates.null_count:
        raise ValueError(f"invalid_raw_execution_day: {symbol}")
    return cast(NDArray[np.int32], dates.to_numpy())


def _is_full_session_halt(events: Sequence[str]) -> bool:
    return "S:" in events and not any(event.startswith("R:") for event in events)


def _is_suspended(events: Sequence[str]) -> bool:
    return any(event.startswith("S:") for event in events)


def _etf_suspended_at_open(events: Sequence[str]) -> bool:
    for event in events:
        if event.startswith("S:"):
            start, separator, end = event[2:].partition("-")
            if not separator:
                return True
            try:
                if time.fromisoformat(start) <= time(9, 30) < time.fromisoformat(end):
                    return True
            except ValueError:
                return True
    return False


def _are_sorted_unique_days(values: NDArray[np.int32]) -> bool:
    return not len(values) or bool(
        _MIN_DAY_NUMBER <= int(values[0]) <= int(values[-1]) <= _MAX_DAY_NUMBER
        and (values[:-1] < values[1:]).all()
    )


def _can_index_halt_days(dates: pa.ChunkedArray) -> bool:
    """Check that the projected dates yield the same unique Python day keys."""
    if dates.type != pa.date32() or dates.null_count:
        return False
    if not len(dates):
        return True
    numbers = pc.cast(dates, pa.int32())
    if _are_sorted_unique_days(numbers.to_numpy()):
        return True
    bounds = pc.min_max(numbers).as_py()
    return bool(
        _MIN_DAY_NUMBER <= bounds["min"] <= bounds["max"] <= _MAX_DAY_NUMBER
        and pc.count_distinct(dates).as_py() == len(dates)
    )


@dataclass(frozen=True, slots=True, eq=False)
class _ConstraintRow(Mapping[str, Any]):
    columns: dict[str, pa.ChunkedArray]
    index: int
    _decoded: dict[str, Any] = field(default_factory=dict, init=False)

    def __getitem__(self, key: str) -> Any:
        if key not in self._decoded:
            self._decoded[key] = self.columns[key][self.index].as_py()
        return self._decoded[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.columns)

    def __len__(self) -> int:
        return len(self.columns)


@dataclass(slots=True, eq=False)
class _ConstraintDays(Mapping[date, Mapping[str, Any]]):
    days: memoryview
    columns: dict[str, pa.ChunkedArray]
    # Orders and position checks can reuse the latest session without accumulating rows.
    _last: tuple[date, _ConstraintRow] | None = field(default=None, init=False)

    def __getitem__(self, key: date) -> Mapping[str, Any]:
        if not isinstance(key, date) or isinstance(key, datetime):
            raise KeyError(key)
        last = self._last
        if last is not None and last[0] == key:
            return last[1]
        number = key.toordinal() - _EPOCH_ORDINAL
        index = bisect_left(self.days, number)
        if index == len(self.days) or self.days[index] != number:
            raise KeyError(key)
        row = _ConstraintRow(self.columns, index)
        self._last = (key, row)
        return row

    def __iter__(self) -> Iterator[date]:
        return (date.fromordinal(day + _EPOCH_ORDINAL) for day in self.days)

    def __len__(self) -> int:
        return len(self.days)


def _indexed_constraints(rows: pa.Table) -> _ConstraintDays | None:
    """Validate the full history before allowing per-session scalar conversion."""
    columns = dict(zip(rows.column_names, rows.columns, strict=True))
    if (
        "trade_date" not in columns
        or len(columns) != rows.num_columns
        or any(
            column.type not in _CONSTRAINT_COLUMN_TYPES.get(name, ())
            for name, column in columns.items()
        )
    ):
        return None
    dates = columns["trade_date"]
    if dates.null_count:
        return None
    days = pc.cast(dates, pa.int32()).to_numpy()
    if not _are_sorted_unique_days(days):
        return None
    try:
        rows.validate(full=True)
    except pa.ArrowInvalid:
        # Let the original materialization surface the original conversion error.
        return None
    return _ConstraintDays(memoryview(days), columns)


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

    _loaded_bar_symbols: set[str] | None = None

    def __init__(
        self,
        provider_for: Callable[[str], FrozenReleaseProvider],
        parameters: Mapping[str, JsonValue],
        calendar: list[date],
    ) -> None:
        self.calendar = calendar
        self._strict_halts = raw_open_policy(parameters) is not None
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
        # Keep up to one A-share universe as compact, verified Arrow columns.
        self._bars = lru_cache(maxsize=6_000)(self._read_bars)
        # A warm hint only. The bounded cache can still reload a previously seen symbol.
        self._loaded_bar_symbols = set()
        self.constraints = lru_cache(maxsize=256)(self._read_constraints)
        self.actions = lru_cache(maxsize=256)(self._read_actions)
        self._full_session_halt_days: dict[str, frozenset[date]] = {}

    def _read_columns(self, role: str, symbol: str, columns: list[str]) -> pa.Table | None:
        item = self._instruments[role].get(symbol)
        if item is None:
            return None
        path = self._providers[role].verified_artifact_path(item)
        return pq.ParquetFile(path).read(columns=columns, use_threads=False)

    def _rows(self, role: str, symbol: str, columns: list[str]) -> list[dict[str, Any]]:
        rows = self._read_columns(role, symbol, columns)
        return cast(list[dict[str, Any]], rows.to_pylist()) if rows is not None else []

    def _read_bars(self, symbol: str) -> tuple[NDArray[np.int32], pa.Table]:
        raw = self._instruments["raw_bars"].get(symbol)
        if raw is None:
            return np.empty(0, dtype=np.int32), pa.table({name: [] for name in _BAR_COLUMNS})
        if raw.instrument_type is InstrumentType.ETF:
            if not supports_verified_raw_etf(raw):
                raise ValueError(f"raw_execution_etf_classification_unsupported: {symbol}")
            for role in ("daily_constraints", "corporate_actions"):
                evidence = self._instruments[role].get(symbol)
                report = self._providers[role].release.quality_report
                if (
                    evidence is None or not evidence.ready or evidence.etf_category is not raw.etf_category
                    or report.get("evidence_contract") != ETF_EXECUTION_EVIDENCE_CONTRACT
                    or report.get("raw_release_checksum") != self._providers["raw_bars"].release.release_checksum
                ):
                    raise ValueError(f"raw_execution_etf_evidence_missing: {symbol} {role}")
        elif raw.instrument_type is not InstrumentType.STOCK:
            raise ValueError(f"raw_execution_stock_required: {symbol}")
        path = self._providers["raw_bars"].verified_artifact_path(raw)
        bars = pq.ParquetFile(path).read(columns=["timestamp", *_BAR_COLUMNS], use_threads=False)
        day_numbers = _bar_day_numbers(bars["timestamp"], symbol)
        if (day_numbers[1:] < day_numbers[:-1]).any():
            order = day_numbers.argsort(kind="stable")
            day_numbers = day_numbers[order]
            bars = bars.take(order)
        if (day_numbers[1:] == day_numbers[:-1]).any():
            raise ValueError(f"duplicate_raw_execution_day: {symbol}")
        prices = bars.select(_BAR_COLUMNS)
        if self._loaded_bar_symbols is not None:
            self._loaded_bar_symbols.add(symbol)
        return day_numbers, prices

    @contextmanager
    def prefetch_bars(self, symbols: Sequence[str]) -> Iterator[Iterable[str]]:
        """Warm cold symbol reads while yielding symbols in decision order."""
        seen = self._loaded_bar_symbols
        cold = [symbol for symbol in symbols if symbol not in seen] if seen is not None else []
        if len(cold) < _BAR_PREFETCH_WINDOW:
            yield symbols
            return
        executor = ThreadPoolExecutor(
            max_workers=_BAR_PREFETCH_WORKERS, thread_name_prefix="research-raw-bars",
        )
        try:
            with closing(self._ordered_bar_reads(executor, symbols, cold)) as ordered:
                yield ordered
        finally:
            executor.shutdown(wait=True, cancel_futures=True)

    def _ordered_bar_reads(
        self,
        executor: ThreadPoolExecutor,
        symbols: Sequence[str],
        cold: Sequence[str],
    ) -> Generator[str, None, None]:
        remaining = iter(cold)
        pending = {
            symbol: executor.submit(self._bars, symbol)
            for symbol in islice(remaining, _BAR_PREFETCH_WINDOW)
        }
        for symbol in symbols:
            future = pending.pop(symbol, None)
            if future is not None:
                future.result()
            # Finish this symbol's entire decision quote before observing a later read error.
            yield symbol
            if future is not None and (next_symbol := next(remaining, None)) is not None:
                pending[next_symbol] = executor.submit(self._bars, next_symbol)

    def _read_constraints(self, symbol: str) -> Mapping[date, Mapping[str, Any]]:
        rows = self._read_columns("daily_constraints", symbol, list(_CONSTRAINT_COLUMN_TYPES))
        if rows is None:
            return {}
        indexed = _indexed_constraints(rows)
        if indexed is not None:
            return indexed
        by_day = {_day(row["trade_date"]): row for row in rows.to_pylist()}
        if len(by_day) != rows.num_rows:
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
        dates, bars = self._bars(symbol)
        day_number = day.toordinal() - _EPOCH_ORDINAL
        index = bisect_left(dates, day_number)
        if index == len(dates) or dates[index] != day_number:
            return None
        return (_decimal(bars[field][index].as_py()) or None) if _decimal(bars["volume"][index].as_py()) else None

    def suspended(self, symbol: str, day: date) -> bool:
        row = self.constraints(symbol).get(day, {})
        return _is_suspended(row.get("suspension_events") or ())

    def _halt_projection(self, symbol: str) -> tuple[list[date], bool]:
        rows = self._read_columns("daily_constraints", symbol, ["trade_date", "suspension_events"])
        if rows is None:
            return [], False
        populated = rows.filter(pc.greater(pc.list_value_length(rows["suspension_events"]), 0))
        halt_days = [
            _day(row["trade_date"]) for row in populated.to_pylist()
            if _is_full_session_halt(row["suspension_events"] or ())
        ]
        # mark() can reuse the projection only if _read_constraints would accept the day keys.
        indexable = (
            self._strict_halts and "trade_date" in rows.column_names
            and _can_index_halt_days(rows["trade_date"])
        )
        return halt_days, indexable

    def _iter_halt_projections(self) -> Generator[tuple[str, list[date], bool], None, None]:
        symbols = self._instruments["daily_constraints"]
        if len(symbols) < _HALT_SCAN_BATCH:
            for symbol in symbols:
                halt_days, indexable = self._halt_projection(symbol)
                yield symbol, halt_days, indexable
            return
        executor = ThreadPoolExecutor(max_workers=_HALT_SCAN_WORKERS, thread_name_prefix="research-halts")
        try:
            for batch in batched(symbols, _HALT_SCAN_BATCH):
                # Read ahead within one batch and report results and failures in release order.
                for symbol, (halt_days, indexable) in zip(
                    batch, executor.map(self._halt_projection, batch), strict=True,
                ):
                    yield symbol, halt_days, indexable
        finally:
            executor.shutdown(wait=True, cancel_futures=True)

    def full_session_halts(self) -> list[tuple[date, str, datetime]]:
        records: list[tuple[date, str, datetime]] = []
        halt_days_by_symbol: dict[str, frozenset[date]] = {}
        with closing(self._iter_halt_projections()) as projections:
            for symbol, halt_days, indexable in projections:
                records.extend((day, symbol, datetime.combine(day, time(1, 30), UTC)) for day in halt_days)
                if indexable:
                    halt_days_by_symbol[symbol] = (
                        frozenset(halt_days) if halt_days else _NO_FULL_SESSION_HALTS
                    )
        # Publish only a complete scan, including entries with no full halt.
        self._full_session_halt_days = halt_days_by_symbol
        return records

    def mark(self, symbol: str, day: date) -> Decimal:
        price = self.bar_price(symbol, day, "close")
        halted_all_day = False
        if price is None or self._strict_halts:
            halt_days = self._full_session_halt_days.get(symbol)
            if halt_days is None:
                row = self.constraints(symbol).get(day, {})
                halted_all_day = _is_full_session_halt(row.get("suspension_events") or ())
            else:
                halted_all_day = day in halt_days
        if price is not None and halted_all_day:
            raise ValueError(f"raw_execution_halt_bar_conflict: {symbol} {day}")
        if price is not None:
            return price
        dates, bars = self._bars(symbol)
        if halted_all_day:
            day_number = day.toordinal() - _EPOCH_ORDINAL
            volumes, closes = bars["volume"], bars["close"]
            for index in range(bisect_right(dates, day_number) - 1, -1, -1):
                if _decimal(volumes[index].as_py()):
                    return _decimal(closes[index].as_py())
        raise ValueError(f"unverified_raw_mark: {symbol} {day}")

    def share_change_dates(self, symbol: str, through: date) -> tuple[date, ...]:
        return tuple(sorted({
            action.ex or action.record
            for actions in self.actions(symbol).values() for action in actions
            if (action.ex or action.record) <= through
            and (action.shares > 0 or action.kind == "rights_offering")
        }))

    def total_return(self, symbol: str, sessions: Sequence[date]) -> float:
        """Reinvest verified pre-tax distributions at ex-date closing prices."""
        on_ex_date: dict[date, list[Distribution]] = defaultdict(list)
        for actions in self.actions(symbol).values():
            for action in actions:
                if action.ex is not None and sessions[0] < action.ex <= sessions[-1]:
                    on_ex_date[action.ex].append(action)
        previous = self.mark(symbol, sessions[0])
        previous_factor = self.factor(symbol, sessions[0])
        wealth = Decimal(1)
        for day in sessions[1:]:
            close, factor = self.mark(symbol, day), self.factor(symbol, day)
            actions_today = on_ex_date.get(day, ())
            if not previous_factor or not factor or (factor != previous_factor and not actions_today):
                raise ValueError(f"raw_return_unverified_adjustment: {symbol} {day}")
            if any(
                action.kind != "cash_or_stock_distribution" or action.announced is None
                or action.announced >= day or action.record >= day for action in actions_today
            ):
                raise ValueError(f"raw_return_unverified_corporate_action: {symbol} {day}")
            cash = sum((action.cash for action in actions_today), Decimal())
            shares = sum((action.shares for action in actions_today), Decimal())
            wealth *= (close * (1 + shares) + cash) / previous
            previous, previous_factor = close, factor
        return float(wealth - 1)

    def prior_close(self, symbol: str, day: date) -> Decimal | None:
        """Last traded close strictly before the opening order's session."""
        dates, bars = self._bars(symbol)
        prior = bisect_left(dates, day.toordinal() - _EPOCH_ORDINAL)
        for index in range(prior - 1, -1, -1):
            if _decimal(bars["volume"][index].as_py()):
                return _decimal(bars["close"][index].as_py()) or None
        return None

    def reject_reason(
        self, symbol: str, day: date, price: Decimal | None, *, buy: bool,
    ) -> str | None:
        row = self.constraints(symbol).get(day, {})
        events = row.get("suspension_events") or ()
        raw = self._instruments["raw_bars"].get(symbol)
        halted = (
            _etf_suspended_at_open(events)
            if raw is not None and raw.instrument_type is InstrumentType.ETF
            else _is_suspended(events)
        )
        if halted:
            return "停牌或时段未核实(execution_suspended)"
        if price is None:
            return "执行日缺少原始成交行情(execution_bar_missing)"
        status = row.get("limit_status")
        if status in {"verified_no_limit", "reported"} and not _decimal(row.get("adj_factor")):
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
        prior = bisect_left(dates, day.toordinal() - _EPOCH_ORDINAL)
        volumes = bars["volume"]
        lookback = 20
        start = max(0, prior - lookback)
        recent = volumes.slice(start, prior - start).to_pylist()
        observed = [volume for value in reversed(recent) if (volume := _decimal(value))]
        if len(observed) < lookback:
            for index in range(start - 1, -1, -1):
                if volume := _decimal(volumes[index].as_py()):
                    observed.append(volume)
                if len(observed) == lookback:
                    break
        if not observed:
            return 0
        return int(sum(observed, Decimal()) / len(observed))

    def size_cap(self, symbol: str, day: date, participation: float) -> int:
        return int(self.prior_volume(symbol, day) * Decimal(str(participation)))

    def factor(self, symbol: str, day: date) -> Decimal:
        return _decimal(self.constraints(symbol).get(day, {}).get("adj_factor"))
