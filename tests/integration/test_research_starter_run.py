"""随包样例通过 REST 预览、后台导入、无代码运行和重新连接读回。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from scripts.build_research_starter import build
from sqlalchemy import func, select

from finboard_api.routes.data_bundles import router as bundles
from finboard_api.routes.data_scopes import router as scopes
from finboard_api.routes.research_runs import router as runs
from finboard_api.routes.strategy_specs import router as strategies
from finboard_app.release_bundle_jobs import BUNDLE_JOB_KIND, ReleaseBundleExecutor
from finboard_app.starter_data import STARTER_BENCHMARK, STARTER_ID, STARTER_SYMBOLS
from finboard_backtest.research_run.signal_engine import build_signal_engine_adapter_factory
from finboard_persistence import (
    ResearchDatasetReleaseRepository,
    create_async_engine,
    session_factory,
)
from finboard_persistence.models import AuditLogModel, FillModel, OrderModel, PositionModel
from tests.integration.test_research_run_signal_engine_worker import _build_worker, _drain_worker

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncEngine


def _client(engine: AsyncEngine, archive: Path) -> AsyncClient:
    app = FastAPI()
    app.state.session_maker = session_factory(engine)
    app.state.research_starter_bundle = archive
    for router in (bundles, scopes, runs, strategies):
        app.include_router(router)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost")


async def _trading_counts(engine: AsyncEngine) -> list[int | None]:
    async with session_factory(engine)() as session:
        return [
            await session.scalar(select(func.count()).select_from(model))
            for model in (OrderModel, FillModel, PositionModel, AuditLogModel)
        ]


@pytest.mark.asyncio
@pytest.mark.timeout(90)
async def test_starter_bundle_runs_no_code_and_survives_reconnect(
    _engine: AsyncEngine,  # noqa: PT019
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = tmp_path / "starter.zip"
    await build(archive)
    root = tmp_path / "releases"
    monkeypatch.setenv("FINBOARD_DATA_RELEASE_ROOT", str(root))
    monkeypatch.setenv("FINBOARD_DATA_BUNDLE_ROOT", str(tmp_path / "bundles"))
    sessions = session_factory(_engine)
    trading_counts = await _trading_counts(_engine)
    strategy_id = "test-starter-momentum"
    spec_url = "/api/research/strategy-specs"
    runs_url = "/api/research/runs"

    async with _client(_engine, archive) as client:
        preview = await client.post("/api/data/bundles/starter/preview")
        assert preview.status_code == 200, preview.text
        details = preview.json()
        release_checksum = details["releases"][0]["release_checksum"]
        submit = await client.post(
            "/api/data/bundles/imports",
            json={"bundle_id": details["bundle_id"], "checksum": details["checksum"]},
        )
        assert submit.status_code == 202, submit.text

        adapter = build_signal_engine_adapter_factory(sessions, release_root=root)
        worker = _build_worker(_engine, adapter)
        worker._registry.register(BUNDLE_JOB_KIND, ReleaseBundleExecutor(
            sessions, worker_id="w-signal-engine",
        ))
        await _drain_worker(worker)

        template = await client.get(
            f"{spec_url}/templates/multi_factor",
            params={"strategy_id": strategy_id, "dataset_release_ids": STARTER_ID},
        )
        assert template.status_code == 200, template.text
        spec = template.json()
        spec["universe"]["exclude_st"] = False  # 合成标的没有真实风险警示。
        spec["validation_plan"]["benchmark_symbol"] = STARTER_BENCHMARK
        graph = spec["feature_graph"]
        graph["nodes"] = [node for node in graph["nodes"] if node["node_id"] in {
            "momentum", "volatility", "low_risk_score", "composite",
        }]
        composite = next(node for node in graph["nodes"] if node["node_id"] == "composite")
        composite.update(inputs=["momentum", "low_risk_score"], weights=[0.8, 0.2])
        spec["signal_rules"]["rules"][0]["threshold"] = 0.5
        draft = await client.post(f"{spec_url}/drafts", json={"spec": spec})
        assert draft.status_code == 201, draft.text
        published = await client.post(
            f"{spec_url}/{strategy_id}/publish", json={"version": 1, "expected_version": 1},
        )
        assert published.status_code == 200, published.text

        scope = {
            "universe": {"explicit_symbols": list(STARTER_SYMBOLS)},
            "decision": {"start": "2024-01-02", "end": "2024-02-23"},
            "warmup_sessions": 100, "tail_sessions": 1,
            "datasets": {"required": ["bars"]}, "bars_adjustment": "qfq",
            "release_selection": "locked", "locked_release_ids": [STARTER_ID],
            "benchmarks": [STARTER_BENCHMARK],
        }
        resolved = await client.post("/api/data/scopes/preview", json={
            "scope": scope, "strategy_id": strategy_id, "strategy_version": 1, "mode": "existing_spec",
        })
        assert resolved.status_code == 200, resolved.text
        assert not resolved.json()["blockers"]
        queued = await client.post(runs_url, json={
            "strategy_id": strategy_id, "strategy_version": 1,
            "dataset_release_ids": [STARTER_ID], "idempotency_key": "test-starter-run",
            "code_version": STARTER_ID, "initial_capital": "200000", "requested_by": "test-starter",
            "data_scope": scope, "data_scope_resolution_id": resolved.json()["resolution_id"],
            "parameters": {"decision_schedule": {"kind": "weekly"}},
        })
        assert queued.status_code == 201, queued.text
        run_url = f"{runs_url}/{queued.json()['run_id']}"
        await _drain_worker(worker)
        reply = await client.get(run_url)
        assert reply.status_code == 200, reply.text
        assert reply.json()["status"] == "completed", reply.text
        result_checksum = reply.json()["result_checksum"]
        assert result_checksum

    restarted = create_async_engine(_engine.url.render_as_string(hide_password=False))
    try:
        async with session_factory(restarted)() as session:
            registered = await ResearchDatasetReleaseRepository(session).require_usable(STARTER_ID)
            assert registered.release_checksum == release_checksum
        async with _client(restarted, archive) as client:
            recovered = await client.get(run_url)
            assert recovered.status_code == 200, recovered.text
            assert recovered.json()["result_checksum"] == result_checksum
            artifacts = await client.get(f"{run_url}/artifacts")
            assert artifacts.status_code == 200, artifacts.text
            assert {"report", "ledger"} <= {item["stage"] for item in artifacts.json()}
            assert all(item["checksum"] for item in artifacts.json())
        assert await _trading_counts(restarted) == trading_counts
    finally:
        await restarted.dispose()
