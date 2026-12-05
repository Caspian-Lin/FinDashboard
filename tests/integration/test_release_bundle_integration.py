"""独立 PostgreSQL 上的冻结发布包导入和幂等回归。"""

from __future__ import annotations

import asyncio
import os
import shutil
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event
from time import time
from typing import TYPE_CHECKING, Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from scripts.build_research_starter import build
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from finboard_api.deps import get_db_session
from finboard_api.routes import jobs as job_routes
from finboard_api.routes.data_bundles import router
from finboard_app import release_bundle as bundle_service
from finboard_app import release_bundle_jobs as bundle_jobs
from finboard_app.release_bundle import import_registered_bundle, preview_registered_bundle
from finboard_app.release_bundle_jobs import BUNDLE_JOB_KIND, ReleaseBundleExecutor
from finboard_backtest.background_jobs.contracts import JobRecord
from finboard_backtest.background_jobs.registry import JobExecutorRegistry
from finboard_backtest.background_jobs.worker import BackgroundWorker, WorkerConfig
from finboard_data.release_bundle import (
    BundleCalendarDay,
    ReleaseBundleError,
    export_release_bundle,
    unpack_release_bundle,
)
from finboard_data.releases import _release_checksum, _write_manifest
from finboard_persistence import (
    BackgroundJobRepository,
    ResearchDatasetReleaseRepository,
    session_factory,
)
from finboard_persistence.models import (
    InstrumentModel,
    ResearchDatasetReleaseInstrumentModel,
    TradeCalModel,
)
from finboard_persistence.research_audit_repo import ResearchAuditRepository

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from httpx import Response
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

    from finboard_data.release_bundle import ReleaseBundle


