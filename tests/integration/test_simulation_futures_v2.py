"""用实际冻结文件回放模拟夜盘、开平仓与正式结算。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_api.simulation_schemas import SimulationBarIn
from finboard_data.futures_bundle import build_futures_bundle
from finboard_data.futures_inputs import FuturesExecutionDaily
from finboard_data.release_bundle import unpack_release_bundle
from finboard_data.releases import FrozenReleaseProvider, ReleaseDatasetKind
from finboard_persistence.dataset_release_repo import ResearchDatasetReleaseRepository
from finboard_persistence.models import SimulationAccountModel, SimulationSessionModel
from finboard_shared.types import InstrumentType, Market, PositionSide, TimeInForce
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
from finboard_simulation.contracts import SimulationMarketPhase, SimulationProcessResult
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


async def _prepare_futures_replay(
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    symbols: tuple[str, ...],
    initial_cash: Decimal,
    risk: SimulationRiskLimits,
) -> tuple[
    SimulationService, SimulationSessionModel, SimulationAccountModel, FrozenReleaseProvider
]:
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
                "contracts": list(symbols),
            }
        },
    }
    await db_session.flush()
    service = SimulationService(repo)
    account = await service.create_account(
        name="期货模拟 fixture",
        initial_cash=initial_cash,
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
            risk=risk,
        ),
    )
    sid = session.simulation_session_id
    await service.transition_session(sid, target=SimulationSessionStatus.RUNNING, actor="tester")
    provider = FrozenReleaseProvider(
        release_root=release_root,
        release_id=official.release_id,
        expected_checksum=official.release_checksum,
    )
    return service, session, account, provider


async def test_v2_simulation_uses_night_trade_date_formal_settlement_and_close_today_fee(
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, session, account, provider = await _prepare_futures_replay(
        db_session,
        tmp_path,
        monkeypatch,
        symbols=(SYMBOL,),
        initial_cash=Decimal("500000"),
        risk=SimulationRiskLimits(
            max_order_value=Decimal("1000000"),
            max_symbol_position_value=Decimal("1000000"),
            max_gross_exposure=Decimal("2"),
        ),
    )
    repo = service.repo
    sid = session.simulation_session_id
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


@pytest.mark.parametrize("scenario", ["complete", "ioc", "risk_rejected", "invalid_close"])
async def test_v2_roll_waits_for_actual_close_fills(
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: Literal["complete", "ioc", "risk_rejected", "invalid_close"],
) -> None:
    old_symbol = "IF2506.CFFEX"
    new_symbol = "IF2507.CFFEX"
    service, session, account, provider = await _prepare_futures_replay(
        db_session,
        tmp_path,
        monkeypatch,
        symbols=(old_symbol, new_symbol),
        initial_cash=Decimal("3000000"),
        risk=SimulationRiskLimits(
            max_order_value=Decimal("5000000"),
            max_symbol_position_value=Decimal("5000000"),
            max_gross_exposure=Decimal("1" if scenario == "risk_rejected" else "3"),
        ),
    )
    repo = service.repo
    sid = session.simulation_session_id
    before, held_day, old_day = await provider.fetch_futures_execution_daily(
        old_symbol, date(2025, 6, 12), SAMPLE_DAY
    )
    new_previous, new_day = await provider.fetch_futures_execution_daily(
        new_symbol, date(2025, 6, 13), SAMPLE_DAY
    )

    async def replay(
        event_id: str,
        row: FuturesExecutionDaily,
        phase: SimulationMarketPhase,
        *,
        volume: int = 0,
        minute: int = 0,
        delay: int = 0,
    ) -> SimulationProcessResult:
        if phase is SimulationMarketPhase.CLOSE:
            price, stamp, available = row.close, row.session_close_at, row.available_at
        else:
            price = row.open
            stamp = row.session_open_at + timedelta(minutes=minute)
            available = stamp + timedelta(minutes=delay)
        assert price is not None
        return await service.process_bar(
            sid,
            SimulationBarIn(
                source_event_id=event_id,
                phase=phase,
                symbol=row.symbol,
                market=Market.FUTURE,
                contract_id=row.symbol.split(".")[0],
                trade_date=row.trade_date,
                timestamp=stamp,
                available_at=available,
                open=price,
                high=price,
                low=price,
                close=price,
                tradable=True if volume else None,
                observable_volume=Decimal(volume) if volume else None,
            ).to_domain(),
        )

    def target(symbol: str, lots: str, *, ioc: bool = False) -> SimulationTarget:
        return SimulationTarget(
            symbol=symbol,
            market=Market.FUTURE,
            instrument_type=InstrumentType.FUTURES,
            asset_rule_key="futures",
            position_side=PositionSide.LONG,
            target_quantity=Decimal(lots),
            signal_trace_id="approved-future-trace",
            reason="fixture",
            time_in_force=TimeInForce.IOC if ioc else TimeInForce.GFD,
        )

    await replay("seed-old-close", before, SimulationMarketPhase.CLOSE)
    await service.submit_decision(
        sid,
        SimulationDecision(
            decision_id="seed-old",
            source_run_id=RUN_ID,
            source_decision_id="approved-future-decision",
            actor="tester",
            targets=(target(old_symbol, "2"),),
        ),
    )
    assert (
        len(
            (await replay("seed-old-open", held_day, SimulationMarketPhase.OPEN, volume=2)).fill_ids
        )
        == 1
    )
    await replay("last-old-close", held_day, SimulationMarketPhase.CLOSE)
    await replay("last-new-close", new_previous, SimulationMarketPhase.CLOSE)

    _, (opening, closing), _ = await service.submit_decision(
        sid,
        SimulationDecision(
            decision_id="roll-to-july",
            source_run_id=RUN_ID,
            source_decision_id="approved-future-decision",
            actor="tester",
            targets=(
                target(new_symbol, "2"),
                target(
                    old_symbol,
                    "1.5" if scenario == "invalid_close" else "0",
                    ioc=scenario == "ioc",
                ),
            ),
        ),
    )
    if scenario == "invalid_close":
        assert closing.status == "rejected"
        assert closing.reject_reason == "invalid_quantity"
        assert opening.status == "cancelled"
    elif scenario == "risk_rejected":
        assert opening.status == "rejected"
        assert opening.reject_reason == "max_gross_exposure"
    else:
        assert opening.status == closing.status == "acknowledged"

    assert not (await replay("new-first", new_day, SimulationMarketPhase.OPEN, volume=2)).fill_ids
    first_close = await replay("old-partial", old_day, SimulationMarketPhase.OPEN, volume=1)
    if scenario == "invalid_close":
        assert not first_close.fill_ids
    else:
        assert len(first_close.fill_ids) == 1
        assert closing.filled_quantity == Decimal("1")
        assert opening.filled_quantity == 0

    if scenario in {"complete", "risk_rejected"}:
        assert closing.status == "partially_filled"
        assert not (
            await replay(
                "new-while-partial", new_day, SimulationMarketPhase.CONTINUOUS, volume=2, minute=1
            )
        ).fill_ids
        assert (
            len(
                (
                    await replay(
                        "old-finished",
                        old_day,
                        SimulationMarketPhase.CONTINUOUS,
                        volume=1,
                        minute=3,
                    )
                ).fill_ids
            )
            == 1
        )
        assert closing.status == "filled"
        duplicate = await replay("new-first", new_day, SimulationMarketPhase.OPEN, volume=2)
        assert duplicate.duplicate
        assert not duplicate.fill_ids
        # 晚到的报价在平仓完成前已形成, 即使此时可见也不能用于回填新腿。
        assert not (
            await replay(
                "new-delayed",
                new_day,
                SimulationMarketPhase.CONTINUOUS,
                volume=2,
                minute=2,
                delay=2,
            )
        ).fill_ids

    new_fill = await replay(
        "new-later", new_day, SimulationMarketPhase.CONTINUOUS, volume=2, minute=5
    )
    if scenario == "complete":
        assert len(new_fill.fill_ids) == 1
        assert opening.status == "filled"
        assert opening.filled_quantity == Decimal("2")
        duplicate = await replay(
            "new-later", new_day, SimulationMarketPhase.CONTINUOUS, volume=2, minute=5
        )
        assert duplicate.duplicate
        assert not duplicate.fill_ids
        fills = await repo.list_fills(sid)
        assert [(fill.symbol, fill.position_effect, fill.quantity) for fill in fills[1:]] == [
            (old_symbol, "close", Decimal("1")),
            (old_symbol, "close", Decimal("1")),
            (new_symbol, "open", Decimal("2")),
        ]
    else:
        assert not new_fill.fill_ids
        assert opening.filled_quantity == 0
        assert await repo.get_position(account.simulation_account_id, new_symbol, "long") is None
    assert account.frozen_cash == 0

    audit = await repo.list_audit(sid)
    if scenario in {"ioc", "invalid_close"}:
        if scenario == "ioc":
            assert closing.status == "cancelled"
        assert opening.status == "cancelled"
        (blocked,) = [row for row in audit if row.action == "futures_roll_blocked"]
        assert blocked.target == opening.simulation_order_id
        assert blocked.payload["close_order_id"] == closing.simulation_order_id
        assert blocked.payload["close_status"] == closing.status
        assert Decimal(str(blocked.payload["close_filled_quantity"])) == closing.filled_quantity
        assert any(
            row.action == "order_cancelled"
            and row.target == opening.simulation_order_id
            and row.payload["reason"] == "roll_close_incomplete"
            for row in audit
        )
    if scenario == "complete":
        assert [
            (row.payload["source_event_id"], row.payload["reason"], row.payload["close_order_ids"])
            for row in audit
            if row.action == "order_waiting" and row.target == opening.simulation_order_id
        ] == [
            ("new-first", "roll_waiting_for_close", [closing.simulation_order_id]),
            ("new-while-partial", "roll_waiting_for_close", [closing.simulation_order_id]),
            ("new-delayed", "roll_observation_before_close", [closing.simulation_order_id]),
        ]
