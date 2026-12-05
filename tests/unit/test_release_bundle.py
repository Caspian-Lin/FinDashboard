"""冻结发布包的可复核文件契约。"""

from __future__ import annotations

import json
import zipfile
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from scripts.build_research_starter import build

from finboard_data.release_bundle import (
    BUNDLE_INDEX,
    BundleCalendarDay,
    ReleaseBundleError,
    export_release_bundle,
    inspect_release_bundle,
    unpack_release_bundle,
    verify_release_bundle,
)
from finboard_data.releases import (
    CORPORATE_ACTION_FIELDS,
    EQUITY_EXECUTION_DAILY_FIELDS,
    ReleaseDatasetKind,
    _release_checksum,
    _sha256_file,
    _write_manifest,
)

if TYPE_CHECKING:
    from pathlib import Path

    from finboard_data.releases import ResearchDatasetRelease


async def _fixture(root: Path) -> tuple[Path, ResearchDatasetRelease, tuple[BundleCalendarDay, ...]]:
    starter = root / "starter.zip"
    await build(starter)
    source = root / "source"
    source.mkdir()
    bundle = unpack_release_bundle(starter, source)
    release, = bundle.releases
    days = {item.cal_date for item in bundle.calendar}
    calendar = tuple(BundleCalendarDay("SSE", day, True, "fixture") for day in sorted(days))
    return source, release, calendar


async def _group_fixture(
    tmp_path: Path,
) -> tuple[Path, ResearchDatasetRelease, ResearchDatasetRelease, tuple[BundleCalendarDay, ...]]:
    source, bars, calendar = await _fixture(tmp_path)
    first = bars.instruments[0]
    artifact = source / bars.release_id / first.artifact_path
    existing = pq.read_table(artifact)
    pq.write_table(pa.concat_tables([existing.slice(0, 1), existing.slice(2)]), artifact)
    item = replace(
        first, row_count=first.row_count - 1, suspended_sessions=first.suspended_sessions + 1,
        artifact_checksum=_sha256_file(artifact),
    )
    bars = replace(bars, instruments=(item, *bars.instruments[1:]))
    bars = replace(bars, release_checksum=_release_checksum(bars))
    _write_manifest(source / bars.release_id, bars)
    metrics_root = source / "test-daily-metrics"
    metrics_root.mkdir()
    date = calendar[0].cal_date
    observed = datetime.combine(date, datetime.min.time(), tzinfo=UTC)
    pq.write_table(
        pa.table({
            "trade_date": [date], "available_at": [observed],
            "observed_at": [observed], "source": ["fixture"], "pb": [1.25],
        }),
        metrics_root / "metric.parquet",
    )
    metric_item = replace(
        item, artifact_path="metric.parquet", row_count=1,
        artifact_checksum=_sha256_file(metrics_root / "metric.parquet"),
    )
    metrics = replace(
        bars, release_id=metrics_root.name, storage_uri=metrics_root.name,
        dataset_name="daily_metrics", dataset_kind=ReleaseDatasetKind.DAILY_METRICS,
        fields=("trade_date", "pb"), instruments=(metric_item,),
    )
    metrics = replace(metrics, release_checksum=_release_checksum(metrics))
    _write_manifest(metrics_root, metrics)
    return source, bars, metrics, calendar


