"""用正式期货工件和冻结收盘回放模拟盘的多空目标。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_api.deps import get_db_session
from finboard_api.routes.simulation import router
from finboard_api.simulation_schemas import SimulationBarIn
from finboard_app.research_run_store import SqlAlchemyResearchRunStore
from finboard_backtest.research_run.contracts import (
    FrozenArtifactRef,
    JsonValue,
    ResearchRunManifest,
    ResearchRunStatus,
    stable_checksum,
    to_json_value,
)
from finboard_backtest.research_run.futures_engine import FuturesResearchAdapter
from finboard_backtest.research_run.futures_policy import bind_futures_release
from finboard_backtest.research_run.runner import ResearchRunCoordinator
from finboard_backtest.strategy_spec import build_strategy_template
from finboard_data.futures_bundle import build_futures_bundle
from finboard_data.futures_inputs import FuturesExecutionDaily
from finboard_data.release_bundle import unpack_release_bundle
from finboard_data.releases import FrozenReleaseProvider, ReleaseDatasetKind
from finboard_persistence import ResearchRunRepository, ResearchStrategySpecRepository
from finboard_persistence.dataset_release_repo import ResearchDatasetReleaseRepository
from finboard_persistence.models import ResearchRunArtifactModel
from finboard_shared.types import Market
from finboard_simulation import (
    SimulationBarEvent,
    SimulationConfig,
    SimulationIsolationError,
    SimulationMarketPhase,
    SimulationRepository,
    SimulationRiskLimits,
    SimulationService,
    SimulationSessionStatus,
    SimulationSourceMode,
)
from tests.futures_bundle_fixtures import DAILY_SOURCE, write_futures_research_fixture

pytestmark = pytest.mark.integration
SYMBOLS = ("AU2508.SHFE", "IF2507.CFFEX")


def _market_event(row: FuturesExecutionDaily, phase: SimulationMarketPhase) -> SimulationBarEvent:
    if phase is SimulationMarketPhase.OPEN:
        price = row.open
        timestamp = available_at = row.session_open_at
    else:
        price = row.settlement_price if phase is SimulationMarketPhase.SETTLEMENT else row.close
        timestamp, available_at = row.session_close_at, row.available_at
    assert price is not None
    return SimulationBarIn(
        source_event_id=f"{row.symbol}:{row.trade_date}:{phase.value}",
        symbol=row.symbol,
        market=Market.FUTURE,
        contract_id=row.symbol.split(".")[0],
        timestamp=timestamp,
        available_at=available_at,
        trade_date=row.trade_date,
        phase=phase,
        tradable=True if phase is SimulationMarketPhase.OPEN else None,
        observable_volume=Decimal("100") if phase is SimulationMarketPhase.OPEN else None,
        open=price,
        high=price,
        low=price,
        close=price,
        settlement_price=price if phase is SimulationMarketPhase.SETTLEMENT else None,
    ).to_domain()


async def test_historical_futures_replays_formal_lots_with_a_point_in_time_cutoff(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    contracts, daily, calendar, days = write_futures_research_fixture(tmp_path)
    first_day, next_day = days[65:67]
    archive = tmp_path / "bundle.zip"
    root = tmp_path / "releases"
    root.mkdir()
    build_futures_bundle(
        archive,
        contracts_file=contracts,
        daily_file=daily,
        calendar_file=calendar,
        release_prefix="historical-futures-bridge",
        source=DAILY_SOURCE,
        start=days[0],
        end=days[-1],
    )
    bundle = unpack_release_bundle(archive, root)
    monkeypatch.setenv("FINBOARD_DATA_RELEASE_ROOT", str(root))
    for release in bundle.releases:
        await ResearchDatasetReleaseRepository(db_session).publish(release)
    bars = next(row for row in bundle.releases if row.dataset_kind is ReleaseDatasetKind.BARS)
    execution = next(
        row for row in bundle.releases if row.dataset_kind is ReleaseDatasetKind.FUTURES_EXECUTION_DAILY
    )

    template = build_strategy_template(
        "futures_tsmom",
        strategy_id="historical-futures-replay",
        dataset_release_ids=(bars.release_id, execution.release_id),
    )
    spec = template.model_copy(
        update={
            "universe": template.universe.model_copy(
                update={
                    "explicit_symbols": SYMBOLS,
                    "min_listing_days": 0,
                    "min_average_amount": None,
                }
            ),
            "feature_graph": template.feature_graph.model_copy(
                update={
                    "nodes": tuple(
                        node.model_copy(update={"window": 2}) if node.window else node
                        for node in template.feature_graph.nodes
                    ),
                }
            ),
        }
    )
    checksum = stable_checksum(spec.canonical_payload())
    strategies = ResearchStrategySpecRepository(db_session)
    await strategies.create_draft(
        strategy_id=spec.strategy_id,
        schema_version=spec.schema_version,
        name=spec.name,
        strategy_kind=spec.strategy_kind,
        checksum=checksum,
        payload=spec.canonical_payload(),
    )
    await strategies.publish(spec.strategy_id, 1, expected_version=1)
    parameters: dict[str, object] = {
        "decision_schedule": {"kind": "daily"},
        "research_window": {
            "warmup_start": days[0].isoformat(),
            "decision_start": first_day.isoformat(),
            "decision_end": first_day.isoformat(),
            "valuation_end": days[-1].isoformat(),
        },
    }
    parameters["futures_execution"] = bind_futures_release(spec, bundle.releases, bars, parameters)
    manifest = ResearchRunManifest(
        run_id="RR-historical-futures-bridge",
        idempotency_key="historical-futures-bridge",
        strategy_spec=spec,
        strategy_spec_checksum=checksum,
        dataset_releases=tuple(
            FrozenArtifactRef(release.release_id, release.version, release.release_checksum)
            for release in bundle.releases
        ),
        strategy_version=1,
        parameters=cast("dict[str, JsonValue]", to_json_value(parameters)),
        requested_by="tester",
        code_version="fixture",
        initial_capital=Decimal("500000"),
    )

    def factory(release_id: str) -> FrozenReleaseProvider:
        return FrozenReleaseProvider(release_root=root, release_id=release_id)

    result = await ResearchRunCoordinator(
        SqlAlchemyResearchRunStore(ResearchRunRepository(db_session))
    ).execute(manifest, FuturesResearchAdapter(factory))
    assert result.status is ResearchRunStatus.COMPLETED, result.error_summary

    artifacts = (
        await db_session.execute(
            select(ResearchRunArtifactModel).where(
                ResearchRunArtifactModel.run_id == manifest.run_id,
                ResearchRunArtifactModel.stage == "rebalance_plan",
            )
        )
    ).scalars()
    plans = {str(row.payload["business_date"]): row for row in artifacts}
    first = plans[first_day.isoformat()]
    no_rebalance = plans[next_day.isoformat()]
    first_id, no_rebalance_id = first.decision_id, no_rebalance.decision_id
    assert first_id is not None
    assert no_rebalance_id is not None
    assert no_rebalance.payload["instructions"] == []
    instructions = first.payload["instructions"]
    assert isinstance(instructions, list)
    expected = {
        (item["symbol"], item["action"].removeprefix("open_")): Decimal(item["target_quantity"])
        for item in instructions
    }
    assert set(expected) == {("AU2508.SHFE", "short"), ("IF2507.CFFEX", "long")}

    repo = SimulationRepository(db_session)
    service = SimulationService(repo)
    account = await service.create_account(
        name="期货历史回放",
        initial_cash=Decimal("2500000"),
        actor="tester",
    )
    session = await service.create_session(
        account_id=account.simulation_account_id,
        strategy_id=spec.strategy_id,
        strategy_version=1,
        validation_run_id=manifest.run_id,
        data_release_id=bars.release_id,
        source_mode=SimulationSourceMode.HISTORICAL_REPLAY,
        actor="tester",
        config=SimulationConfig(
            schema_version="v2",
            risk=SimulationRiskLimits(
                allow_short=True,
                max_order_value=Decimal("2500000"),
                max_symbol_position_value=Decimal("2500000"),
            ),
        ),
    )
    assert "forward_decisions" not in session.config
    sid = session.simulation_session_id
    await service.transition_session(sid, target=SimulationSessionStatus.RUNNING, actor="tester")

    async def submit(decision_id: str, *, run_id: str = manifest.run_id):
        return await service.submit_forward_decision(
            sid, source_run_id=run_id, source_decision_id=decision_id, actor="tester"
        )

    with pytest.raises(SimulationIsolationError, match="会话绑定"):
        await submit(first_id, run_id="RR-unrelated")
    with pytest.raises(SimulationIsolationError, match="缺少正式信号"):
        await submit("unrecognized-source-decision")
    session.data_release_id = execution.release_id
    with pytest.raises(SimulationIsolationError, match="区分 bars 主发布"):
        await submit(first_id)
    session.data_release_id = bars.release_id
    provider = factory(execution.release_id)
    first_gold, next_gold = await provider.fetch_futures_execution_daily(SYMBOLS[0], first_day, next_day)
    first_index, next_index = await provider.fetch_futures_execution_daily(SYMBOLS[1], first_day, next_day)

    await service.process_bar(sid, _market_event(first_gold, SimulationMarketPhase.OPEN))
    with pytest.raises(SimulationIsolationError, match="到达冻结决策时点"):
        await submit(first_id)
    await service.process_bar(sid, _market_event(first_gold, SimulationMarketPhase.SETTLEMENT))
    with pytest.raises(SimulationIsolationError, match=r"IF2507\.CFFEX 缺少同日"):
        await submit(first_id)
    await service.process_bar(sid, _market_event(first_index, SimulationMarketPhase.CLOSE))

    run = await repo.get_research_run(manifest.run_id)
    assert run is not None
    frozen = run.manifest
    run.manifest = {**frozen, "requested_by": "tampered"}
    with pytest.raises(SimulationIsolationError, match="清单与会话策略或校验和"):
        await submit(first_id)
    run.manifest = frozen
    checksum_before = first.checksum
    first.checksum = "invalid"
    with pytest.raises(SimulationIsolationError, match="阶段产物校验和"):
        await submit(first_id)
    first.checksum = checksum_before

    decision, orders, duplicate = await submit(first_id)
    assert not duplicate
    assert {
        (order.symbol, order.position_side): order.quantity for order in orders
    } == expected
    assert {order.status for order in orders} == {"acknowledged"}
    trace = decision.payload["forward_evidence"]
    assert isinstance(trace, dict)
    assert trace["manifest_checksum"] == manifest.checksum
    assert trace["rebalance_plan_checksum"] == first.checksum
    assert trace["bars_release_checksum"] == bars.release_checksum
    assert trace["execution_release_checksum"] == execution.release_checksum
    assert trace["reference_events"]["AU2508.SHFE"]["phase"] == "settlement"
    risk = await repo.decision_evidence(manifest.run_id, first_id)
    weights = risk["targets_after_risk"].payload["targets"]
    assert isinstance(weights, list)
    assert {item["position_side"]: item["weight"] > 0 for item in weights} == {
        "long": True,
        "short": False,
    }
    with pytest.raises(SimulationIsolationError, match="到达冻结决策时点"):
        await submit(no_rebalance_id)

    for row in (next_gold, next_index):
        assert (await service.process_bar(sid, _market_event(row, SimulationMarketPhase.OPEN))).fill_ids
    for row in (next_gold, next_index):
        await service.process_bar(sid, _market_event(row, SimulationMarketPhase.CLOSE))
    assert any(order.status == "partially_filled" for order in orders)
    holdings = {(order.symbol, order.position_side): order.filled_quantity for order in orders}
    order_status = {order.simulation_order_id: order.status for order in orders}
    no_trade, no_orders, duplicate = await submit(no_rebalance_id)
    assert not duplicate
    assert not no_orders
    assert no_trade.payload["targets"] == []
    targets_artifacts = await repo.decision_evidence(manifest.run_id, no_rebalance_id)
    assert targets_artifacts["targets_after_risk"].payload["targets"]
    positions = await repo.list_positions(account.simulation_account_id)
    assert {(item.symbol, item.position_side): item.total_quantity for item in positions} == holdings
    assert {order.simulation_order_id: order.status for order in orders} == order_status

    async def get_session():
        yield db_session

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db_session] = get_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            f"/api/simulation/sessions/{sid}/forward-decisions",
            json={
                "actor": "tester",
                "source_run_id": manifest.run_id,
                "source_decision_id": first_id,
            },
        )
    assert response.status_code == 201, response.text
    assert response.json()["duplicate"]
    assert response.json()["decision"]["checksum"] == decision.checksum
    assert [row["simulation_order_id"] for row in response.json()["orders"]] == [
        row.simulation_order_id for row in orders
    ]
