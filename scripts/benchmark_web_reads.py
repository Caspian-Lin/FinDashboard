"""Serve and seed the isolated Web read-path fixture used by the browser probe."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import uuid4

import uvicorn
from fastapi import Request, Response
from sqlalchemy import Table, delete, event, insert
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import ORMExecuteState, Session
from sqlalchemy.pool import Pool

from finboard_api.research_distribution import create_app
from finboard_app.config import load_settings
from finboard_persistence import create_async_engine
from finboard_persistence.models import (
    BackgroundJobModel,
    ResearchRunArtifactModel,
    ResearchRunModel,
    ResearchTopicModel,
)

OWNER = "benchmark:web-reads"
STAMP = datetime(2026, 1, 2, tzinfo=UTC)
RUN_ID = "RR-web-read-benchmark-0000"
CASES = {"small": (40, 20, 26), "representative": (1_000, 300, 780)}


@dataclass
class ReadTiming:
    request_id: str = field(default_factory=lambda: uuid4().hex)
    query_count: int = 0
    sql_ms: float = 0
    checkout_ms: float = 0
    checkout_count: int = 0
    orm_started_at: float | None = None
    query_starts: dict[int, float] = field(default_factory=dict)


_read_timing: ContextVar[ReadTiming | None] = ContextVar("web_read_benchmark", default=None)


def isolated_db_url() -> str:
    settings = load_settings()
    url = make_url(settings.db_url)
    if (
        settings.env != "ci"
        or url.host not in {"127.0.0.1", "localhost", "::1"}
        or not url.database
        or url.database in {"postgres", "findashboard", "findashboard_test"}
    ):
        raise ValueError("Set FINBOARD_ENV=ci and FINBOARD_DB_URL to a disposable local database.")
    return settings.db_url


async def seed(scale: str) -> None:
    job_count, run_count, artifact_count = CASES[scale]
    engine = create_async_engine(isolated_db_url())
    try:
        async with engine.begin() as conn:
            await conn.execute(delete(BackgroundJobModel).where(BackgroundJobModel.requested_by == OWNER))
            await conn.execute(delete(ResearchTopicModel).where(ResearchTopicModel.created_by == OWNER))
            await conn.execute(delete(ResearchRunModel).where(ResearchRunModel.requested_by == OWNER))
            await conn.execute(
                insert(cast(Table, BackgroundJobModel.__table__)),
                [
                    {
                        "job_id": f"BJ-web-read-benchmark-{i:04d}",
                        "kind": "echo",
                        "queue": "research",
                        "status": "succeeded" if i % 3 else "failed",
                        "payload": {"steps": 1},
                        "payload_checksum": f"{i:064x}",
                        "idempotency_key": f"web-read-benchmark-{i}",
                        "requested_by": OWNER,
                        "created_at": STAMP - timedelta(minutes=i),
                        "updated_at": STAMP - timedelta(minutes=i),
                    }
                    for i in range(job_count)
                ],
            )
            await conn.execute(
                insert(cast(Table, ResearchTopicModel.__table__)),
                [
                    {
                        "topic_id": f"RT-web-read-benchmark-{i:04d}",
                        "created_by": OWNER,
                        "created_at": STAMP - timedelta(minutes=i),
                        "updated_at": STAMP - timedelta(minutes=i),
                        "payload": {
                            "title": f"Benchmark research topic {i:04d}",
                            "question": "Does portfolio exposure change in this synthetic sample?",
                            "summary": "",
                            "goal": None,
                            "open_questions": [],
                            "next_step": "",
                            "source_refs": [],
                        },
                        "status": "draft",
                    }
                    for i in range(run_count)
                ],
            )
            await conn.execute(
                insert(cast(Table, ResearchRunModel.__table__)),
                [
                    {
                        "run_id": f"RR-web-read-benchmark-{i:04d}",
                        "idempotency_key": f"web-read-benchmark-{i}",
                        "strategy_id": "web-read-benchmark",
                        "strategy_kind": "multi_factor",
                        "status": "completed",
                        "schema_version": "1",
                        "manifest_checksum": f"{i:064x}",
                        "manifest": {
                            "strategy_version": 1,
                            "initial_capital": 100_000,
                            "parameters": {},
                        },
                        "result": {"strategy_return": 0.02},
                        "requested_by": OWNER,
                        "created_at": STAMP - timedelta(minutes=i),
                    }
                    for i in range(run_count)
                ],
            )
            await conn.execute(
                insert(cast(Table, ResearchRunArtifactModel.__table__)),
                [
                    {
                        "run_id": RUN_ID,
                        "artifact_id": f"web-read-artifact-{i}",
                        "decision_id": f"web-read-decision-{i // 13}",
                        "sequence": i,
                        "stage": "feature",
                        "trace_id": f"{i:064x}",
                        "parent_trace_ids": [],
                        "payload": {"observations": list(range(256))},
                        "checksum": f"{i:064x}",
                    }
                    for i in range(artifact_count)
                ],
            )
    finally:
        await engine.dispose()


def serve(port: int, web_root: Path) -> None:
    isolated_db_url()
    os.environ["FINBOARD_RESEARCH_WEB_ROOT"] = str(web_root.resolve(strict=True))
    app = create_app()

    @event.listens_for(Session, "do_orm_execute")
    def start_orm(_state: ORMExecuteState) -> None:
        if (timing := _read_timing.get()) is not None:
            timing.orm_started_at = time.perf_counter()

    @event.listens_for(Pool, "checkout")
    def measure_checkout(_connection: object, _record: object, _proxy: object) -> None:
        if (timing := _read_timing.get()) is not None and timing.orm_started_at is not None:
            timing.checkout_ms += (time.perf_counter() - timing.orm_started_at) * 1000
            timing.checkout_count += 1
            timing.orm_started_at = None

    @event.listens_for(Engine, "before_cursor_execute")
    def start_query(*args: object) -> None:
        if (timing := _read_timing.get()) is not None:
            timing.query_starts[id(args[4])] = time.perf_counter()

    @event.listens_for(Engine, "after_cursor_execute")
    def end_query(*args: object) -> None:
        if (timing := _read_timing.get()) is not None:
            started = timing.query_starts.pop(id(args[4]), None)
            if started is not None:
                timing.sql_ms += (time.perf_counter() - started) * 1000
                timing.query_count += 1

    @app.middleware("http")
    async def measure_read(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method != "GET" or not request.url.path.startswith("/api/"):
            return await call_next(request)
        timing = ReadTiming()
        token = _read_timing.set(timing)
        started = time.perf_counter()
        try:
            response = await call_next(request)
            elapsed = (time.perf_counter() - started) * 1000
            response.headers["X-Finboard-Benchmark-Id"] = timing.request_id
            response.headers["Server-Timing"] = ", ".join((
                f"api;dur={elapsed:.2f}",
                f"sql;dur={timing.sql_ms:.2f}",
                f"queries;desc={timing.query_count}",
                f"checkout;dur={timing.checkout_ms:.2f}",
                f"checkouts;desc={timing.checkout_count}",
            ))
            return response
        finally:
            _read_timing.reset(token)

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False))
    with suppress(KeyboardInterrupt):
        asyncio.run(server.serve())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    seed_action = actions.add_parser("seed")
    seed_action.add_argument("scale", choices=CASES)
    serve_action = actions.add_parser("serve")
    serve_action.add_argument("--port", type=int, default=8067)
    serve_action.add_argument("--web-root", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    if args.action == "seed":
        asyncio.run(seed(args.scale))
    else:
        serve(args.port, args.web_root)


if __name__ == "__main__":
    main()