@pytest.mark.asyncio
async def test_group_roundtrip_keeps_release_checksums_and_known_bar_gaps(tmp_path: Path) -> None:
    source, bars, metrics, calendar = await _group_fixture(tmp_path)
    archive = tmp_path / "portable.zip"
    preview = export_release_bundle(archive, source, [bars, metrics], calendar)
    assert inspect_release_bundle(archive).summary() == preview.summary()
    target = tmp_path / "target"
    target.mkdir()
    result = unpack_release_bundle(archive, target)
    assert [r.release_checksum for r in result.releases] == [bars.release_checksum, metrics.release_checksum]
    assert result.calendar == calendar
    assert result.releases[0].instruments[0].suspended_sessions > 0
    for release in result.releases:
        manifest = f"{release.release_id}/manifest.json"
        assert (target / manifest).read_bytes() == (source / manifest).read_bytes()
    # Reimport skips materialising the already installed release but still stages new releases.
    mixed = tmp_path / "mixed"
    mixed.mkdir()
    (target / metrics.release_id).rename(tmp_path / "original-metrics")
    assert unpack_release_bundle(archive, mixed, reuse_root=target) == result
    assert not (mixed / bars.release_id).exists()
    assert (mixed / metrics.release_id / "manifest.json").read_bytes() == (
        tmp_path / "original-metrics" / "manifest.json"
    ).read_bytes()


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "field"), [
    (ReleaseDatasetKind.INCOME_STATEMENTS, "revenue"),
    (ReleaseDatasetKind.BALANCE_SHEETS, "total_assets"),
    (ReleaseDatasetKind.CASHFLOW_STATEMENTS, "n_cashflow_act"),
])
async def test_statement_bundle_keeps_pit_dates_and_validates_identity(tmp_path: Path, kind, field) -> None:
    source, bars, calendar = await _fixture(tmp_path)
    directory = source / kind.value
    directory.mkdir()
    artifact = directory / "statement.parquet"
    announcement = calendar[1].cal_date
    available = datetime.combine(announcement, datetime.min.time(), tzinfo=UTC) + timedelta(days=1)
    columns = {
        "announcement_date": [announcement], "report_period": [calendar[0].cal_date],
        "available_at": [available], "observed_at": [available], "source": ["fixture"], field: [1.25],
    }
    statement = replace(
        bars, release_id=kind.value, dataset_name=kind.value, storage_uri=kind.value,
        dataset_kind=kind, fields=("report_period", "announcement_date", field), adjustment="none",
    )

    def write_bundle(name: str, table: pa.Table) -> Path:
        pq.write_table(table, artifact)
        item = replace(
            bars.instruments[0], artifact_path=artifact.name, artifact_checksum=_sha256_file(artifact),
            artifact_size=artifact.stat().st_size, row_count=1,
        )
        release = replace(statement, instruments=(item,), release_checksum="")
        release = replace(release, release_checksum=_release_checksum(release))
        _write_manifest(directory, release)
        archive = tmp_path / name
        export_release_bundle(archive, source, [release], [])
        return archive

    data = pa.table(columns)
    archive = write_bundle("financial-statement.zip", data)
    target = tmp_path / "statement-roundtrip"
    target.mkdir()
    bundle = unpack_release_bundle(archive, target)
    assert bundle.releases == verify_release_bundle(archive).releases
    assert pq.read_table(target / kind.value / artifact.name).equals(data)

    corrupted = write_bundle("missing-available-at.zip", data.drop(["available_at"]))
    invalid = tmp_path / "invalid-statement"
    invalid.mkdir()
    with pytest.raises(ReleaseBundleError, match="bundle_dataset_contract_mismatch"):
        unpack_release_bundle(corrupted, invalid)


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "fields"), [
    (ReleaseDatasetKind.EQUITY_EXECUTION_DAILY, EQUITY_EXECUTION_DAILY_FIELDS),
    (ReleaseDatasetKind.CORPORATE_ACTIONS, CORPORATE_ACTION_FIELDS),
])
async def test_execution_sidecar_roundtrip_requires_raw_identity(tmp_path: Path, kind, fields) -> None:
    source, bars, calendar = await _fixture(tmp_path)
    directory = source / kind.value
    directory.mkdir()
    artifact = directory / "event.parquet"
    original = bars.instruments[0]
    metadata = {
        "symbol": [original.code], "source": ["fixture"],
        "available_at": [bars.published_at],
    }
    pq.write_table(pa.table({**dict.fromkeys(fields, (None,)), **metadata}), artifact)
    instrument = replace(
        original, artifact_path=artifact.name, artifact_checksum=_sha256_file(artifact),
        artifact_size=artifact.stat().st_size, row_count=1,
    )
    addon = replace(
        bars, release_id=kind.value, dataset_name=kind.value, storage_uri=kind.value,
        dataset_kind=kind, fields=fields, instruments=(instrument,), adjustment="none",
    )
    addon = replace(addon, release_checksum=_release_checksum(addon))
    _write_manifest(directory, addon)
    archive = tmp_path / "addon.zip"
    export_release_bundle(archive, source, [addon], calendar)
    target = tmp_path / "addon"
    target.mkdir()
    assert unpack_release_bundle(archive, target).releases[0].release_checksum == addon.release_checksum

    invalid = replace(addon, adjustment="qfq", release_checksum="")
    invalid = replace(invalid, release_checksum=_release_checksum(invalid))
    _write_manifest(directory, invalid)
    with pytest.raises(ReleaseBundleError, match="bundle_execution_input_contract_mismatch"):
        export_release_bundle(tmp_path / "invalid.zip", source, [invalid], calendar)


