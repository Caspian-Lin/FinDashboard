"""用实际冻结文件回放模拟夜盘、开平仓与正式结算。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_api.simulation_schemas import SimulationBarIn
from finboard_data.futures_bundle import build_futures_bundle
from finboard_data.release_bundle import unpack_release_bundle
from finboard_data.releases import FrozenReleaseProvider, ReleaseDatasetKind
from finboard_persistence.dataset_release_repo import ResearchDatasetReleaseRepository
from finboard_shared.types import InstrumentType, Market, PositionSide
from finboard_simulation import (
    SimulationConfig,
    SimulationDecision,
    SimulationIsolationError,
    SimulationMarketPhase,
    SimulationMatchingConfig,
    SimulationRepository,
    SimulationRiskLimits,
    SimulationService,
    SimulationSessionStatus,
    SimulationSourceMode,
    SimulationTarget,
)
from tests.futures_bundle_fixtures import (
    DAILY_SOURCE,
    END,
    SAMPLE_DAY,
    START,
    write_futures_fixture,
)
from tests.integration.test_persistent_simulation import _seed_research

pytestmark = pytest.mark.integration
SHANGHAI = ZoneInfo("Asia/Shanghai")
SYMBOL = "AU2508.SHFE"
RUN_ID = "RR-futures-v2-simulation"


async def test_v2_simulation_uses_night_trade_date_formal_settlement_and_close_today_fee(
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contracts, daily, calendar, _ = write_futures_fixture(tmp_path)
    archive = tmp_path / "bundle.zip"
    build_futures_bundle(
        archive,
        contracts_file=contracts,
        daily_file=daily,
        calendar_file=calendar,
        release_prefix="sim-futures-proof",
        source=DAILY_SOURCE,
        start=START,
        end=END,
    )
    release_root = tmp_path / "release-root"
    release_root.mkdir()
    bundle = unpack_release_bundle(archive, release_root)
    releases = {release.dataset_kind: release for release in bundle.releases}
    bars = releases[ReleaseDatasetKind.BARS]
    official = releases[ReleaseDatasetKind.FUTURES_EXECUTION_DAILY]
    monkeypatch.setenv("FINBOARD_DATA_RELEASE_ROOT", str(release_root))
    for release in (bars, official):
        await ResearchDatasetReleaseRepository(db_session).publish(release)

    await _seed_research(
        db_session,
        strategy_id="sim_futures_verified",
        strategy_kind="futures_tsmom",
        run_id=RUN_ID,
        release_id=bars.release_id,
        decision_id="approved-future-decision",
        signal_trace_id="approved-future-trace",
    )
    repo = SimulationRepository(db_session)
    run = await repo.get_research_run(RUN_ID)
    assert run is not None
    run.manifest = {
        **run.manifest,
        "dataset_releases": [
            {"artifact_id": release.release_id, "checksum": release.release_checksum}
            for release in (bars, official)
        ],
        "parameters": {
            "futures_execution": {
                "version": "daily_exchange_settlement_v1",
                "release_id": official.release_id,
                "contracts": [SYMBOL],
            }
        },
    }
    await db_session.flush()
    service = SimulationService(repo)
    account = await service.create_account(
        name="夜盘合约 fixture",
        initial_cash=Decimal("500000"),
        actor="tester",
    )
    session = await service.create_session(
        account_id=account.simulation_account_id,
        strategy_id="sim_futures_verified",
        strategy_version=1,
        validation_run_id=RUN_ID,
        data_release_id=bars.release_id,
        source_mode=SimulationSourceMode.HISTORICAL_REPLAY,
        actor="tester",
        config=SimulationConfig(
            schema_version="v2",
            matching=SimulationMatchingConfig(
                max_participation=Decimal("1"), slippage_bps=Decimal("0")
            ),
            risk=SimulationRiskLimits(
                max_order_value=Decimal("1000000"),
                max_symbol_position_value=Decimal("1000000"),
                max_gross_exposure=Decimal("2"),
            ),
        ),
    )
    sid = session.simulation_session_id
    await service.transition_session(sid, target=SimulationSessionStatus.RUNNING, actor="tester")
    provider = FrozenReleaseProvider(
        release_root=release_root,
        release_id=official.release_id,
        expected_checksum=official.release_checksum,
    )
    previous, trading_day = await provider.fetch_futures_execution_daily(
        SYMBOL, date(2025, 6, 13), SAMPLE_DAY
    )

    def observation(
        event_id: str,
        phase: str,
        trade_date: date,
        timestamp: datetime,
        price: Decimal,
        *,
        available_at: datetime | None = None,
        settlement: Decimal | None = None,
    ) -> SimulationBarIn:
        return SimulationBarIn(
            source_event_id=event_id,
            phase=SimulationMarketPhase(phase),
            symbol=SYMBOL,
            market=Market.FUTURE,
            contract_id="AU2508",
            trade_date=trade_date,
            timestamp=timestamp,
            available_at=available_at or timestamp,
            open=price,
            high=price,
            low=price,
            close=price,
            tradable=(True if phase in ("open", "continuous") else None),
            observable_volume=(Decimal("5") if phase in ("open", "continuous") else None),
            settlement_price=settlement,
        )

    async def submit(intent: str, lots: int) -> dict[str, object]:
        _, orders, _ = await service.submit_decision(
            sid,
            SimulationDecision(
                decision_id=intent,
                source_run_id=RUN_ID,
                source_decision_id="approved-future-decision",
                actor="tester",
                targets=(
                    SimulationTarget(
                        symbol=SYMBOL,
                        market=Market.FUTURE,
                        instrument_type=InstrumentType.FUTURES,
                        asset_rule_key="futures",
                        position_side=PositionSide.LONG,
                        target_quantity=Decimal(lots),
                        signal_trace_id="approved-future-trace",
                        reason="fixture",
                    ),
                ),
            ),
        )
        assert len(orders) == 1
        assert orders[0].status == "acknowledged"
        return orders[0].rule_snapshot

    assert previous.close is not None
    await service.process_bar(
        sid,
        observation(
            "prev-close",
            "close",
            previous.trade_date,
            previous.session_close_at,
            previous.close,
            available_at=previous.available_at,
        ).to_domain(),
    )
    open_snapshot = await submit("open-1", 1)
    assert open_snapshot["multiplier"] == "1000"
    assert trading_day.open is not None
    await service.process_bar(
        sid,
        observation(
            "night-open",
            "open",
            SAMPLE_DAY,
            trading_day.session_open_at,
            trading_day.open,
        ).to_domain(),
    )
    assert session.clock["trade_date"] == SAMPLE_DAY.isoformat()
    pos = await repo.get_position(account.simulation_account_id, SYMBOL, "long")
    assert pos is not None
    assert pos.last_settlement_date is None
    assert pos.margin_used == trading_day.open * Decimal("1000") * trading_day.margin_rate

    close_snapshot = await submit("close-today", 0)
    assert close_snapshot["margin_rate"] == str(trading_day.margin_rate)
    after_midnight = datetime(2025, 6, 14, 0, 1, tzinfo=SHANGHAI)
    price = trading_day.open + trading_day.tick_size
    await service.process_bar(
        sid, observation("night-close", "continuous", SAMPLE_DAY, after_midnight, price).to_domain()
    )
    entries = await repo.list_fills(sid)
    by_effect = {row.position_effect: row for row in entries}
    assert (
        by_effect["open"].commission
        == trading_day.open * Decimal("1000") * trading_day.open_fee_rate
    )
    assert (
        by_effect["close"].commission == price * Decimal("1000") * trading_day.close_today_fee_rate
    )
    assert pos.total_quantity == 0

    await submit("open-2", 1)
    entry = trading_day.settlement_price - Decimal("0.1")
    await service.process_bar(
        sid,
        observation(
            "night-reopen",
            "continuous",
            SAMPLE_DAY,
            after_midnight + timedelta(minutes=5),
            entry,
        ).to_domain(),
    )
    assert trading_day.close is not None
    assert trading_day.close != trading_day.settlement_price
    await service.process_bar(
        sid,
        observation(
            "close-v2",
            "close",
            SAMPLE_DAY,
            trading_day.session_close_at,
            trading_day.close,
            available_at=trading_day.available_at,
        ).to_domain(),
    )
    assert pos.last_settlement_date is None
    wrong = observation(
        "invalid-settlement",
        "settlement",
        SAMPLE_DAY,
        trading_day.session_close_at,
        trading_day.close,
        available_at=trading_day.available_at,
        settlement=trading_day.close,
    )
    with pytest.raises(SimulationIsolationError, match="正式结算"):
        async with db_session.begin_nested():
            await service.process_bar(sid, wrong.to_domain())
    assert await repo.get_market_event(sid, wrong.source_event_id) is None

    settlement = observation(
        "official-settlement",
        "settlement",
        SAMPLE_DAY,
        trading_day.session_close_at,
        trading_day.settlement_price,
        available_at=trading_day.available_at,
        settlement=trading_day.settlement_price,
    )
    await service.process_bar(sid, settlement.to_domain())
    assert (await service.process_bar(sid, settlement.to_domain())).duplicate
    assert pos.last_settlement_date == SAMPLE_DAY
    assert pos.last_settlement_price == trading_day.settlement_price
    rows = await repo.list_ledger(sid)
    settled = [row for row in rows if row.event_type == "daily_settlement"]
    assert len(settled) == 1
    assert settled[0].realized_pnl == (trading_day.settlement_price - entry) * Decimal("1000")

    missing_day = END + timedelta(days=1)
    missing = observation(
        "missing-rule",
        "continuous",
        missing_day,
        datetime.combine(missing_day, datetime.min.time(), SHANGHAI),
        price,
    )
    with pytest.raises(SimulationIsolationError, match=r"缺少点时期货规则|无法读取"):
        async with db_session.begin_nested():
            await service.process_bar(sid, missing.to_domain())
    assert await repo.get_market_event(sid, missing.source_event_id) is None