@pytest.mark.asyncio
async def test_bundle_import_registers_all_indexes_and_keeps_existing_metadata(
    _engine: AsyncEngine,  # noqa: PT019
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    starter_zip = tmp_path / "starter.zip"
    await build(starter_zip)
    source = tmp_path / "source"
    source.mkdir()
    generated = unpack_release_bundle(starter_zip, source)
    release, = generated.releases
    dates = {item.cal_date for item in generated.calendar}
    first = release.instruments[0]
    days = tuple(BundleCalendarDay("SSE", day, True, "bundle-fixture") for day in sorted(dates))
    archive = tmp_path / "release.zip"
    export_release_bundle(archive, source, [release], days)
    target = tmp_path / "receiver"
    await db_session.execute(insert(TradeCalModel).values(
        exchange=days[0].exchange, cal_date=days[0].cal_date, is_open=False, source="prior",
    ))
    await db_session.commit()

    sessions = session_factory(_engine)
    preview = await preview_registered_bundle(db_session, archive, root=target)
    assert preview["calendar_conflict"] is True
    with pytest.raises(ReleaseBundleError, match="bundle_calendar_conflict"):
        await import_registered_bundle(sessions, archive, root=target)
    assert await ResearchDatasetReleaseRepository(db_session).get(release.release_id) is None
    assert not (target / release.release_id).exists()
    row = await db_session.get(TradeCalModel, (days[0].exchange, days[0].cal_date))
    assert row is not None
    row.is_open = True
    await db_session.execute(insert(InstrumentModel).values(
        code=first.code, name="Receiver metadata", market=first.market.value,
        instrument_type=first.instrument_type.value,
    ))
    await db_session.commit()

    imports = await asyncio.gather(
        import_registered_bundle(sessions, archive, root=target),
        import_registered_bundle(sessions, archive, root=target),
    )
    assert all(item.releases[0].release_checksum == release.release_checksum for item in imports)
    registered = await ResearchDatasetReleaseRepository(db_session).get(release.release_id)
    assert registered is not None
    assert registered.release_checksum == release.release_checksum
    count = await db_session.scalar(
        select(func.count()).select_from(ResearchDatasetReleaseInstrumentModel).where(
            ResearchDatasetReleaseInstrumentModel.release_id == release.release_id,
        ),
    )
    assert count == len(release.instruments)
    fallback = await db_session.scalar(select(InstrumentModel).where(InstrumentModel.code == first.code))
    assert fallback is not None
    assert fallback.name == "Receiver metadata"
    assert (target / release.release_id / "manifest.json").read_bytes() == (
        source / release.release_id / "manifest.json"
    ).read_bytes()


@pytest.mark.asyncio
async def test_bundle_recovers_if_interrupted_after_file_activation(
    _engine: AsyncEngine,  # noqa: PT019
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    starter_zip = tmp_path / "starter.zip"
    await build(starter_zip)
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    generated = unpack_release_bundle(starter_zip, fixture)
    release, = generated.releases
    dates = {item.cal_date for item in generated.calendar}
    archive = tmp_path / "portable.zip"
    calendar = tuple(BundleCalendarDay("SSE", day, True, "fixture") for day in sorted(dates))
    export_release_bundle(archive, fixture, [release], calendar)
    target = tmp_path / "receiver"
    sessions = session_factory(_engine)
    activate = bundle_service._activate_files

    def interrupt_after_activation(*args: Any) -> None:
        activate(*args)
        raise OSError("simulated worker interruption")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(bundle_service, "_activate_files", interrupt_after_activation)
        with pytest.raises(OSError, match="simulated worker interruption"):
            await import_registered_bundle(sessions, archive, root=target)

    assert not (target / release.release_id).exists()
    assert await ResearchDatasetReleaseRepository(db_session).get(release.release_id) is None
    assert not list(target.glob(".bundle-import-*"))

    # 模拟进程死亡:直接保留移动记录及目标目录, 跳过进程内清理。
    root, staging = bundle_service._staging_directory(target)
    bundle = unpack_release_bundle(archive, staging)
    rename = type(staging).rename
    blocked = False

    class SharingViolationError(PermissionError):
        winerror = 32

    def rename_after_scan(source: Path, destination: Path) -> Path:
        nonlocal blocked
        if source == staging / release.release_id and not blocked:
            blocked = True
            raise SharingViolationError("simulated Windows file scan")
        return rename(source, destination)

    with monkeypatch.context() as scanning:
        scanning.setattr(type(staging), "rename", rename_after_scan)
        activate(root, staging, bundle)
    assert blocked
    assert (target / release.release_id / "manifest.json").is_file()
    await bundle_service.recover_private_bundle_imports(sessions, root=target)
    assert not (target / release.release_id).exists()
    assert not staging.exists()

    shutil.copytree(fixture / release.release_id, target / release.release_id)
    artifact = target / release.release_id / release.instruments[0].artifact_path
    expected = artifact.read_bytes()
    for damaged in (None, b"bad parquet"):
        artifact.unlink(missing_ok=True)
        if damaged is not None:
            artifact.write_bytes(damaged)
        preview = await preview_registered_bundle(db_session, archive, root=target)
        assert preview["release_conflicts"] == [release.release_id]
        with pytest.raises(ReleaseBundleError, match="bundle_release_conflict"):
            await import_registered_bundle(sessions, archive, root=target)
        assert await ResearchDatasetReleaseRepository(db_session).get(release.release_id) is None
    artifact.write_bytes(expected)

    result = await import_registered_bundle(sessions, archive, root=target)
    assert result.releases[0].release_checksum == release.release_checksum
    registered = await ResearchDatasetReleaseRepository(db_session).require_usable(release.release_id)
    assert registered.release_checksum == release.release_checksum


@pytest.mark.asyncio
async def test_cancel_bundle_import_cleans_partial_extraction(
    _engine: AsyncEngine,  # noqa: PT019
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "receiver"
    started = Event()
    stop = Event()

    def slow_unpack(
        _path: Path, staging: Path, *, checkpoint: Callable[[], None], reuse_root: Path,
    ) -> ReleaseBundle:
        assert reuse_root == target
        (staging / "partial.parquet").write_bytes(b"partial")
        started.set()
        while not stop.wait(0.01):
            checkpoint()
        raise AssertionError("unpack did not stop when cancelled")

    monkeypatch.setattr(bundle_service, "unpack_release_bundle", slow_unpack)
    sessions = session_factory(_engine)
    imports = asyncio.create_task(import_registered_bundle(sessions, tmp_path / "archive.zip", root=target))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        imports.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(imports, timeout=3)
    finally:
        stop.set()
    assert not list(target.iterdir())
    assert await db_session.scalar(select(func.count()).select_from(ResearchDatasetReleaseInstrumentModel)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("use_starter", [False, True], ids=["upload", "installed-starter"])
async def test_web_preview_then_explicit_import_runs_data_worker(
    _engine: AsyncEngine,  # noqa: PT019
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    use_starter: bool,
) -> None:
    archive = tmp_path / "transferred.zip"
    starter_zip = tmp_path / "starter.zip"
    await build(starter_zip)
    source = tmp_path / "source"
    source.mkdir()
    generated = unpack_release_bundle(starter_zip, source)
    release, = generated.releases
    dates = {item.cal_date for item in generated.calendar}
    export_release_bundle(
        archive, source, [release],
        [BundleCalendarDay("SSE", day, True, "fixture") for day in sorted(dates)],
    )
    target = tmp_path / "receiver-web"
    monkeypatch.setenv("FINBOARD_DATA_RELEASE_ROOT", str(target))
    monkeypatch.setenv("FINBOARD_DATA_BUNDLE_ROOT", str(tmp_path / "managed-archives"))
    api = FastAPI()
    api.state.session_maker = session_factory(_engine)
    api.include_router(router)

    async def database_session() -> AsyncSession:
        return db_session

    api.dependency_overrides[get_db_session] = database_session
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://localhost") as client:
        starter_url = "/api/data/bundles/starter"
        assert (await client.get(starter_url)).json() == {"available": False}
        missing = await client.post(f"{starter_url}/preview")
        assert missing.status_code == 404
        if use_starter:
            corrupt = tmp_path / "corrupt.zip"
            corrupt.write_bytes(b"not a ZIP")
            api.state.research_starter_bundle = corrupt
            invalid = await client.post(f"{starter_url}/preview")
            assert invalid.status_code == 422
            assert invalid.json()["detail"] == "bundle_unreadable_archive"
            api.state.research_starter_bundle = starter_zip
            assert (await client.get(starter_url)).json() == {"available": True}

        async def preview_bundle() -> Response:
            if use_starter:
                return await client.post(f"{starter_url}/preview")
            return await client.post(
                "/api/data/bundles/preview",
                content=archive.read_bytes(),
                headers={"Content-Type": "application/zip"},
            )

        pending_root = tmp_path / "managed-archives" / "pending"
        pending_root.mkdir(parents=True, exist_ok=True)
        expired = pending_root / ("RB-" + "1" * 32 + ".zip")
        expired.write_bytes(b"expired")
        past = time() - 48 * 60 * 60
        os.utime(expired, (past, past))
        with monkeypatch.context() as quota:
            quota.setattr(bundle_service, "_PREVIEW_BUDGET_BYTES", 4)
            over_budget = await preview_bundle()
        assert over_budget.status_code == 507
        assert over_budget.json()["detail"] == "bundle_preview_capacity"
        assert not list(pending_root.iterdir())
        response = await preview_bundle()
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["release_conflicts"] == []
        assert preview["releases"][0]["release_id"] == release.release_id
        assert preview["releases"][0]["release_checksum"] == release.release_checksum
        if use_starter:
            assert preview["calendar_days"] == 2 * len(dates)
        assert (pending_root / f"{preview['bundle_id']}.zip").is_file()
        assert await ResearchDatasetReleaseRepository(db_session).get(release.release_id) is None

        blocked = await client.post(
            "/api/data/bundles/imports",
            json={"bundle_id": preview["bundle_id"], "checksum": "0" * 64},
        )
        assert blocked.status_code == 422
        assert blocked.json()["detail"] == "bundle_preview_changed"
        assert (pending_root / f"{preview['bundle_id']}.zip").is_file()

        def unexpected_archive_scan(*_args: Any, **_kwargs: Any) -> str:
            raise AssertionError("import confirmation should use the preview checksum receipt")

        with monkeypatch.context() as confirmation:
            confirmation.setattr(bundle_jobs, "bundle_file_checksum", unexpected_archive_scan)
            response = await client.post(
                "/api/data/bundles/imports",
                json={"bundle_id": preview["bundle_id"], "checksum": preview["checksum"]},
            )
        assert response.status_code == 202, response.text
        body = response.json()
        assert body["kind"] == BUNDLE_JOB_KIND
        assert body["status"] == "queued"
        assert not list(pending_root.iterdir())

    reported = []

    async def progress(done: int, total: int | None, phase: str | None) -> None:
        reported.append((done, total, phase))

    sessions = session_factory(_engine)
    async with sessions.begin() as session:
        jobs = BackgroundJobRepository(session)
        [claimed] = await jobs.claim_next(
            worker_id="test559", lease_until=datetime.now(UTC) + timedelta(minutes=5),
            queues=[body["queue"]],
        )
        assert claimed.job_id == body["job_id"]
    # 一条路径覆盖当前事务收口。另一条模拟发布已提交但旧 worker 来不及收口。
    owner = "test559" if not use_starter else None
    result = await ReleaseBundleExecutor(sessions, worker_id="test559").execute(
        JobRecord(body["job_id"], body["kind"], body["queue"], body["payload"], 1, 3, "test559",
                  worker_id=owner),
        progress,
    )
    assert result.status == "succeeded"
    async with sessions.begin() as session:
        jobs = BackgroundJobRepository(session)
        job = await jobs.get(body["job_id"])
        assert job is not None
        if use_starter:
            assert reported[-1] == (4, 4, "bundle_complete")
            assert job.status == "running"
            [job] = await jobs.reclaim_stale(datetime.now(UTC), private_database_startup=True)
        else:
            assert reported[-1] == (3, 4, "bundle_register")
        assert job.status == "succeeded"
        assert job.result_ref == preview["bundle_id"]
    registered = await ResearchDatasetReleaseRepository(db_session).get(release.release_id)
    assert registered is not None
    assert registered.release_checksum == release.release_checksum
    if use_starter:
        calendar_row = await db_session.get(TradeCalModel, ("SZSE", min(dates)))
        assert calendar_row is not None
        assert calendar_row.source == release.source
        assert calendar_row.is_open
        async with AsyncClient(transport=ASGITransport(app=api), base_url="http://localhost") as client:
            retry = await client.post("/api/data/bundles/starter/preview")
            assert retry.status_code == 200
            assert retry.json()["release_conflicts"] == []
            assert retry.json()["releases"][0]["release_checksum"] == release.release_checksum
    recorded = await ResearchAuditRepository(db_session).list_events(entity_id=preview["bundle_id"])
    assert {(row.operation, row.outcome) for row in recorded} >= {
        ("bundle.preview", "succeeded"), ("bundle.import", "rejected"), ("bundle.import", "succeeded"),
    }


@pytest.mark.asyncio
async def test_batch_uses_independent_jobs_and_reopens_results(
    _engine: AsyncEngine,  # noqa: PT019
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    starter = tmp_path / "first.zip"
    await build(starter)
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    bundle = unpack_release_bundle(starter, fixture)
    first, = bundle.releases
    second_id = "synthetic-starter-second"
    second_root = fixture / second_id
    shutil.copytree(fixture / first.release_id, second_root)
    second = replace(first, release_id=second_id, storage_uri=second_id, version="v2")
    second = replace(second, release_checksum=_release_checksum(second))
    _write_manifest(second_root, second)
    second_archive = tmp_path / "second.zip"
    export_release_bundle(second_archive, fixture, [second], bundle.calendar)

    root = tmp_path / "published"
    archives = tmp_path / "archives"
    monkeypatch.setenv("FINBOARD_DATA_RELEASE_ROOT", str(root))
    monkeypatch.setenv("FINBOARD_DATA_BUNDLE_ROOT", str(archives))
    sessions = session_factory(_engine)

    def client() -> AsyncClient:
        app = FastAPI()
        app.state.session_maker = sessions
        app.include_router(router)
        app.include_router(job_routes.router)
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost")

    async def preview(http: AsyncClient, contents: bytes) -> Response:
        return await http.post(
            "/api/data/bundles/preview", content=contents, headers={"Content-Type": "application/zip"},
        )

    async def submit(http: AsyncClient, receipt: dict[str, Any]) -> str:
        response = await http.post("/api/data/bundles/imports", json={
            "bundle_id": receipt["bundle_id"], "checksum": receipt["checksum"],
        })
        assert response.status_code == 202, response.text
        job_id: str = response.json()["job_id"]
        return job_id

    async def wait_for_job(http: AsyncClient, job_id: str, expected: str) -> None:
        async with asyncio.timeout(15):
            for _ in range(300):
                job = (await http.get(f"/api/jobs/{job_id}")).json()
                if job["status"] == expected:
                    return
                await asyncio.sleep(0.05)
        raise AssertionError(f"Expected {expected}, got {job}")

    async with client() as http:
        first_receipt = (await preview(http, starter.read_bytes())).json()
        corrupt = await preview(http, b"bad ZIP")
        assert corrupt.status_code == 422
        duplicate = (await preview(http, starter.read_bytes())).json()
        assert duplicate["checksum"] == first_receipt["checksum"]
        second_receipt = (await preview(http, second_archive.read_bytes())).json()
        first_job = await submit(http, first_receipt)
        assert await submit(http, first_receipt) == first_job
        cancelled_job = await submit(http, duplicate)
        cancelled = await http.post(f"/api/jobs/{cancelled_job}/cancel", json={})
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancelled"
        second_job = await submit(http, second_receipt)

    # A receipt still binds the ZIP; changes after confirmation fail in the actual worker.
    staged_second = archives / f"{second_receipt['bundle_id']}.zip"
    staged_second.write_bytes(b"archive changed after confirmation")
    registry = JobExecutorRegistry()
    worker_id = "frozen-package-batch"
    registry.register(BUNDLE_JOB_KIND, ReleaseBundleExecutor(sessions, worker_id=worker_id))
    worker = BackgroundWorker(
        engine=_engine, session_maker=sessions, registry=registry,
        config=WorkerConfig(
            worker_id, poll_interval_seconds=0.05, max_concurrent=1,
            lease_timeout_seconds=60, heartbeat_interval_seconds=5, queues=["data"],
        ),
    )
    running = asyncio.create_task(worker.run())
    try:
        async with client() as reopened:
            await wait_for_job(reopened, first_job, "succeeded")
            await wait_for_job(reopened, second_job, "failed")
            await wait_for_job(reopened, cancelled_job, "cancelled")
            async with sessions() as session:
                repo = ResearchDatasetReleaseRepository(session)
                saved = await repo.require_usable(first.release_id)
                assert saved.release_checksum == first.release_checksum
                assert await repo.get(second.release_id) is None
            assert not list(root.glob(".bundle-import-*"))
            shutil.copyfile(second_archive, staged_second)
            retry = await submit(reopened, second_receipt)
            assert retry != second_job
            await wait_for_job(reopened, retry, "succeeded")
            assert await submit(reopened, second_receipt) == retry
        async with sessions() as session:
            repo = ResearchDatasetReleaseRepository(session)
            saved = await repo.require_usable(second_id)
            assert saved.release_checksum == second.release_checksum
    finally:
        worker.request_stop()
        await running
