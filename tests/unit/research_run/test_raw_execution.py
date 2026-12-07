"""Verified raw valuation reuses the suspension scan without changing its rules."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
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