@pytest.mark.asyncio
async def test_bad_digest_extra_file_and_quota_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, release, calendar = await _fixture(tmp_path)
    clean = tmp_path / "portable.zip"
    export_release_bundle(clean, source, [release], calendar)
    with pytest.raises(ReleaseBundleError, match="bundle_quota_exceeded"):
        inspect_release_bundle(clean, limit=100)

    corrupted = tmp_path / "corrupted.zip"
    with zipfile.ZipFile(clean) as original, zipfile.ZipFile(corrupted, "w") as output:
        corrupted_member = f"{release.release_id}/{release.instruments[0].artifact_path}"
        for name in original.namelist():
            data = original.read(name)
            if name == corrupted_member:
                data = bytes([data[0] ^ 1]) + data[1:]
            output.writestr(name, data)
    target = tmp_path / "target"
    target.mkdir()
    with monkeypatch.context() as disk:
        disk.setattr("finboard_data.release_bundle.shutil.disk_usage", lambda _: SimpleNamespace(free=0))
        with pytest.raises(ReleaseBundleError, match="bundle_insufficient_disk"):
            unpack_release_bundle(clean, target)
    assert not list(target.iterdir())
    assert inspect_release_bundle(corrupted).releases[0].release_id == release.release_id
    with pytest.raises(ReleaseBundleError, match="bundle_file_checksum_mismatch"):
        verify_release_bundle(corrupted)
    with pytest.raises(ReleaseBundleError, match="bundle_file_checksum_mismatch"):
        unpack_release_bundle(corrupted, target)

    with zipfile.ZipFile(clean, "a") as output:
        output.writestr("unexpected.parquet", b"outside manifest")
    with pytest.raises(ReleaseBundleError, match="bundle_invalid_index"):
        inspect_release_bundle(clean)


@pytest.mark.asyncio
async def test_export_rejects_conflict_without_replacing_existing_file(tmp_path: Path) -> None:
    source, release, calendar = await _fixture(tmp_path)
    archive = tmp_path / "portable.zip"
    export_release_bundle(archive, source, [release], calendar)
    assert verify_release_bundle(archive).releases[0].release_checksum == release.release_checksum
    with pytest.raises(FileExistsError):
        export_release_bundle(archive, source, [release], calendar)
    with zipfile.ZipFile(archive) as bundle:
        assert json.loads(bundle.read(BUNDLE_INDEX))["releases"][0]["release_id"] == release.release_id


@pytest.mark.asyncio
async def test_calendar_rejects_unrelated_exchange_or_date(tmp_path: Path) -> None:
    source, release, days = await _fixture(tmp_path)
    archive = tmp_path / "foreign-calendar.zip"
    for foreign in (
        replace(days[0], exchange="UNKNOWN"),
        replace(days[-1], cal_date=release.end_date + timedelta(days=1)),
    ):
        with pytest.raises(ReleaseBundleError, match="bundle_calendar_outside_release_scope"):
            export_release_bundle(archive, source, [release], [*days, foreign])
        assert not archive.exists()
