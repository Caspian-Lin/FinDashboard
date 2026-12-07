"""Frozen raw execution data preserves session, valuation and order rules."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event, current_thread
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from finboard_backtest.research_run.contracts import JsonValue
from finboard_backtest.research_run.raw_execution import (
    RAW_EXECUTION_KINDS,
    RAW_OPEN_POLICY_VERSION,
    VerifiedExecutionMarket,
    _bar_day_numbers,
)
from finboard_data.releases import FrozenReleaseProvider
from finboard_shared.types import BarPeriod, InstrumentType

SYMBOL = "600001.SH"
DAYS = tuple(date(2025, 1, day) for day in (2, 3, 6, 7, 8, 9))


def _market(tmp_path: Path, daily: pa.Table) -> VerifiedExecutionMarket:
    paths = {
        role: tmp_path / f"{role}.parquet"
        for role in ("raw_bars", "daily_constraints")
    }
    traded_days = (DAYS[0], *DAYS[2:])
    pq.write_table(pa.table({
        "timestamp": [datetime.combine(day, datetime.min.time(), UTC) for day in traded_days],
        "open": [8.0, 8.0, 9.0, 9.0, 10.0],
        "close": [8.55, 8.55, 9.5, 9.53, 10.0],
        "volume": [100, 0, 100, 100, 100],
    }), paths["raw_bars"])
    pq.write_table(daily, paths["daily_constraints"])
    providers: dict[str, FrozenReleaseProvider] = {}
    for role, kind in RAW_EXECUTION_KINDS.items():
        path = paths.get(role)
        instruments = (SimpleNamespace(code=SYMBOL, instrument_type=InstrumentType.STOCK),) if path else ()
        providers[role] = cast(FrozenReleaseProvider, SimpleNamespace(
            verify_files=True,
            release=SimpleNamespace(
                release_checksum="a" * 64,
                dataset_kind=kind,
                adjustment="none",
                period=BarPeriod.D1,
                instruments=instruments,
            ),
            verified_artifact_path=Mock(return_value=path),
        ))
    parameters: dict[str, JsonValue] = {
        "execution_price_mode": "verified_raw",
        "raw_open_policy": {"version": RAW_OPEN_POLICY_VERSION},
        "raw_execution_inputs": {
            role: {"release_id": role, "checksum": "a" * 64} for role in providers
        },
    }
    return VerifiedExecutionMarket(providers.__getitem__, parameters, list(DAYS))


def test_raw_mark_reuses_verified_halt_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    market = _market(tmp_path, pa.table({
        "trade_date": DAYS,
        "suspension_events": [[], ["S:"], [], ["S:09:30"], ["S:", "R:10:00"], ["S:"]],
    }))

    def verify_marks() -> None:
        assert market.mark(SYMBOL, DAYS[0]) == Decimal("8.55")
        assert market.mark(SYMBOL, DAYS[1]) == Decimal("8.55")
        with pytest.raises(ValueError, match="unverified_raw_mark"):
            market.mark(SYMBOL, DAYS[2])
        assert market.mark(SYMBOL, DAYS[3]) == Decimal("9.5")
        assert market.mark(SYMBOL, DAYS[4]) == Decimal("9.53")
        with pytest.raises(ValueError, match="raw_execution_halt_bar_conflict"):
            market.mark(SYMBOL, DAYS[5])

    verify_marks()
    records = market.full_session_halts()
    assert records == [
        (DAYS[1], SYMBOL, datetime(2025, 1, 3, 1, 30, tzinfo=UTC)),
        (DAYS[5], SYMBOL, datetime(2025, 1, 9, 1, 30, tzinfo=UTC)),
    ]
    assert market.suspended(SYMBOL, DAYS[3])
    assert market.suspended(SYMBOL, DAYS[4])
    monkeypatch.setattr(market, "constraints", Mock(side_effect=AssertionError("decoded constraints")))
    verify_marks()


def test_raw_halt_index_does_not_mask_duplicate_constraint_days(tmp_path: Path) -> None:
    market = _market(tmp_path, pa.table({
        "trade_date": [DAYS[0], DAYS[0]],
        "suspension_events": [[], []],
    }))
    assert market.full_session_halts() == []
    with pytest.raises(ValueError, match=f"duplicate_raw_constraint_day: {SYMBOL}"):
        market.mark(SYMBOL, DAYS[0])


def test_parallel_halt_scan_reports_release_order_and_keeps_prior_index_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    market = _market(tmp_path, pa.table({"trade_date": [DAYS[1]], "suspension_events": [["S:"]]}))
    symbols = [f"{600001 + index}.SH" for index in range(17)]
    instrument = market._instruments["daily_constraints"][SYMBOL]
    market._instruments["daily_constraints"] = dict.fromkeys(symbols, instrument)
    records = market.full_session_halts()
    assert [symbol for _, symbol, _ in records] == symbols
    prior_index = market._full_session_halt_days
    assert all(prior_index[symbol] == {DAYS[1]} for symbol in symbols)

    later_failed = Event()

    def project(symbol: str) -> tuple[list[date], bool]:
        if symbol == symbols[0]:
            assert later_failed.wait(timeout=3)
            raise OSError("first artifact failure")
        if symbol == symbols[1]:
            later_failed.set()
            raise OSError("second artifact failure")
        return [], True

    monkeypatch.setattr(market, "_halt_projection", project)
    with pytest.raises(OSError, match="first artifact failure"):
        market.full_session_halts()
    assert market._full_session_halt_days is prior_index


def test_raw_constraints_read_only_the_requested_session_values(tmp_path: Path) -> None:
    market = _market(tmp_path, pa.table({
        "trade_date": DAYS[:4],
        "limit_status": pa.array(
            ["reported", "verified_no_limit", "unverified", "verified_no_limit"], pa.large_string(),
        ),
        "up_limit": [11.3, None, None, None],
        "down_limit": [8.7, None, None, None],
        "adj_factor": [1.125, None, -2.0, 1.0],
        "suspension_events": pa.array(
            [[], ["S:", "R:10:00"], [], None], pa.large_list(pa.large_string()),
        ),
    }))
    assert str(market.factor(SYMBOL, DAYS[0])) == "1.125"
    assert market.reject_reason(SYMBOL, DAYS[0], Decimal("10"), buy=True) is None
    assert "execution_price_limit" in (market.reject_reason(SYMBOL, DAYS[0], Decimal("11.3"), buy=True) or "")
    assert "execution_suspended" in (market.reject_reason(SYMBOL, DAYS[1], Decimal("10"), buy=True) or "")
    assert "execution_limit_unverified" in (market.reject_reason(SYMBOL, DAYS[2], Decimal("10"), buy=True) or "")
    with pytest.raises(ValueError, match=r"invalid_execution_numeric_value: -2\.0"):
        market.factor(SYMBOL, DAYS[2])
    assert market.reject_reason(SYMBOL, DAYS[3], Decimal("10"), buy=True) is None
    assert market.factor(SYMBOL, DAYS[4]) == 0


def test_raw_constraints_keep_legacy_date_keys(tmp_path: Path) -> None:
    market = _market(tmp_path, pa.table({
        "trade_date": ["2025-01-06", "20250102"],
        "adj_factor": [7.5, 3.5],
    }))
    assert market.factor(SYMBOL, DAYS[0]) == Decimal("3.5")
    assert market.factor(SYMBOL, DAYS[2]) == Decimal("7.5")


@pytest.mark.parametrize(
    ("dates", "error", "message"),
    [
        ([DAYS[0], None], TypeError, "fromisoformat"),
        ([DAYS[0], DAYS[2], DAYS[2]], ValueError, f"duplicate_raw_constraint_day: {SYMBOL}"),
    ],
)
def test_raw_constraints_reject_later_malformed_day_on_first_access(
    tmp_path: Path,
    dates: list[date | None],
    error: type[Exception],
    message: str,
) -> None:
    market = _market(tmp_path, pa.table({"trade_date": dates, "adj_factor": [1.0] * len(dates)}))
    with pytest.raises(error, match=message):
        market.factor(SYMBOL, DAYS[0])
    assert market.constraints.cache_info().currsize == 0


def test_raw_constraints_reject_out_of_range_date32(tmp_path: Path) -> None:
    first_number = (DAYS[0] - date(1970, 1, 1)).days
    dates = pa.array([first_number, 4_000_000], pa.int32()).view(pa.date32())
    market = _market(tmp_path, pa.table({"trade_date": dates, "adj_factor": [1.0, 1.0]}))
    with pytest.raises(OverflowError):
        market.factor(SYMBOL, DAYS[0])


def test_raw_constraints_reject_undecodable_column_on_first_access(tmp_path: Path) -> None:
    status = pa.array([b"reported", b"\xff"]).view(pa.string())
    market = _market(tmp_path, pa.table({
        "trade_date": DAYS[:2],
        "adj_factor": [1.0, 1.0],
        "limit_status": status,
    }))
    with pytest.raises(UnicodeDecodeError):
        market.factor(SYMBOL, DAYS[0])


def test_raw_bar_days_keep_non_utc_calendar_conversion() -> None:
    timestamps = pa.chunked_array([[-3_600_000_000, 0]], pa.timestamp("us", tz="Asia/Shanghai"))
    assert _bar_day_numbers(timestamps, SYMBOL).tolist() == [0, 0]


def test_raw_bar_days_keep_null_check() -> None:
    timestamps = pa.chunked_array([[0, None]], pa.timestamp("us", tz="UTC"))
    with pytest.raises(ValueError, match=f"invalid_raw_execution_day: {SYMBOL}"):
        _bar_day_numbers(timestamps, SYMBOL)


def test_raw_bars_use_utc_day_numbers_for_unsorted_subday_timestamps(tmp_path: Path) -> None:
    market = _market(tmp_path, pa.table({"trade_date": [], "suspension_events": []}))
    path = tmp_path / "raw_bars.parquet"
    timestamp_type = pa.timestamp("us", tz="UTC")
    bars = pa.table({
        "timestamp": pa.array([1, -1, -86_400_000_001, 86_400_000_001], timestamp_type),
        "open": [9.0, 10.0, 11.0, 12.0],
        "close": [9.5, 10.5, 11.5, 12.5],
        "volume": [10, 0, 20, 30],
    })
    pq.write_table(bars, path)
    assert market.bar_price(SYMBOL, date(1969, 12, 30), "open") == Decimal("11")
    assert market.bar_price(SYMBOL, date(1969, 12, 31), "open") is None
    assert market.bar_price(SYMBOL, date(1970, 1, 1), "open") == Decimal("9")
    assert market.prior_close(SYMBOL, date(1970, 1, 1)) == Decimal("11.5")
    assert market.prior_volume(SYMBOL, date(1970, 1, 2)) == 15

    duplicate = pa.array([1, -1, -2, 86_400_000_001], timestamp_type)
    pq.write_table(bars.set_column(0, "timestamp", duplicate), path)
    market._bars.cache_clear()
    with pytest.raises(ValueError, match=f"duplicate_raw_execution_day: {SYMBOL}"):
        market.bar_price(SYMBOL, date(1970, 1, 1), "open")


@pytest.mark.parametrize(
    ("day", "error", "message"),
    [
        (DAYS[2], ValueError, "unverified_raw_mark"),
        (DAYS[0], OSError, "later bar read failed"),
    ],
)
def test_prefetched_bars_keep_decision_failure_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    day: date,
    error: type[Exception],
    message: str,
) -> None:
    market = _market(tmp_path, pa.table({"trade_date": DAYS, "suspension_events": [[] for _ in DAYS]}))
    symbols = [f"{600001 + index}.SH" for index in range(12)]
    later_failed = Event()
    original_read = market._bars
    worker_threads = []

    def read(symbol: str) -> object:
        worker_threads.append(current_thread())
        if symbol == symbols[1]:
            later_failed.set()
            raise OSError("later bar read failed")
        if symbol == SYMBOL:
            assert later_failed.wait(timeout=3)
        return original_read(symbol)

    monkeypatch.setattr(market, "_bars", read)

    def mark_all() -> None:
        with market.prefetch_bars(symbols) as ordered:
            for symbol in ordered:
                market.mark(symbol, day)

    with pytest.raises(error, match=message):
        mark_all()
    assert later_failed.is_set()
    assert all(not thread.is_alive() for thread in worker_threads if thread is not current_thread())


def test_prior_volume_reads_exactly_twenty_traded_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    market = VerifiedExecutionMarket.__new__(VerifiedExecutionMarket)
    values = [-1, *range(1, 21), 0, None, 10_000]
    first_day = DAYS[0]
    first_number = (first_day - date(1970, 1, 1)).days
    dates = np.arange(first_number, first_number + len(values), dtype=np.int32)
    monkeypatch.setattr(
        market, "_bars", lambda _symbol: (dates, pa.table({"volume": values})), raising=False,
    )
    assert market.prior_volume(SYMBOL, first_day + timedelta(days=len(values) - 1)) == 10
    with pytest.raises(ValueError, match="invalid_execution_numeric_value: -1"):
        market.prior_volume(SYMBOL, first_day + timedelta(days=20))
