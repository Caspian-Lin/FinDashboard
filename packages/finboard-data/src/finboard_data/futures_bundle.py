"""从已授权的供应方文件构建冻结期货研究数据包。"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from itertools import groupby
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, cast
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq

from finboard_data.futures_inputs import (
    FUTURES_EXECUTION_DAILY_FIELDS,
    FUTURES_INTRADAY_FIELDS,
    FuturesEventKind,
    FuturesExecutionDaily,
    FuturesMarketEvent,
    _date,
    _source,
    _time,
    normalize_futures_exchange,
    normalize_futures_symbol,
    validate_futures_daily_sequence,
    validate_futures_market_sequence,
)
from finboard_data.release_bundle import (
    BundleCalendarDay,
    ReleaseBundleError,
    _valid_component,
    export_release_bundle,
)
from finboard_data.releases import (
    RELEASE_FIELDS,
    RELEASE_SCHEMA_VERSION,
    DatasetQualityStatus,
    ExecutionMetadata,
    ReleaseDatasetKind,
    ReleasedInstrument,
    ResearchDatasetRelease,
    _build_capabilities,
    _read_futures_rows,
    _release_checksum,
    _sha256_file,
    _write_manifest,
)
from finboard_shared.types import AssetClass, BarPeriod, InstrumentType, ListingStatus, Market

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from finboard_data.release_bundle import ReleaseBundle

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_DAILY = ReleaseDatasetKind.FUTURES_EXECUTION_DAILY
_INTRADAY = ReleaseDatasetKind.FUTURES_INTRADAY
_BARS = ReleaseDatasetKind.BARS
_FIELDS = {_DAILY: FUTURES_EXECUTION_DAILY_FIELDS, _INTRADAY: FUTURES_INTRADAY_FIELDS, _BARS: RELEASE_FIELDS}
_TIMESTAMP = pa.timestamp("us", tz="UTC")
_DAILY_SCHEMA = pa.schema([
    (field, {
        "trade_date": pa.date32(),
        "session_open_at": _TIMESTAMP,
        "session_close_at": _TIMESTAMP,
        "available_at": _TIMESTAMP,
        "rules_available_at": _TIMESTAMP,
        "last_trade_date": pa.date32(),
        "delivery_start_date": pa.date32(),
        "volume": pa.int64(),
        "open_interest": pa.int64(),
    }.get(field, pa.string()))
    for field in ("symbol", "source", *FUTURES_EXECUTION_DAILY_FIELDS)
])
_INTRADAY_SCHEMA = pa.schema([
    (field, {
        "trade_date": pa.date32(),
        "event_at": _TIMESTAMP,
        "available_at": _TIMESTAMP,
        "sequence": pa.int64(),
        "volume": pa.int64(),
        "cumulative_volume": pa.int64(),
        "bid_size": pa.int64(),
        "ask_size": pa.int64(),
    }.get(field, pa.string()))
    for field in ("symbol", "source", *FUTURES_INTRADAY_FIELDS)
])
_BARS_SCHEMA = pa.schema([
    ("timestamp", _TIMESTAMP),
    *[(field, pa.float64()) for field in RELEASE_FIELDS if field != "timestamp"],
    ("source", pa.string()),
])


@dataclass(frozen=True, slots=True)
class _Contract:
    code: str
    name: str
    list_date: date
    last_trade_date: date
    delivery_start_date: date | None
    available_at: datetime

    @property
    def exchange(self) -> str:
        return self.code.split(".")[1]


def _json_rows(path: Path) -> Iterator[tuple[int, dict[str, object]]]:
    with path.open(encoding="utf-8-sig") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line, parse_float=Decimal)
                if not isinstance(row, dict):
                    raise ValueError("futures_json_object_required")
            except ValueError as exc:
                raise ReleaseBundleError(f"{path.name}:{line_no}: {exc}") from exc
            yield line_no, row


def _input_symbol(row: dict[str, object]) -> str:
    month = row.get("delivery_month")
    return normalize_futures_symbol(str(row["symbol"]), delivery_month=_date(month) if month is not None else None)


def _load_contracts(path: Path, start: date, end: date) -> dict[str, _Contract]:
    contracts: dict[str, _Contract] = {}
    for line, row in _json_rows(path):
        try:
            code = _input_symbol(row)
            name = _source(row["name"], "name")
            list_date = _date(row["list_date"])
            last_trade = _date(row["last_trade_date"])
            delivery = row.get("delivery_start_date")
            delivery_start = _date(delivery) if delivery is not None else None
            available_at = _time(row["available_at"], "contract.available_at")
            if (
                len(name) > 100
                or last_trade < start
                or list_date > min(last_trade, end)
                or (delivery_start is not None and delivery_start < list_date)
            ):
                raise ValueError(f"futures_contract_lifecycle_invalid: {code}")
            if code in contracts:
                raise ValueError(f"futures_duplicate_contract: {code}")
        except (KeyError, ValueError) as exc:
            raise ReleaseBundleError(f"{path.name}:{line}: {exc}") from exc
        contracts[code] = _Contract(code, name, list_date, last_trade, delivery_start, available_at)
    if not contracts:
        raise ReleaseBundleError("futures_empty_contract_file")
    return contracts


def _data_source(value: object) -> str:
    source = _source(value, "source")
    if len(source) > 32 or source != source.strip():
        raise ValueError(f"futures_invalid_source: {source}")
    return source


def _load_calendar(
    path: Path, exchanges: set[str], start: date, end: date,
) -> dict[str, dict[date, BundleCalendarDay]]:
    by_exchange: dict[str, dict[date, BundleCalendarDay]] = {exchange: {} for exchange in exchanges}
    for line, row in _json_rows(path):
        try:
            exchange = normalize_futures_exchange(str(row["exchange"]))
            day = _date(row["cal_date"])
            opened = row["is_open"]
            source = _data_source(row["source"])
            if exchange not in exchanges or not start <= day <= end or type(opened) is not bool:
                raise ValueError(f"futures_calendar_row_invalid: {exchange} {day}")
            if day in by_exchange[exchange]:
                raise ValueError(f"futures_duplicate_calendar_date: {exchange} {day}")
            by_exchange[exchange][day] = BundleCalendarDay(exchange, day, opened, source)
        except (KeyError, ValueError) as exc:
            raise ReleaseBundleError(f"{path.name}:{line}: {exc}") from exc
    required_days = (end - start).days + 1
    for exchange, days in by_exchange.items():
        if len(days) != required_days:
            missing = next(start + timedelta(days=i) for i in range(required_days) if start + timedelta(days=i) not in days)
            raise ReleaseBundleError(f"futures_calendar_incomplete: {exchange} {missing}")
    return by_exchange


def _contract_groups(
    path: Path, contracts: dict[str, _Contract],
) -> Iterator[tuple[_Contract, Iterator[tuple[int, dict[str, object]]]]]:
    def key(item: tuple[int, dict[str, object]]) -> str:
        line, row = item
        try:
            return _input_symbol(row)
        except (KeyError, ValueError) as exc:
            raise ReleaseBundleError(f"{path.name}:{line}: {exc}") from exc

    seen: set[str] = set()
    for code, group in groupby(_json_rows(path), key=key):
        if code not in contracts or code in seen:
            raise ReleaseBundleError(f"{path.name}: futures_contract_group_invalid: {code}")
        seen.add(code)
        yield contracts[code], group


def _read_daily_contract(
    path: Path,
    contract: _Contract,
    group: Iterator[tuple[int, dict[str, object]]],
    *,
    source: str,
    calendar: Sequence[date],
    start: date,
) -> list[FuturesExecutionDaily]:
    records = []
    expected_days = [day for day in calendar if contract.list_date <= day <= contract.last_trade_date]
    previous_open_days = dict(zip(calendar[1:], calendar[:-1], strict=True))
    for line, raw in group:
        try:
            lifecycle = {
                "last_trade_date": contract.last_trade_date,
                "delivery_start_date": contract.delivery_start_date,
            }
            for field, expected in lifecycle.items():
                reported = raw.get(field)
                if field in raw and (_date(reported) if reported is not None else None) != expected:
                    raise ValueError(f"futures_daily_lifecycle_mismatch: {contract.code} {field}")
            record = FuturesExecutionDaily.from_dict({**raw, **lifecycle, "symbol": contract.code})
            if contract.available_at > record.session_open_at:
                raise ValueError(f"futures_contract_not_announced: {contract.code} {record.trade_date}")
            open_date = record.session_open_at.astimezone(_SHANGHAI).date()
            previous_open = previous_open_days.get(record.trade_date)
            if open_date != record.trade_date and not (
                open_date == previous_open or (previous_open is None and open_date < start)
            ):
                raise ValueError(f"futures_night_session_date_invalid: {contract.code} {record.trade_date}")
        except (KeyError, ValueError) as exc:
            raise ReleaseBundleError(f"{path.name}:{line}: {exc}") from exc
        records.append(record)
    validate_futures_daily_sequence(records, symbol=contract.code, source=source)
    actual_days = {record.trade_date for record in records}
    if actual_days != set(expected_days):
        missing = sorted(set(expected_days) - actual_days)
        unexpected = sorted(actual_days - set(expected_days))
        raise ReleaseBundleError(f"futures_daily_coverage_invalid: {contract.code} missing={missing[:5]} extra={unexpected[:5]}")
    return records


def _parquet_row(record: FuturesExecutionDaily | FuturesMarketEvent) -> dict[str, object]:
    row: dict[str, object] = asdict(record)
    for key, value in row.items():
        if isinstance(value, (Decimal, StrEnum)):
            row[key] = str(value)
        elif isinstance(value, datetime):
            row[key] = value.astimezone(UTC)
    return row


def _released_instrument(
    contract: _Contract, record: FuturesExecutionDaily, path: Path, release_dir: Path, *,
    row_count: int, start: date, end: date, expected: int, missing: int, suspended: int,
    source: str, issues: tuple[str, ...] = (), ready: bool = True,
) -> ReleasedInstrument:
    return ReleasedInstrument(
        code=contract.code,
        name=contract.name,
        market=Market.FUTURE,
        instrument_type=InstrumentType.FUTURES,
        asset_class=AssetClass.DERIVATIVE,
        available_at=contract.available_at,
        execution=ExecutionMetadata(
            lot_size=Decimal(1), price_tick=record.tick_size, settlement_days=0,
            multiplier=record.multiplier, margin_rate=record.margin_rate,
            commission_rate=record.open_fee_rate, commission_min=Decimal(0),
            trading_calendar=contract.exchange, allows_short=True,
        ),
        artifact_path=path.relative_to(release_dir).as_posix(),
        artifact_checksum=_sha256_file(path),
        artifact_size=path.stat().st_size,
        row_count=row_count,
        start_date=start,
        end_date=end,
        expected_sessions=expected,
        missing_sessions=missing,
        suspended_sessions=suspended,
        anomaly_count=0,
        coverage_pct=Decimal(expected - missing) / Decimal(expected),
        category="futures",
        ready=ready,
        sources=(source,),
        issues=issues,
        exchange=contract.exchange,
        list_date=contract.list_date,
        delist_date=contract.last_trade_date,
    )


def _write_daily_contract(
    contract: _Contract, records: list[FuturesExecutionDaily], *,
    daily_dir: Path, bars_dir: Path,
) -> tuple[ReleasedInstrument, ReleasedInstrument]:
    daily_path = daily_dir / _DAILY.value / f"{contract.code}.parquet"
    pq.write_table(
        pa.Table.from_pylist([_parquet_row(row) for row in records], schema=_DAILY_SCHEMA),
        daily_path, compression="zstd",
    )
    bars_path = bars_dir / _BARS.value / f"{contract.code}_1d_none.parquet"
    bar_rows: list[dict[str, object]] = []
    for row in records:
        if row.volume == 0:
            continue
        numbers = {
            field: float(cast("Decimal | int", getattr(row, field)))
            for field in RELEASE_FIELDS if field != "timestamp"
        }
        if not all(isfinite(value) for value in numbers.values()):
            raise ReleaseBundleError(f"futures_bar_overflow: {row.symbol} {row.trade_date}")
        bar_rows.append({"timestamp": row.session_close_at.astimezone(UTC), "source": row.source, **numbers})
    pq.write_table(pa.Table.from_pylist(bar_rows, schema=_BARS_SCHEMA), bars_path, compression="zstd")
    first, last = records[0], records[-1]
    suspended = len(records) - len(bar_rows)
    daily = _released_instrument(
        contract, first, daily_path, daily_dir, row_count=len(records),
        start=first.trade_date, end=last.trade_date, expected=len(records),
        missing=0, suspended=suspended, source=first.source,
    )
    bars = replace(
        daily, artifact_path=bars_path.relative_to(bars_dir).as_posix(),
        artifact_checksum=_sha256_file(bars_path), artifact_size=bars_path.stat().st_size, row_count=len(bar_rows),
    )
    return daily, bars


def _market_rows(
    path: Path, contract: _Contract, group: Iterator[tuple[int, dict[str, object]]],
) -> Iterator[FuturesMarketEvent]:
    for line, raw in group:
        try:
            yield FuturesMarketEvent.from_dict({**raw, "symbol": contract.code})
        except (KeyError, ValueError) as exc:
            raise ReleaseBundleError(f"{path.name}:{line}: {exc}") from exc


def _write_intraday_contract(
    contract: _Contract, records: Iterator[FuturesMarketEvent], *,
    intraday_dir: Path, daily_dir: Path, daily: ReleasedInstrument, source: str,
) -> ReleasedInstrument:
    daily_rows = _read_futures_rows(daily_dir / daily.artifact_path, daily.start_date, daily.end_date)
    sessions = {row.trade_date: row for row in map(FuturesExecutionDaily.from_dict, daily_rows)}
    intraday_path = intraday_dir / _INTRADAY.value / f"{contract.code}.parquet"
    last: date | None = None
    kind: FuturesEventKind | None = None
    observed_days = []
    rows = 0
    with pq.ParquetWriter(intraday_path, _INTRADAY_SCHEMA, compression="zstd") as writer:
        for day, events in groupby(records, key=lambda row: row.trade_date):
            batch = list(events)
            session = sessions.get(day)
            if session is None or (last is not None and day <= last) or (kind is not None and batch[0].kind != kind):
                raise ReleaseBundleError(f"futures_intraday_session_invalid: {contract.code} {day}")
            validate_futures_market_sequence(batch, symbol=contract.code, source=source)
            if any(not session.session_open_at <= item.event_at <= session.session_close_at for item in batch):
                raise ReleaseBundleError(f"futures_intraday_outside_session: {contract.code} {day}")
            volume = (
                sum(item.volume or 0 for item in batch) if batch[0].kind is FuturesEventKind.MINUTE_BAR
                else batch[-1].cumulative_volume or 0
            )
            if volume > session.volume:
                raise ReleaseBundleError(f"futures_intraday_volume_exceeds_daily: {contract.code} {day}")
            writer.write_table(pa.Table.from_pylist([_parquet_row(row) for row in batch], schema=_INTRADAY_SCHEMA))
            rows += len(batch)
            last = day
            kind = batch[0].kind
            observed_days.append(day)
    missing = len(sessions) - len(observed_days)
    return _released_instrument(
        contract, sessions[observed_days[0]], intraday_path, intraday_dir, row_count=rows,
        start=observed_days[0], end=observed_days[-1], expected=len(sessions), missing=missing,
        suspended=0, source=source, issues=("sample_completeness_unverified",), ready=False,
    )


def _freeze_manifest(
    root: Path, release_id: str, kind: ReleaseDatasetKind, source: str, start: date, end: date,
    items: list[ReleasedInstrument], published_at: datetime,
) -> ResearchDatasetRelease:
    items = sorted(
        (replace(item, status=ListingStatus.DELISTED if item.delist_date and item.delist_date <= end else ListingStatus.ACTIVE)
         for item in items),
        key=lambda item: item.code,
    )
    rules: tuple[tuple[str, str], ...]
    limits: tuple[str, ...]
    if kind is _DAILY:
        rules = (
            ("available_at", "供应方发布日行情和官方结算的最晚实际时点"),
            ("rules_available_at", "盘前可取得当日规则的时点"),
        )
        limits = ()
    elif kind is _INTRADAY:
        rules = (("available_at", "供应方实际发布或可验证的采集时点"),)
        limits = ("盘中样本覆盖按有数据的交易日计。完整性与逐笔成交未确认。",)
    else:
        rules = (("timestamp", "交易日会话结束时间"),)
        limits = ("本发布供资产目录和普通日线参考。正式期货信号及结算使用配对执行日表的实际可见时间。",)
    release = ResearchDatasetRelease(
        release_id=release_id,
        dataset_name="multi_asset_mixed" if kind is _BARS else kind.value,
        version=release_id,
        schema_version=RELEASE_SCHEMA_VERSION,
        code_version="futures_bundle_v1",
        source=source,
        dataset_kind=kind,
        start_date=start,
        end_date=end,
        period=BarPeriod.D1,
        adjustment="none",
        fields=_FIELDS[kind],
        availability_rules=rules,
        published_at=published_at,
        instruments=tuple(items),
        capabilities=tuple(_build_capabilities(items, ())),
        quality_status=DatasetQualityStatus.WARNINGS if kind is _INTRADAY else DatasetQualityStatus.PASSED,
        quality_report={
            "missing_sessions": sum(item.missing_sessions for item in items),
            "suspended_sessions": sum(item.suspended_sessions for item in items),
        },
        known_limitations=limits,
        storage_uri=release_id,
    )
    release = replace(release, release_checksum=_release_checksum(release))
    _write_manifest(root / release_id, release)
    return release


def build_futures_bundle(
    destination: Path, *,
    contracts_file: Path, daily_file: Path, calendar_file: Path,
    release_prefix: str, source: str, start: date, end: date,
    intraday_file: Path | None = None, intraday_source: str | None = None,
) -> ReleaseBundle:
    """验证交易日和规则证据并导出普通日线、执行日表和可选盘中样本。"""
    if start > end or (intraday_source is not None and intraday_file is None):
        raise ReleaseBundleError("futures_bundle_arguments_invalid")
    source = _data_source(source)
    event_source = source if intraday_source is None else _data_source(intraday_source)
    release_ids = {
        kind: _valid_component(f"{release_prefix}-{suffix}")
        for kind, suffix in ((_BARS, "bars"), (_DAILY, "execution"), (_INTRADAY, "intraday"))
    }
    if any(len(value) > 128 for value in release_ids.values()):
        raise ReleaseBundleError("futures_release_id_too_long")
    contracts = _load_contracts(contracts_file, start, end)
    calendar = _load_calendar(calendar_file, {item.exchange for item in contracts.values()}, start, end)
    trading = {exchange: sorted(day for day, row in days.items() if row.is_open) for exchange, days in calendar.items()}
    for contract in contracts.values():
        for day in (contract.list_date, contract.last_trade_date):
            if start <= day <= end and not calendar[contract.exchange][day].is_open:
                raise ReleaseBundleError(f"futures_contract_date_not_trading: {contract.code} {day}")

    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".futures-bundle-") as temporary:
        root = Path(temporary)
        bars_dir, daily_dir = root / release_ids[_BARS], root / release_ids[_DAILY]
        (bars_dir / _BARS.value).mkdir(parents=True)
        (daily_dir / _DAILY.value).mkdir(parents=True)
        daily_items: dict[str, ReleasedInstrument] = {}
        bars_items = []
        for contract, group in _contract_groups(daily_file, contracts):
            records = _read_daily_contract(
                daily_file, contract, group, source=source, calendar=trading[contract.exchange], start=start,
            )
            daily_item, bars_item = _write_daily_contract(contract, records, daily_dir=daily_dir, bars_dir=bars_dir)
            daily_items[contract.code] = daily_item
            bars_items.append(bars_item)
        if set(contracts) != set(daily_items):
            missing = ",".join(sorted(set(contracts) - set(daily_items)))
            raise ReleaseBundleError(f"futures_daily_contract_missing: {missing}")
        published_at = datetime.now(UTC)
        releases = [
            _freeze_manifest(root, release_ids[_BARS], _BARS, source, start, end, bars_items, published_at),
            _freeze_manifest(root, release_ids[_DAILY], _DAILY, source, start, end, list(daily_items.values()), published_at),
        ]
        if intraday_file is not None:
            intraday_dir = root / release_ids[_INTRADAY]
            (intraday_dir / _INTRADAY.value).mkdir(parents=True)
            samples = [
                _write_intraday_contract(
                    contract, _market_rows(intraday_file, contract, group), intraday_dir=intraday_dir,
                    daily_dir=daily_dir, daily=daily_items[contract.code], source=event_source,
                )
                for contract, group in _contract_groups(intraday_file, contracts)
            ]
            if not samples:
                raise ReleaseBundleError("futures_empty_intraday_file")
            releases.append(_freeze_manifest(
                root, release_ids[_INTRADAY], _INTRADAY, event_source, start, end, samples, published_at,
            ))
        return export_release_bundle(
            destination, root, releases,
            [calendar[exchange][day] for exchange in sorted(calendar) for day in sorted(calendar[exchange])],
        )

def verify_futures_bundle_records(
    staging: Path, bundle: ReleaseBundle, checkpoint: Callable[[], None] | None,
) -> None:
    """提交登记前复验外部生成包的合约身份、交易日覆盖及记录内容。"""
    for release in bundle.releases:
        if release.dataset_kind not in (_DAILY, _INTRADAY):
            continue
        calendar: dict[str, list[BundleCalendarDay]] = {}
        for day in bundle.calendar:
            if release.start_date <= day.cal_date <= release.end_date:
                calendar.setdefault(day.exchange, []).append(day)
        for item in release.instruments:
            try:
                exchange = normalize_futures_symbol(item.code).rsplit(".", 1)[1]
                days = calendar.get(exchange, [])
                if (
                    len(days) != (release.end_date - release.start_date).days + 1
                    or item.exchange != exchange
                    or item.market is not Market.FUTURE
                    or item.instrument_type is not InstrumentType.FUTURES
                    or item.list_date is None
                    or item.delist_date is None
                    or item.list_date > item.delist_date
                ):
                    raise ValueError("futures_manifest_identity_or_calendar_invalid")
                expected = [
                    day.cal_date for day in days
                    if day.is_open and item.list_date <= day.cal_date <= item.delist_date
                ]
                path = staging / release.release_id / item.artifact_path
                if release.dataset_kind is _DAILY:
                    _verify_execution_rows(path, release, item, expected, checkpoint)
                else:
                    _verify_sample_rows(path, release, item, expected, checkpoint)
            except (ValueError, KeyError, TypeError) as exc:
                raise ReleaseBundleError(f"bundle_futures_records_invalid:{release.release_id}:{item.code}:{exc}") from exc


def _futures_parquet_rows(
    path: Path, schema: pa.Schema, checkpoint: Callable[[], None] | None,
) -> Iterator[dict[str, object]]:
    with pq.ParquetFile(path) as parquet:
        if parquet.schema_arrow != schema:
            raise ValueError("futures_parquet_schema_invalid")
        for batch in parquet.iter_batches(use_threads=False):
            if checkpoint is not None:
                checkpoint()
            yield from batch.to_pylist()


def _verify_execution_rows(
    path: Path, release: ResearchDatasetRelease, item: ReleasedInstrument, expected: list[date],
    checkpoint: Callable[[], None] | None,
) -> None:
    records = [
        FuturesExecutionDaily.from_dict(row)
        for row in _futures_parquet_rows(path, _DAILY_SCHEMA, checkpoint)
    ]
    validate_futures_daily_sequence(records, symbol=item.code, source=release.source)
    if (
        not records
        or [row.trade_date for row in records] != expected
        or (records[0].trade_date, records[-1].trade_date) != (item.start_date, item.end_date)
        or item.expected_sessions != len(expected)
        or item.suspended_sessions != sum(record.volume == 0 for record in records)
        or item.missing_sessions != 0
        or not item.ready
        or item.coverage_pct != Decimal(1)
        or item.available_at > records[0].session_open_at
        or any(row.last_trade_date != item.delist_date for row in records)
    ):
        raise ValueError("futures_execution_coverage_invalid")


def _verify_sample_rows(
    path: Path, release: ResearchDatasetRelease, item: ReleasedInstrument, expected: list[date],
    checkpoint: Callable[[], None] | None,
) -> None:
    records = (
        FuturesMarketEvent.from_dict(row)
        for row in _futures_parquet_rows(path, _INTRADAY_SCHEMA, checkpoint)
    )
    days: list[date] = []
    kind: FuturesEventKind | None = None
    expected_set = set(expected)
    for day, rows in groupby(records, key=lambda row: row.trade_date):
        batch = list(rows)
        validate_futures_market_sequence(batch, symbol=item.code, source=release.source)
        if day not in expected_set or (days and day <= days[-1]) or (kind is not None and batch[0].kind != kind):
            raise ValueError("futures_intraday_session_invalid")
        kind = batch[0].kind
        days.append(day)
    if (
        not days
        or (days[0], days[-1]) != (item.start_date, item.end_date)
        or item.expected_sessions != len(expected)
        or item.missing_sessions != len(expected) - len(days)
        or item.ready
        or item.issues != ("sample_completeness_unverified",)
        or item.coverage_pct != Decimal(len(days)) / Decimal(len(expected))
    ):
        raise ValueError("futures_intraday_coverage_invalid")

