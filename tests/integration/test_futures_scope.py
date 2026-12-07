"""验证期货构包登记至 DataScope 的路径。"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import delete, update

from finboard_app.cli import build_executor_registry
from finboard_app.config import Settings
from finboard_app.release_bundle import import_registered_bundle
from finboard_app.research_operation import OperationSource, ResearchOperationContext
from finboard_app.research_run_submission import (
    ResearchRunSubmissionService,
    ResearchRunSubmitInput,
)
from finboard_backtest.background_jobs.worker import BackgroundWorker, WorkerConfig
from finboard_backtest.data_scope import DataScopeSpec, ScopeResolutionError, resolve_data_scope
from finboard_backtest.research_run import ResearchActorType
from finboard_backtest.strategy_spec import (
    build_strategy_template,
    compile_registered_strategy_spec,
)
from finboard_data.futures_bundle import build_futures_bundle
from finboard_persistence import ResearchStrategySpecRepository, session_factory
from finboard_persistence.models import TradeCalModel
from tests.futures_bundle_fixtures import (
    DAILY_SOURCE,
    END,
    SAMPLE_DAY,
    START,
    write_futures_fixture,
)

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession


@pytest.mark.asyncio
async def test_futures_bundle_registers_and_scopes_selected_venues(
    _engine: AsyncEngine,  # noqa: PT019
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    contracts, daily, calendar, _ = write_futures_fixture(tmp_path)
    archive = tmp_path / "futures.zip"
    prefix = "test-futures-scope"
    build_futures_bundle(
        archive,
        contracts_file=contracts,
        daily_file=daily,
        calendar_file=calendar,
        release_prefix=prefix,
        source=DAILY_SOURCE,
        start=START,
        end=END,
    )
    staging = tmp_path / "releases"
    await import_registered_bundle(session_factory(_engine), archive, root=staging)
    scope = DataScopeSpec.model_validate(
        {
            "universe": {
                "markets": ["future"],
                "explicit_symbols": ["IF2506.CFFEX", "IF2507.CFFEX", "AU2506.SHFE", "AU2508.SHFE"],
                "filters": {"min_listing_days": 0},
            },
            "decision": {"start": "2025-06-16", "end": "2025-06-20"},
            "warmup_sessions": 2,
            "tail_sessions": 1,
            "bars_adjustment": "none",
            "datasets": {"required": ["bars", "futures_execution_daily"]},
            "release_selection": "locked",
            "locked_release_ids": [f"{prefix}-bars", f"{prefix}-execution"],
        }
    )

    resolved = await resolve_data_scope(db_session, scope)
    assert not resolved.blockers
    assert resolved.window.calendar_markets == ("CFFEX", "SHFE")
    assert resolved.window.warmup_start == date(2025, 6, 12)
    assert resolved.window.valuation_end == date(2025, 6, 23)
    assert set(resolved.execution_symbols) == set(scope.universe.explicit_symbols)
    assert {item.artifact_id for item in resolved.releases} == set(scope.locked_release_ids)
    assert (await resolve_data_scope(db_session, scope)).resolution_id == resolved.resolution_id

    await db_session.execute(
        update(TradeCalModel)
        .where(
            TradeCalModel.exchange == "SHFE",
            TradeCalModel.cal_date == SAMPLE_DAY,
        )
        .values(is_open=False)
    )
    drifted = await resolve_data_scope(db_session, scope)
    assert drifted.window == resolved.window
    assert drifted.resolution_id != resolved.resolution_id

    await db_session.execute(
        delete(TradeCalModel).where(
            TradeCalModel.exchange == "SHFE", TradeCalModel.cal_date == SAMPLE_DAY
        )
    )
    with pytest.raises(ScopeResolutionError, match="SHFE") as no_day:
        await resolve_data_scope(db_session, scope)
    assert no_day.value.code == "scope_calendar_incomplete"

    await db_session.execute(delete(TradeCalModel).where(TradeCalModel.exchange == "SHFE"))
    with pytest.raises(ScopeResolutionError, match="SHFE") as no_venue:
        await resolve_data_scope(db_session, scope)
    assert no_venue.value.code == "scope_calendar_unavailable"

    benchmark = scope.model_copy(
        update={"universe": scope.universe.model_copy(update={"explicit_symbols": ("IF0.CFFEX",)})}
    )
    with pytest.raises(ScopeResolutionError, match=r"IF0\.CFFEX") as continuous:
        await resolve_data_scope(db_session, benchmark)
    assert continuous.value.code == "scope_futures_monthly_contract_invalid"


@pytest.mark.asyncio
async def test_futures_scope_can_queue_and_complete_official_worker(
    _engine: AsyncEngine,  # noqa: PT019
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contracts, daily, calendar, _ = write_futures_fixture(tmp_path)
    archive = tmp_path / "futures.zip"
    prefix = "test-futures-worker"
    build_futures_bundle(
        archive,
        contracts_file=contracts,
        daily_file=daily,
        calendar_file=calendar,
        release_prefix=prefix,
        source=DAILY_SOURCE,
        start=START,
        end=END,
    )
    root = tmp_path / "releases"
    await import_registered_bundle(session_factory(_engine), archive, root=root)
    release_ids = (f"{prefix}-bars", f"{prefix}-execution")
    template = build_strategy_template(
        "futures_tsmom",
        strategy_id="fixture-futures-worker",
        dataset_release_ids=release_ids,
    )
    symbols = ("IF2507.CFFEX", "AU2508.SHFE")
    spec = template.model_copy(
        update={
            "universe": template.universe.model_copy(update={"explicit_symbols": symbols}),
        }
    )
    compiled = compile_registered_strategy_spec(spec)
    strategy_repo = ResearchStrategySpecRepository(db_session)
    await strategy_repo.create_draft(
        strategy_id=spec.strategy_id,
        schema_version=spec.schema_version,
        name=spec.name,
        strategy_kind=spec.strategy_kind,
        checksum=compiled.checksum,
        payload=spec.canonical_payload(),
    )
    await strategy_repo.publish(spec.strategy_id, 1, expected_version=1)
    scope = DataScopeSpec.model_validate(
        {
            "universe": {
                "markets": ["future"],
                "explicit_symbols": symbols,
                "filters": {"min_listing_days": 0},
            },
            "decision": {"start": "2025-06-16", "end": "2025-06-20"},
            "warmup_sessions": 2,
            "tail_sessions": 1,
            "bars_adjustment": "none",
            "datasets": {"required": ["bars", "futures_execution_daily"]},
            "release_selection": "locked",
            "locked_release_ids": release_ids,
            "benchmarks": ["IF2507.CFFEX"],
        }
    )
    resolution = await resolve_data_scope(db_session, scope)
    assert not resolution.blockers
    request = ResearchRunSubmitInput(
        idempotency_key="fixture-futures-worker",
        strategy_id=spec.strategy_id,
        strategy_version=1,
        dataset_release_ids=list(release_ids),
        code_version="fixture-data",
        initial_capital=Decimal("500000"),
        requested_by="test",
        parameters={"decision_schedule": {"kind": "daily"}},
        benchmark_config={"symbol": "IF2507.CFFEX"},
        data_scope=scope,
        data_scope_resolution_id=resolution.resolution_id,
    )
    ctx = ResearchOperationContext("test", ResearchActorType.HUMAN, OperationSource.SYSTEM)
    service = ResearchRunSubmissionService(db_session, release_root=root)
    report = await service.preflight(request, ctx)
    frozen = report.manifest.parameters["futures_execution"]
    assert frozen == {
        "version": "daily_exchange_settlement_v1",
        "release_id": release_ids[1],
        "contracts": sorted(symbols),
    }
    outcome = await service.submit(request, ctx)
    await db_session.commit()
    monkeypatch.setenv("FINBOARD_DATA_RELEASE_ROOT", str(root))
    maker = session_factory(_engine)
    worker = BackgroundWorker(
        engine=_engine,
        session_maker=maker,
        registry=build_executor_registry(Settings(), maker),
        config=WorkerConfig(
            worker_id="w-futures-research",
            poll_interval_seconds=0.05,
            max_concurrent=1,
            lease_timeout_seconds=60.0,
            heartbeat_interval_seconds=10.0,
        ),
    )
    await worker._fill_concurrency()
    for _ in range(400):
        if not worker._inflight:
            break
        await asyncio.sleep(0.025)
    assert not worker._inflight
    row = outcome.run_row
    await db_session.refresh(row)
    assert row.status == "completed", row.error_summary
    assert row.result is not None
    assert row.result["benchmark_return"] is not None
