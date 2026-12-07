"""Measure release ZIP import through the real REST routes, queue and a fresh PostgreSQL schema."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
import socket
import statistics
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from functools import wraps
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import TYPE_CHECKING, Any
from unittest.mock import patch
from uuid import uuid4

import psutil  # type: ignore[import-untyped]
import uvicorn
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select, text

from finboard_api.routes import data_bundles, jobs
from finboard_app import release_bundle as service
from finboard_app.release_bundle_jobs import (
    BUNDLE_JOB_KIND,
    ReleaseBundleExecutor,
    submit_bundle_import,
)
from finboard_backtest.background_jobs.registry import JobExecutorRegistry
from finboard_backtest.background_jobs.worker import BackgroundWorker, WorkerConfig
from finboard_data import release_bundle as archive
from finboard_persistence import (
    ResearchDatasetReleaseRepository,
    create_async_engine,
    session_factory,
)
from finboard_persistence.base import Base
from finboard_persistence.models import ResearchDatasetReleaseInstrumentModel

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator


@contextmanager
def measure(timings: dict[str, float], worker_exited: asyncio.Event) -> Iterator[None]:
    def instrument(original: Any, label: str) -> Any:
        @wraps(original)
        def sync_call(*args: Any, **kwargs: Any) -> Any:
            start = perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                timings[label] += perf_counter() - start

        @wraps(original)
        async def async_call(*args: Any, **kwargs: Any) -> Any:
            start = perf_counter()
            try:
                return await original(*args, **kwargs)
            finally:
                timings[label] += perf_counter() - start

        return async_call if asyncio.iscoroutinefunction(original) else sync_call

    original_copy = archive._copy_hashed
    original_execute = ReleaseBundleExecutor.execute

    @wraps(original_copy)
    def copy_member(*args: Any, **kwargs: Any) -> tuple[int, str]:
        result = original_copy(*args, **kwargs)
        if args[1] is not None:
            timings["staged_member_bytes"] += result[0]
        return result

    @wraps(submit_bundle_import)
    async def submit(*args: Any, **kwargs: Any) -> Any:
        result = await submit_bundle_import(*args, **kwargs)
        timings["enqueued_at"] = perf_counter()
        return result

    @wraps(original_execute)
    async def execute(*args: Any, **kwargs: Any) -> Any:
        timings["worker_started_at"] = perf_counter()
        try:
            return await original_execute(*args, **kwargs)
        finally:
            timings["worker_finished_at"] = perf_counter()
            worker_exited.set()

    with ExitStack() as patches:
        for module, name, label in (
            (data_bundles, "_write_bundle", "upload_and_sha256_s"),
            (data_bundles, "preview_registered_bundle", "preview_s"),
            (service, "_check_bundle_checksum", "verify_archive_s"),
            (service, "unpack_release_bundle", "unpack_s"),
            (archive, "_verify_parquet", "verify_parquet_s"),
            (service, "_existing_conflicts", "verify_existing_files_s"),
            (service, "_add_metadata", "sql_metadata_s"),
        ):
            patches.enter_context(patch.object(module, name, instrument(getattr(module, name), label)))
        patches.enter_context(patch.object(archive, "_copy_hashed", copy_member))
        patches.enter_context(patch.object(data_bundles, "submit_bundle_import", submit))
        patches.enter_context(patch.object(ReleaseBundleExecutor, "execute", execute))
        yield


async def upload_chunks(path: Path) -> AsyncIterator[bytes]:
    with path.open("rb") as stream:
        while chunk := await asyncio.to_thread(stream.read, 1024 * 1024):
            yield chunk


async def wait_for_job(client: AsyncClient, job_id: str) -> dict[str, Any]:
    for _ in range(18_000):
        response = await client.get(f"/api/jobs/{job_id}")
        response.raise_for_status()
        job: dict[str, Any] = response.json()
        if job["status"] == "succeeded":
            return job
        if job["status"] in {"failed", "cancelled", "retry_waiting"}:
            raise RuntimeError(str(job.get("error_summary")))
        await asyncio.sleep(0.1)
    raise TimeoutError(f"Job deadline exceeded: {job_id}")


async def run_once(path: Path, client: AsyncClient, sessions: Any, *, expected_checksum: str) -> dict[str, Any]:
    timings: dict[str, float] = defaultdict(float)
    process = psutil.Process()
    peak_rss = process.memory_info().rss

    async def sample_memory() -> None:
        nonlocal peak_rss
        while True:
            peak_rss = max(peak_rss, process.memory_info().rss)
            await asyncio.sleep(0.05)

    sampler = asyncio.create_task(sample_memory())
    worker_exited = asyncio.Event()
    archive_bytes = (await asyncio.to_thread(path.stat)).st_size
    try:
        with measure(timings, worker_exited):
            start = perf_counter()
            response = await client.post(
                "/api/data/bundles/preview", content=upload_chunks(path),
                headers={"Content-Type": "application/zip", "Content-Length": str(archive_bytes)},
            )
            response.raise_for_status()
            preview = response.json()
            after_preview = perf_counter()
            if preview["checksum"] != expected_checksum or preview["release_conflicts"] or preview["calendar_conflict"]:
                raise ValueError("Unexpected archive checksum or conflict")
            receipt = {key: preview[key] for key in ("bundle_id", "checksum")}
            response = await client.post("/api/data/bundles/imports", json=receipt)
            response.raise_for_status()
            queued = response.json()
            after_submit = perf_counter()
            job = await wait_for_job(client, queued["job_id"])
            if job["result_ref"] != receipt["bundle_id"]:
                raise ValueError("Job result referred to an unexpected bundle")
            async with sessions() as session:
                repo = ResearchDatasetReleaseRepository(session)
                for release in preview["releases"]:
                    registered = await repo.require_usable(release["release_id"])
                    indexed = await session.scalar(select(func.count()).select_from(
                        ResearchDatasetReleaseInstrumentModel,
                    ).where(ResearchDatasetReleaseInstrumentModel.release_id == release["release_id"]))
                    if registered.release_checksum != release["release_checksum"] or indexed != release["symbol_count"]:
                        raise ValueError("Release checksum or instrument index changed")
            visible = perf_counter()
            await asyncio.wait_for(worker_exited.wait(), timeout=900)
        worker_started = timings.pop("worker_started_at")
        worker_finished = timings.pop("worker_finished_at")
        queue_wait = worker_started - timings.pop("enqueued_at")
        worker = worker_finished - worker_started
        timings["unpack_s"] -= timings["verify_parquet_s"]
        return {
            **timings, "upload_preview_http_s": after_preview - start,
            "confirm_http_s": after_submit - after_preview, "queue_s": queue_wait,
            "worker_s": worker, "register_and_complete_s": worker - timings["verify_archive_s"]
            - timings["unpack_s"] - timings["verify_parquet_s"],
            "e2e_visible_s": visible - start, "peak_process_rss_bytes": peak_rss,
            "archive_bytes": preview["archive_bytes"],
            "unpacked_bytes": preview["unpacked_bytes"],
            "releases": preview["releases"],
        }
    finally:
        sampler.cancel()
        await asyncio.gather(sampler, return_exceptions=True)


async def compare_imports(path: Path, directory: Path, db_url: str, checksum: str) -> list[dict[str, Any]]:
    schema = f"bundle_probe_{uuid4().hex}"
    control = create_async_engine(db_url)
    async with control.begin() as conn:
        await conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_async_engine(db_url, connect_args={"options": f"-csearch_path={schema}"})
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = session_factory(engine)
        app = FastAPI()
        app.state.session_maker = sessions
        app.include_router(data_bundles.router)
        app.include_router(jobs.router)
        registry = JobExecutorRegistry()
        worker_id = "bundle-probe"
        registry.register(BUNDLE_JOB_KIND, ReleaseBundleExecutor(sessions, worker_id=worker_id))
        worker = BackgroundWorker(
            engine=engine, session_maker=sessions, registry=registry,
            config=WorkerConfig(
                worker_id, poll_interval_seconds=0.1, max_concurrent=1,
                lease_timeout_seconds=60, heartbeat_interval_seconds=5, queues=["data"],
            ),
        )
        env = {
            "FINBOARD_DATA_RELEASE_ROOT": str(directory / "releases"),
            "FINBOARD_DATA_BUNDLE_ROOT": str(directory / "archives"),
        }
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        with patch.dict(os.environ, env), socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
            server_task = asyncio.create_task(server.serve(sockets=[listener]))
            worker_task = asyncio.create_task(worker.run())
            try:
                async with asyncio.timeout(10):
                    while not server.started:  # noqa: ASYNC110 - Uvicorn exposes a boolean.
                        await asyncio.sleep(0.05)
                async with AsyncClient(base_url=base_url, timeout=900, trust_env=False) as client:
                    results = []
                    for stage in ("first", "repeat"):
                        result = await run_once(path, client, sessions, expected_checksum=checksum)
                        archive_bytes = sum(p.stat().st_size for p in (directory / "archives").glob("*.zip"))
                        result["peak_temporary_payload_bytes"] = archive_bytes + int(result.get("staged_member_bytes", 0))
                        results.append({"scenario": stage, **result})
                    return results
            finally:
                server.should_exit = True
                worker.request_stop()
                await asyncio.gather(server_task, worker_task)
    finally:
        await engine.dispose()
        async with control.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        await control.dispose()


async def main(path: Path, workspace: Path, samples: int) -> None:
    db_url = os.environ["FINBOARD_BUNDLE_BENCH_DB_URL"]
    with path.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    await asyncio.to_thread(workspace.mkdir, parents=True, exist_ok=True)
    print(json.dumps({
        "archive": path.name, "sha256": checksum, "platform": platform.platform(),
        "logical_cores": os.cpu_count(), "memory_bytes": psutil.virtual_memory().total,
        "samples_per_scenario": samples, "cache": "source SHA-256 scanned before samples, no OS cache flush",
    }), flush=True)
    records = []
    for sample in range(samples):
        with TemporaryDirectory(prefix="bundle-probe-", dir=workspace) as temporary:
            records.extend(await compare_imports(path, Path(temporary), db_url, checksum))
        print(json.dumps({"sample": sample + 1, "imports": records[-2:]}), flush=True)
    for scenario in ("first", "repeat"):
        times = sorted(record["e2e_visible_s"] for record in records if record["scenario"] == scenario)
        print(json.dumps({
            "scenario": scenario, "p50_s": statistics.median(times),
            "p95_s": times[math.ceil(len(times) * 0.95) - 1],
        }), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--workspace", type=Path, default=Path(".tmp"))
    parser.add_argument("--samples", type=int, choices=range(1, 101), default=3)
    args = parser.parse_args()
    asyncio.run(main(args.archive, args.workspace.resolve(), args.samples), loop_factory=asyncio.SelectorEventLoop)
