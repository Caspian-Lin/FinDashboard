"""Projection parity, immutable release binding and storage guards for #657."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, event, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finboard_api.routes.backtest import get_history
from finboard_api.routes.research_diagnostics import call as rest_call
from finboard_app.period_performance import diagnostics_view
from finboard_backtest.research_run.contracts import FrozenArtifactRef, to_json_value
from finboard_data import DatasetReleaseSpec
from finboard_mcp.tools.backtest import backtest_history_get
from finboard_mcp.tools.diagnostics import call as mcp_call
from finboard_persistence import ResearchDatasetReleaseService
from finboard_persistence.models import (
    BacktestRunModel,
    ResearchDatasetReleaseInstrumentModel,
    ResearchRunModel,
)
from tests.integration.test_dataset_releases import _seed_bars
from tests.unit.test_background_jobs_research_run_executor import _make_manifest
from tests.unit.test_mcp_tools_reports import _make_app


async def test_frozen_comparison_reproduces_verified_bars_and_rejects_drift(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    root = tmp_path / "releases"
    monkeypatch.setenv("FINBOARD_DATA_RELEASE_ROOT", str(root))
    await _seed_bars(tmp_path / "cache")
    service = ResearchDatasetReleaseService(
        db_session, cache_dir=tmp_path / "cache", release_root=root,
    )
    symbol = "510300.SH"
    release = await service.publish(
        DatasetReleaseSpec(
            release_id="release-v1", dataset_name="multi_asset_daily_bars", source="fixed_sample",
            version="performance-fixture", start_date=date(2024, 1, 2), end_date=date(2024, 1, 5),
            code_version="integration-test", required_capabilities=("etf:index",),
        ),
        [symbol],
    )
    run_id = "RR-period-performance"
    manifest = replace(
        _make_manifest(run_id),
        dataset_releases=(FrozenArtifactRef(
            artifact_id=release.release_id, version=release.version,
            checksum=release.release_checksum, capabilities=("etf:index",),
        ),),
        benchmark_config={"symbol": symbol},
    )
    curve = [{"trade_date": f"2024-01-0{d}", "equity": str(100000 + 1000 * (d - 2))}
             for d in range(2, 6)]
    result = {"benchmark_return": 0.0, "benchmark_symbol": symbol, "equity_curve": curve}
    db_session.add(ResearchRunModel(
        run_id=run_id, idempotency_key="r657", strategy_id="fixture", strategy_kind="ma_cross",
        status="completed", schema_version="v2", manifest_checksum=manifest.checksum,
        manifest=to_json_value(manifest), requested_by="test", result=result, result_checksum="a" * 64,
    ))
    await db_session.commit()
    args = {"run_id": run_id, "start": "2024-01-03", "end": "2024-01-05", "view": "performance"}
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    assert db_session.bind is not None
    event.listen(db_session.bind.sync_engine, "before_cursor_execute", capture)
    try:
        rest = await rest_call(db_session, "interval", args)
        app = _make_app(async_sessionmaker(db_session.bind, expire_on_commit=False))
        mcp = await mcp_call(app, "interval", args)
    finally:
        event.remove(db_session.bind.sync_engine, "before_cursor_execute", capture)
    assert mcp.status == "ok", mcp.error
    assert rest == mcp.data
    assert not any("research_run_artifacts" in sql for sql in statements)
    assert rest["schema_version"] == "performance_v1"
    assert rest["benchmark"]["status"] == "available"
    assert rest["benchmark"]["release_checksum"] == release.release_checksum
    assert rest["period"]["anchor_date"] == "2024-01-02"
    assert rest["period"]["benchmark_return"] == 0.0
    assert rest["period"]["net_return"] == rest["period"]["excess_return"] == pytest.approx(0.03)
    assert rest["period"]["cash_returns"]["demand"] > 0

    async def replace_result(**changes: object) -> dict[str, Any]:
        await db_session.execute(update(ResearchRunModel).where(
            ResearchRunModel.run_id == run_id,
        ).values(result={**result, **changes}))
        return await rest_call(db_session, "interval", args)

    drift = await replace_result(benchmark_return=0.01)
    assert drift["benchmark"]["reason"] == "benchmark_return_mismatch"
    assert drift["period"]["excess_return"] is None
    mismatch = await replace_result(equity_curve=curve[:1] + curve[2:])
    assert mismatch["benchmark"]["reason"] == "benchmark_calendar_mismatch"
    assert mismatch["period"]["benchmark_return"] is None
    # Only this fixture's private release is changed. A corrupt Parquet file
    # must leave strategy performance visible without pricing a substitute.
    (root / release.release_id / release.instrument(symbol).artifact_path).write_bytes(b"corrupt")
    damaged = await replace_result()
    assert damaged["benchmark"]["reason"] == "benchmark_unreadable"
    assert damaged["period"]["benchmark_return"] is None
    assert damaged["period"]["net_return"] == pytest.approx(0.03)
    # An incomplete derived index must not trigger a rebuild on a report read.
    indexed = ResearchDatasetReleaseInstrumentModel
    await db_session.execute(delete(indexed).where(indexed.release_id == release.release_id))
    unindexed = await replace_result()
    assert unindexed["benchmark"]["reason"] == "benchmark_not_indexed"
    assert await db_session.scalar(select(indexed.id).where(indexed.release_id == release.release_id)) is None
    await db_session.execute(update(ResearchRunModel).where(
        ResearchRunModel.run_id == run_id,
    ).values(manifest={}))
    with pytest.raises(ValueError, match="invalid_initial_capital"):
        await diagnostics_view(db_session, run_id=run_id, start=args["start"], end=args["end"],
                               view="performance")
    await db_session.execute(update(ResearchRunModel).where(
        ResearchRunModel.run_id == run_id,
    ).values(status="running"))
    with pytest.raises(ValueError, match="performance_requires_completed_run"):
        await diagnostics_view(db_session, run_id=run_id, start=args["start"], end=args["end"],
                               view="performance")


async def test_exploratory_detail_uses_full_archive_before_downsampling(db_session: AsyncSession):
    row = BacktestRunModel(
        strategy="ma_cross", symbols=["510300.SH"], start="2023-12-30", end="2024-01-03",
        capital=Decimal(100), params={}, metrics={"benchmark_source": "first_symbol"},
        equity_curve=[
            {"date": "2023-12-30", "equity": 100, "benchmark": 100},
            {"date": "2023-12-31", "equity": 150, "benchmark": 90},
            {"date": "2024-01-02", "equity": 155, "benchmark": 95},
            {"date": "2024-01-03", "equity": 135, "benchmark": 99},
        ],
        fills=[],
    )
    db_session.add(row)
    await db_session.commit()
    rest = await get_history(
        row.id, equity_mode="summary", max_points=2, fills_limit=1, fills_offset=0,
        selection_snapshots="none", include_performance=True, session=db_session,
    )
    assert rest.performance is not None
    assert rest.performance["period"]["observations"] == 4
    assert rest.performance["years"][1]["net_return"] == pytest.approx(-0.10)
    assert rest.performance["years"][1]["excess_return"] == pytest.approx(-0.20)
    app = _make_app(async_sessionmaker(db_session.bind, expire_on_commit=False))
    mcp = await backtest_history_get(app, row.id, equity_mode="none", include_performance=True)
    assert mcp.status == "ok", mcp.error
    assert mcp.data["performance"] == rest.performance
    assert mcp.data["equity_curve"] == []
    legacy = await backtest_history_get(app, row.id)
    assert "performance" not in legacy.data
    default = await get_history(
        row.id, equity_mode="full", max_points=200, fills_limit=None, fills_offset=0,
        selection_snapshots="full", session=db_session,
    )
    assert "performance" not in default.model_dump()

    # The REST chart's float validator must not reject an otherwise valid ledger.
    row.equity_curve = [
        {**point, "benchmark": "bad"} if i == 2 else point
        for i, point in enumerate(row.equity_curve)
    ]
    await db_session.commit()
    damaged = await get_history(
        row.id, equity_mode="full", max_points=200, fills_limit=None, fills_offset=0,
        selection_snapshots="summary", include_performance=True, session=db_session,
    )
    projected = await backtest_history_get(app, row.id, equity_mode="full", include_performance=True)
    assert projected.status == "ok", projected.error
    assert damaged.performance == projected.data["performance"]
    assert damaged.performance is not None
    assert damaged.performance["years"][0]["benchmark_return"] == pytest.approx(-0.1)
    assert damaged.performance["years"][1]["benchmark_return"] is None
    assert damaged.performance["years"][1]["net_return"] == pytest.approx(-0.1)
    assert damaged.equity_curve[2].benchmark is None
    assert projected.data["equity_curve"][2]["benchmark"] is None
    assert row.equity_curve[2]["benchmark"] == "bad"
