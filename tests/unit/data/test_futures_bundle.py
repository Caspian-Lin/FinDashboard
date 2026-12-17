"""受控期货构包、覆盖校验及读取测试。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

import pyarrow.parquet as pq
import pytest
from tests.futures_bundle_fixtures import (
    DAILY_SOURCE,
    END,
    INTRADAY_SOURCE,
    SAMPLE_DAY,
    START,
    read_jsonl,
    write_futures_fixture,
    write_jsonl,
)
from typer.testing import CliRunner

from finboard_app.release_bundle_cli import bundle_cli
from finboard_data.futures_bundle import build_futures_bundle
from finboard_data.futures_inputs import (
    FuturesEventKind,
    FuturesTradingStatus,
    normalize_futures_symbol,
)
from finboard_data.release_bundle import (
    ReleaseBundleError,
    export_release_bundle,
    unpack_release_bundle,
)
from finboard_data.releases import (
    FrozenReleaseProvider,
    ReleaseCapabilityError,
    ReleaseDatasetKind,
    ReleaseIntegrityError,
    _release_checksum,
    _sha256_file,
    _write_manifest,
)
from finboard_shared.models import Symbol
from finboard_shared.types import BarPeriod, Market

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("symbol", "month", "expected"),
    [
        ("if2506.cfx", None, "IF2506.CFFEX"),
        ("CFFEX.if2506", None, "IF2506.CFFEX"),
        ("au2508.shf", None, "AU2508.SHFE"),
        ("sc2512.ine", None, "SC2512.INE"),
        ("m2509.dce", None, "M2509.DCE"),
        ("sr509.zce", date(2025, 9, 1), "SR2509.CZCE"),
        ("lc2512.gfe", None, "LC2512.GFEX"),
    ],
)
def test_futures_monthly_contract_symbols(symbol: str, month: date | None, expected: str) -> None:
    assert normalize_futures_symbol(symbol, delivery_month=month) == expected


@pytest.mark.parametrize("symbol", ["IF.CFX", "AU8888.SHFE", "SR509.CZC", "CU2513.SHF", "AU2508.SZ"])
def test_ambiguous_or_non_monthly_symbol_is_rejected(symbol: str) -> None:
    with pytest.raises(ValueError, match="futures_"):
        normalize_futures_symbol(symbol)


@pytest.mark.asyncio
async def test_futures_bundle_reads_actual_availability_and_preserves_rules(tmp_path: Path) -> None:
    contracts, daily, calendar, intraday = write_futures_fixture(tmp_path)
    destination = tmp_path / "futures.zip"
    result = CliRunner().invoke(bundle_cli, [
        "build-futures", str(destination),
        "--contracts", str(contracts), "--daily", str(daily), "--calendar", str(calendar),
        "--source", DAILY_SOURCE, "--release-prefix", "fixture",
        "--start", str(START), "--end", str(END),
        "--intraday", str(intraday), "--intraday-source", INTRADAY_SOURCE,
    ])
    assert result.exit_code == 0, (result.output, result.exception)
    staging = tmp_path / "staging"
    staging.mkdir()
    index = unpack_release_bundle(destination, staging)
    assert {day.exchange for day in index.calendar} == {"SHFE", "CFFEX"}
    assert {day.is_open for day in index.calendar} == {True, False}

    released = {release.dataset_kind: release for release in index.releases}
    execution = released[ReleaseDatasetKind.FUTURES_EXECUTION_DAILY]
    assert execution.symbol_count == 4
    assert execution.instrument("AU2506.SHFE").delist_date == date(2025, 6, 18)
    assert execution.instrument("AU2506.SHFE").coverage_pct == Decimal(1)
    provider = FrozenReleaseProvider(
        release_root=staging, release_id=execution.release_id, expected_checksum=execution.release_checksum,
    )
    before_arrival = datetime(2025, 6, 16, 7, 49, tzinfo=UTC)
    assert await provider.fetch_futures_execution_daily(
        "AU2506.SHFE", SAMPLE_DAY, SAMPLE_DAY, decision_at=before_arrival,
    ) == []
    rows = await provider.fetch_futures_execution_daily(
        "AU2506.SHF", START, SAMPLE_DAY, decision_at=before_arrival.replace(minute=50),
    )
    assert [row.margin_rate for row in rows] == [Decimal("0.12")] * 3 + [Decimal("0.15")]
    assert rows[-2].trading_status is FuturesTradingStatus.NO_TRADE
    assert rows[-2].close is None
    assert rows[-1].session_open_at == datetime(2025, 6, 13, 13, tzinfo=UTC)
    assert rows[-1].rules_source == "fixture_rules"
    assert rows[-1].settlement_price != rows[-1].close
    assert rows[-1].amount == rows[-1].volume * rows[-1].multiplier * rows[-1].settlement_price
    assert rows[-1].previous_settlement_price == rows[-2].settlement_price
    assert rows[-1].delivery_start_date == SAMPLE_DAY

    bars = released[ReleaseDatasetKind.BARS]
    bar_provider = FrozenReleaseProvider(release_root=staging, release_id=bars.release_id)
    quotes = await bar_provider.fetch_bars(
        Symbol("AU2506.SHFE", Market.FUTURE), BarPeriod.D1, START, SAMPLE_DAY, adjust="none",
    )
    assert len(quotes) == 3
    assert quotes[-1].close == rows[-1].close
    with pytest.raises(ReleaseCapabilityError, match="futures_execution_daily"):
        await bar_provider.fetch_futures_execution_daily("AU2506.SHFE", START, END)

    sample = released[ReleaseDatasetKind.FUTURES_INTRADAY]
    assert sample.source == INTRADAY_SOURCE
    assert not sample.instrument("IF2507.CFFEX", require_ready=False).ready
    assert sample.instrument("IF2507.CFFEX", require_ready=False).missing_sessions == 9
    market_provider = FrozenReleaseProvider(release_root=staging, release_id=sample.release_id)
    with pytest.raises(ReleaseCapabilityError, match="sample_completeness_unverified"):
        await market_provider.fetch_futures_intraday("IF2507.CFFEX", SAMPLE_DAY, SAMPLE_DAY)
    book = await market_provider.fetch_futures_intraday(
        "IF2507.CFFEX", SAMPLE_DAY, SAMPLE_DAY, allow_unverified_samples=True,
    )
    assert [row.sequence for row in book] == [35, 36]
    assert all(row.kind is FuturesEventKind.L1_SNAPSHOT and row.volume is None for row in book)
    assert await market_provider.fetch_futures_intraday(
        "IF2507.CFFEX", SAMPLE_DAY, SAMPLE_DAY, decision_at=book[0].available_at, allow_unverified_samples=True,
    ) == book[:1]
    minutes = await market_provider.fetch_futures_intraday(
        "AU2508.SHFE", SAMPLE_DAY, SAMPLE_DAY, allow_unverified_samples=True,
    )
    assert minutes[0].event_at == datetime(2025, 6, 13, 13, 1, tzinfo=UTC)
    assert minutes[0].volume == 1
    assert minutes[0].cumulative_volume is None

    corrupted = staging / execution.release_id / execution.instrument("IF2507.CFFEX").artifact_path
    with corrupted.open("ab") as stream:
        stream.write(b"invalid")
    with pytest.raises(ReleaseIntegrityError, match=r"IF2507\.CFFEX"):
        await provider.fetch_futures_execution_daily("IF2507.CFFEX", SAMPLE_DAY, END)


@pytest.mark.parametrize(
    ("target", "reason"),
    [
        ("calendar", "futures_calendar_incomplete"),
        ("daily", "futures_daily_coverage_invalid"),
        ("intraday", "futures_intraday_sequence_invalid"),
        ("night", "futures_night_session_date_invalid"),
        ("rules", "futures_daily_time_order"),
        ("settlement", "futures_previous_settlement_mismatch"),
        ("limits", "futures_daily_price_outside_limits"),
        ("precision", "futures_timestamp_precision_unsupported"),
    ],
)
def test_futures_bundle_rejects_incomplete_or_inconsistent_input(tmp_path: Path, target: str, reason: str) -> None:
    contracts, daily, calendar, intraday = write_futures_fixture(tmp_path)
    if target in {"calendar", "daily"}:
        path = calendar if target == "calendar" else daily
        write_jsonl(path, read_jsonl(path)[1:])
    elif target in {"intraday", "precision"}:
        rows = read_jsonl(intraday)
        if target == "intraday":
            rows[2]["sequence"] = rows[1]["sequence"]
        else:
            rows[1]["event_at"] = "2025-06-16T09:31:05.100000123+08:00"
        write_jsonl(intraday, rows)
    else:
        rows = read_jsonl(daily)
        if target == "night":
            marker = next(row for row in rows if row["symbol"] == "au2506.shf" and row["trade_date"] == str(SAMPLE_DAY))
            marker.update(session_open_at="2025-06-14T21:00:00+08:00")
        elif target == "rules":
            rows[0]["rules_available_at"] = "2025-06-11T10:00:00+08:00"
        elif target == "settlement":
            rows[1]["previous_settlement_price"] = "3801"
        else:
            rows[0]["upper_limit"] = "3804"
        write_jsonl(daily, rows)
    output = tmp_path / "bundle.zip"
    with pytest.raises(ValueError, match=reason):
        build_futures_bundle(
            output, contracts_file=contracts, daily_file=daily, calendar_file=calendar,
            intraday_file=intraday, intraday_source=INTRADAY_SOURCE, release_prefix="fixture",
            source=DAILY_SOURCE, start=START, end=END,
        )
    assert not output.exists()


def test_bundle_import_rechecks_futures_payload_with_valid_archive_hashes(tmp_path: Path) -> None:
    contracts, daily, calendar, _intraday = write_futures_fixture(tmp_path)
    archive = tmp_path / "builder.zip"
    build_futures_bundle(
        archive, contracts_file=contracts, daily_file=daily, calendar_file=calendar,
        release_prefix="fixture", source=DAILY_SOURCE, start=START, end=END,
    )
    staging = tmp_path / "source"
    staging.mkdir()
    bundle = unpack_release_bundle(archive, staging)
    execution = next(row for row in bundle.releases if row.dataset_kind is ReleaseDatasetKind.FUTURES_EXECUTION_DAILY)
    item, *others = execution.instruments
    artifact = staging / execution.release_id / item.artifact_path
    table = pq.read_table(artifact)
    column = table.column_names.index("rules_available_at")
    pq.write_table(table.set_column(column, "rules_available_at", table["session_close_at"]), artifact)
    updated = replace(item, artifact_checksum=_sha256_file(artifact), artifact_size=artifact.stat().st_size)
    modified = replace(execution, instruments=(updated, *others))
    modified = replace(modified, release_checksum=_release_checksum(modified))
    _write_manifest(staging / modified.release_id, modified)
    invalid = tmp_path / "malformed.zip"
    export_release_bundle(invalid, staging, [modified], bundle.calendar)
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    with pytest.raises(ReleaseBundleError, match=r"bundle_futures_records_invalid:.*futures_daily_time_order"):
        unpack_release_bundle(invalid, incoming)
