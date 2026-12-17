"""点时模拟盘的 PostgreSQL 提交、成交和恢复契约。"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import cast
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_api.simulation_schemas import SimulationDecisionOut, SimulationMatchingIn
from finboard_backtest.research_run.contracts import stable_checksum as research_checksum
from finboard_persistence.models import (
    ResearchDatasetReleaseModel,
    ResearchRunArtifactModel,
    ResearchRunModel,
)
from finboard_persistence.trade_calendar_repo import TradeCalRepository
from finboard_shared.models import Bar, Symbol
from finboard_shared.types import BarPeriod, InstrumentType, Market, PositionSide
from finboard_simulation import (
    SimulationBarEvent,
    SimulationConfig,
    SimulationCorporateAction,
    SimulationCorporateActionKind,
    SimulationDecision,
    SimulationIsolationError,
    SimulationMarketPhase,
    SimulationMatchingConfig,
    SimulationRepository,
    SimulationService,
    SimulationSessionStatus,
    SimulationSourceMode,
    SimulationTarget,
)
from tests.integration.test_persistent_simulation import _seed_research

pytestmark = pytest.mark.integration
SHANGHAI = ZoneInfo("Asia/Shanghai")
CROSS_BORDER = "513100.SH"
GOLD = "518880.SH"


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), SHANGHAI)


def _observation(
    symbol: str,
    day: date,
    phase: SimulationMarketPhase,
    *,
    tradable: bool | None = None,
    observable_volume: str | None = None,
    iopv: str | None = None,
    price_text: str = "1",
) -> SimulationBarEvent:
    when = _at(day, 15) if phase is SimulationMarketPhase.CLOSE else _at(day, 9, 30)
    price = Decimal(price_text)
    return SimulationBarEvent(
        source_event_id=f"{symbol}-{day}-{phase}",
        trade_date=day,
        available_at=when,
        phase=phase,
        tradable=tradable,
        observable_volume=Decimal(observable_volume) if observable_volume is not None else None,
        iopv=Decimal(iopv) if iopv is not None else None,
        iopv_available_at=when - timedelta(seconds=15) if iopv is not None else None,
        bar=Bar(
            symbol=Symbol(symbol, Market.A_SHARE),
            period=BarPeriod.D1,
            timestamp=when,
            open=price,
            high=price,
            low=price,
            close=price,
            volume=Decimal("20000"),
            amount=Decimal("20000"),
        ),
    )


async def _create_forward_session(
    db: AsyncSession,
    matching: SimulationMatchingConfig,
    *,
    forward: bool = True,
    strategy_kind: str = "etf_rotation",
) -> tuple[SimulationService, str]:
    validation_id = "RR-simulation-validation-v2"
    release_id = "sim-etf-raw-fixture-v2"
    await _seed_research(
        db,
        strategy_id="sim_etf_forward",
        strategy_kind=strategy_kind,
        run_id=validation_id,
        release_id=release_id,
        decision_id="historical-friday",
        signal_trace_id="validation-signals",
    )
    repo = SimulationRepository(db)
    validation = await repo.get_research_run(validation_id)
    assert validation is not None
    manifest = {
        **validation.manifest,
        "strategy_version": 1,
        "parameters": {
            "decision_schedule": {"kind": "monthly"},
            "execution_price_mode": "verified_raw",
        },
        "portfolio_config": {"max_risk_contribution": 1.0, "max_weight_per_sleeve": 0.5},
    }
    validation.manifest = manifest
    validation.manifest_checksum = research_checksum(manifest)
    historical_day = date(2024, 6, 28)
    db.add(
        ResearchRunArtifactModel(
            run_id=validation_id,
            artifact_id="validation-target",
            decision_id="historical-friday",
            sequence=2,
            stage="targets_after_risk",
            trace_id="validation-targets",
            parent_trace_ids=[],
            payload={"business_date": historical_day.isoformat()},
            checksum="fixture-validated",
        )
    )
    db.add(
        ResearchRunModel(
            run_id="RR-simulation-forward-v2",
            idempotency_key="forward-run",
            strategy_id="sim_etf_forward",
            strategy_kind=strategy_kind,
            status="completed",
            schema_version="v2",
            manifest_checksum=research_checksum(manifest),
            manifest=manifest,
            result={"final_equity": "50000"},
            result_checksum="replay-proof",
            requested_by="tester",
        )
    )
    instruments = [
        {
            "code": symbol,
            "market": "a_share",
            "instrument_type": "etf",
            "etf_category": category,
            "available_at": _at(historical_day, 8).isoformat(),
            "ready": True,
            "execution": {
                "lot_size": "100",
                "price_tick": "0.001",
                "settlement_days": 0,
                "commission_rate": "0.0003",
                "commission_min": "5",
            },
        }
        for symbol, category in ((CROSS_BORDER, "cross_border"), (GOLD, "commodity"))
    ]
    db.add(
        ResearchDatasetReleaseModel(
            release_id=release_id,
            dataset_name="multi_asset_mixed",
            source="fixture",
            version="simulation-v2",
            schema_version="v1",
            start_date=historical_day,
            end_date=historical_day,
            period="1d",
            adjustment="none",
            code_version="fixture",
            metadata_version="v1",
            symbol_count=2,
            row_count=2,
            coverage_pct=Decimal("1"),
            quality_status="passed",
            capabilities=[],
            quality_report={},
            known_limitations=[],
            storage_uri="fixture://simulation",
            release_checksum="release-checksum",
            manifest={"instruments": instruments},
            published_at=_at(historical_day, 17),
        )
    )
    await db.flush()
    day = date(2024, 7, 31)
    decision_instant = _at(day, 15)
    raw_signals = {
        "business_date": day.isoformat(),
        "decision_at": decision_instant.isoformat(),
        "signals": [{"symbol": CROSS_BORDER}, {"symbol": GOLD}],
    }
    raw_targets = {
        "business_date": day.isoformat(),
        "decision_at": decision_instant.isoformat(),
        "targets": [
            {"symbol": symbol, "position_side": "long", "weight": 0.5}
            for symbol in (CROSS_BORDER, GOLD)
        ],
    }
    for i, (stage, payload) in enumerate(
        (("signals", raw_signals), ("targets_after_risk", raw_targets)), start=1
    ):
        db.add(
            ResearchRunArtifactModel(
                run_id="RR-simulation-forward-v2",
                artifact_id=f"forward-{stage}",
                decision_id="new-monthly",
                sequence=i,
                stage=stage,
                trace_id=f"verified-{stage}",
                parent_trace_ids=[],
                payload=payload,
                checksum=research_checksum(payload),
            )
        )
    await db.flush()
    service = SimulationService(repo)
    account = await service.create_account(
        name="前瞻模拟",
        initial_cash=Decimal("50000"),
        actor="tester",
    )
    row = await service.create_session(
        account_id=account.simulation_account_id,
        strategy_id="sim_etf_forward",
        strategy_version=1,
        validation_run_id=validation_id,
        data_release_id=release_id,
        source_mode=SimulationSourceMode.READONLY_MARKET,
        actor="tester",
        config=SimulationConfig(schema_version="v2", forward_decisions=forward, matching=matching),
    )
    sid = row.simulation_session_id
    await service.transition_session(sid, target=SimulationSessionStatus.RUNNING, actor="tester")
    return service, sid


async def test_forward_caps_observable_volume_and_order_fee_across_five_trading_days(
    db_session: AsyncSession,
) -> None:
    service, sid = await _create_forward_session(
        db_session,
        SimulationMatchingIn(
            max_participation=Decimal("1"),
            max_prior_turnover_share=Decimal("0.01"),
            minimum_slippage_ticks=Decimal("0.5"),
            max_open_trading_days=5,
            etf_exchange_fee_rate=Decimal("0.00004"),
        ).to_domain(),
    )
    dates = [
        date(2024, 7, 1) + timedelta(days=i)
        for i in range(39)
        if (date(2024, 7, 1) + timedelta(days=i)).weekday() < 5
    ]
    await TradeCalRepository(db_session).upsert_trading_days(set(dates), source="fixture")
    for day in dates:
        if day > date(2024, 7, 31):
            break
        for symbol in (CROSS_BORDER, GOLD):
            await service.process_bar(
                sid,
                _observation(
                    symbol,
                    day,
                    SimulationMarketPhase.CLOSE,
                    iopv="0.99" if symbol == CROSS_BORDER else None,
                ),
            )
    decision, orders, duplicate = await service.submit_forward_decision(
        sid,
        source_run_id="RR-simulation-forward-v2",
        source_decision_id="new-monthly",
        actor="tester",
    )
    assert not duplicate
    assert {row.asset_rule_key for row in orders} == {"cross_border_etf", "commodity_etf"}
    assert {row.signal_trace_id for row in orders} == {"verified-signals"}
    assert {row.status for row in orders} == {"acknowledged"}
    assert {row.eligible_after.astimezone(UTC) for row in orders} == {
        _at(date(2024, 7, 31), 15).astimezone(UTC)
    }
    proof = SimulationDecisionOut.model_validate(decision).forward_evidence
    assert proof is not None
    closes = proof["close_events"]
    assert isinstance(closes, dict)
    assert closes[CROSS_BORDER]["iopv_status"] == "observed"
    assert closes[GOLD]["iopv_status"] == "missing"
    replayed = await service.submit_forward_decision(
        sid,
        source_run_id="RR-simulation-forward-v2",
        source_decision_id="new-monthly",
        actor="retry",
    )
    assert replayed[2]
    assert replayed[0].checksum == decision.checksum

    after = [day for day in dates if day > date(2024, 7, 31)][:5]
    for index, day in enumerate(after):
        suspended = index == 0
        first = _observation(
            CROSS_BORDER,
            day,
            SimulationMarketPhase.OPEN,
            tradable=not suspended,
            observable_volume=None if suspended else "1000",
            iopv="1.0005" if not suspended else None,
        )
        result = await service.process_bar(sid, first)
        assert bool(result.fill_ids) is not suspended
        if suspended:
            assert (await service.process_bar(sid, first)).duplicate
            gold_result = await service.process_bar(
                sid,
                _observation(
                    GOLD, day, SimulationMarketPhase.OPEN, tradable=True, observable_volume="1000"
                ),
            )
            assert len(gold_result.fill_ids) == 1
        for symbol in (CROSS_BORDER, GOLD):
            await service.process_bar(sid, _observation(symbol, day, SimulationMarketPhase.CLOSE))

    fills = [row for row in await service.repo.list_fills(sid) if row.symbol == CROSS_BORDER]
    assert len(fills) == 4
    assert {row.quantity for row in fills} == {Decimal("100")}
    assert {row.price for row in fills} == {Decimal("1.001")}
    assert sum(row.commission for row in fills) == Decimal("5.00")

    ledger = await service.repo.list_ledger(sid)
    entries = [row.payload for row in ledger if row.event_type == "fill"]
    cross_entries = [entry for entry in entries if entry["symbol"] == CROSS_BORDER]
    assert len(cross_entries) == 4
    assert all(entry["side"] == "buy" for entry in cross_entries)
    assert all(Decimal(str(entry["signed_quantity"])) == 100 for entry in cross_entries)
    assert {entry["trade_date"] for entry in cross_entries} == {
        day.isoformat() for day in after[1:]
    }
    assert {entry["iopv_status"] for entry in cross_entries} == {"observed"}
    assert {entry["iopv"] for entry in cross_entries} == {"1.0005"}
    assert {entry["premium_fraction"] for entry in cross_entries} == {"0.000499750125"}
    first_cross = cross_entries[0]
    first_open = _observation(
        CROSS_BORDER,
        after[1],
        SimulationMarketPhase.OPEN,
        tradable=True,
        observable_volume="1000",
        iopv="1.0005",
    )
    assert first_cross["source_event_id"] == first_open.source_event_id
    assert first_open.iopv_available_at is not None
    assert first_cross["iopv_available_at"] == first_open.iopv_available_at.isoformat()
    fees = [cast(dict[str, str], entry["fee_breakdown"]) for entry in cross_entries]
    assert [fee["exchange_fee_to_date"] for fee in fees] == ["0.00", "0.01", "0.01", "0.02"]
    final_fee = fees[-1]
    assert final_fee["status"] == "configured_estimate"
    assert Decimal(final_fee["order_turnover_cny"]) == Decimal("400.4")
    assert final_fee["exchange_fee_rate"] == "0.00004"
    assert final_fee["commission_to_date"] == "5.00"
    assert final_fee["exchange_fee_to_date"] == "0.02"
    assert final_fee["remaining_commission_to_date"] == "4.98"
    gold_entry = next(entry for entry in entries if entry["symbol"] == GOLD)
    assert gold_entry["side"] == "buy"
    assert gold_entry["iopv_status"] == "missing"
    assert "premium_fraction" not in gold_entry
    cross_closes = [
        row.payload
        for row in ledger
        if row.event_type == "market_close" and row.payload["symbol"] == CROSS_BORDER
    ]
    assert cross_closes[0]["position_quantity"] == "0"
    assert Decimal(str(cross_closes[-1]["position_quantity"])) == 400
    waiting = [
        row
        for row in await service.repo.list_audit(sid, limit=1000)
        if row.action == "order_waiting"
    ]
    assert any(row.payload.get("reason") == "suspended" for row in waiting)
    refreshed = await service.repo.list_orders(sid)
    assert next(row for row in refreshed if row.symbol == CROSS_BORDER).status == "cancelled"
    with pytest.raises(SimulationIsolationError, match="服务端"):
        await service.submit_decision(
            sid,
            SimulationDecision(
                decision_id="invalid-manual",
                source_run_id=decision.source_run_id,
                source_decision_id=decision.source_decision_id,
                actor="tester",
                targets=(
                    SimulationTarget(
                        symbol=CROSS_BORDER,
                        market=Market.A_SHARE,
                        instrument_type=InstrumentType.ETF,
                        asset_rule_key="cross_border_etf",
                        position_side=PositionSide.LONG,
                        target_quantity=Decimal("100"),
                        signal_trace_id="fabricated",
                        reason="tester",
                    ),
                ),
            ),
        )


async def test_etf_actions_preserve_entitlement_and_sale_proceeds_release_next_day(
    db_session: AsyncSession,
) -> None:
    service, sid = await _create_forward_session(
        db_session,
        SimulationMatchingConfig(max_participation=Decimal("1"), defer_sale_proceeds=True),
        forward=False,
    )
    days = [date(2024, 7, 31) + timedelta(days=i) for i in range(3)]
    await TradeCalRepository(db_session).upsert_trading_days(set(days), source="fixture")
    first, record_day, split_day = days
    for symbol in (CROSS_BORDER, GOLD):
        await service.process_bar(sid, _observation(symbol, first, SimulationMarketPhase.CLOSE))

    async def submit(symbol: str, target: Decimal, intent: str) -> str:
        _, orders, _ = await service.submit_decision(
            sid,
            SimulationDecision(
                decision_id=intent,
                source_run_id="RR-simulation-validation-v2",
                source_decision_id="historical-friday",
                actor="tester",
                targets=(
                    SimulationTarget(
                        symbol=symbol,
                        market=Market.A_SHARE,
                        instrument_type=InstrumentType.ETF,
                        asset_rule_key="commodity_etf" if symbol == GOLD else "cross_border_etf",
                        position_side=PositionSide.LONG,
                        target_quantity=target,
                        signal_trace_id="validation-signals",
                        reason="fixture",
                    ),
                ),
            ),
        )
        assert len(orders) == 1
        return orders[0].status

    assert await submit(CROSS_BORDER, Decimal("49000"), "buy-etf") == "acknowledged"
    await service.process_bar(
        sid,
        _observation(
            CROSS_BORDER,
            record_day,
            SimulationMarketPhase.OPEN,
            tradable=True,
            observable_volume="60000",
        ),
    )
    for symbol in (CROSS_BORDER, GOLD):
        await service.process_bar(
            sid, _observation(symbol, record_day, SimulationMarketPhase.CLOSE)
        )

    record = SimulationCorporateAction(
        symbol=CROSS_BORDER,
        action_id="issuer-announcement-1",
        source="fixture_exchange",
        actor="tester",
        kind=SimulationCorporateActionKind.CASH_RECORD,
        trade_date=record_day,
        available_at=_at(record_day, 15, 1),
    )
    await service.process_corporate_action(sid, record)
    assert (await service.process_corporate_action(sid, record)).duplicate

    ordinary_equity = (await service.build_report(sid))["final_equity"]
    split = SimulationCorporateAction(
        symbol=CROSS_BORDER,
        action_id="issuer-announcement-2",
        source="fixture_exchange",
        actor="tester",
        kind=SimulationCorporateActionKind.SPLIT,
        trade_date=split_day,
        available_at=_at(split_day, 8),
        split_ratio=Decimal("1.25"),
    )
    await service.process_corporate_action(sid, split)
    report = await service.build_report(sid)
    assert report["final_equity"] == ordinary_equity
    account_id = str(report["account_id"])
    position = await service.repo.get_position(account_id, CROSS_BORDER, "long")
    assert position is not None
    assert position.total_quantity == Decimal("61250")
    assert position.available_quantity == position.total_quantity

    assert await submit(CROSS_BORDER, Decimal("0"), "sell-etf") == "acknowledged"
    result = await service.process_bar(
        sid,
        _observation(
            CROSS_BORDER,
            split_day,
            SimulationMarketPhase.OPEN,
            tradable=True,
            observable_volume="80000",
            price_text="0.800",
            iopv="0.7994",
        ),
    )
    assert len(result.fill_ids) == 1
    assert position.total_quantity == Decimal("0")
    assert await submit(GOLD, Decimal("10000"), "premature-buy") == "rejected"
    orders = await service.repo.list_orders(sid, decision_id="premature-buy")
    assert orders[0].reject_reason == "insufficient_cash"

    payment_day = date(2024, 8, 5)
    await TradeCalRepository(db_session).upsert_trading_days({payment_day}, source="fixture")
    pay = SimulationCorporateAction(
        symbol=CROSS_BORDER,
        action_id=record.action_id,
        source=record.source,
        actor=record.actor,
        kind=SimulationCorporateActionKind.CASH_PAYMENT,
        trade_date=payment_day,
        available_at=_at(payment_day, 8),
        net_cash_per_unit=Decimal("0.1"),
    )
    posted = await service.process_corporate_action(sid, pay)
    assert not posted.duplicate
    assert (await service.process_corporate_action(sid, pay)).duplicate
    ledger = await service.repo.list_ledger(sid)
    sale = next(
        row.payload for row in ledger if row.event_type == "fill" and row.payload["side"] == "sell"
    )
    assert Decimal(str(sale["signed_quantity"])) == -61250
    assert sale["price"] == "0.799"
    assert sale["trade_date"] == split_day.isoformat()
    assert sale["iopv"] == "0.7994"
    assert sale["premium_fraction"] == "-0.000500375281"
    assert sale["fee_breakdown"] == {"status": "missing_exchange_fee_rate"}
    payouts = [row for row in ledger if row.event_type == "cash_payment"]
    assert len(payouts) == 1
    assert payouts[0].cash_delta == Decimal("4900")
    assert await submit(GOLD, Decimal("10000"), "available-buy") == "acknowledged"


async def test_fixed_etf_runner_creates_new_trace_from_observed_month_end(
    db_session: AsyncSession,
) -> None:
    service, sid = await _create_forward_session(
        db_session,
        SimulationMatchingConfig(),
        strategy_kind="fixed_etf",
    )
    before = date(2024, 7, 30)
    month_end = date(2024, 7, 31)
    following = date(2024, 8, 1)
    await TradeCalRepository(db_session).upsert_trading_days(
        {before, month_end, following},
        source="fixture",
    )
    for symbol in (CROSS_BORDER, GOLD):
        await service.process_bar(sid, _observation(symbol, before, SimulationMarketPhase.CLOSE))
    with pytest.raises(SimulationIsolationError, match="月末"):
        await service.run_fixed_etf_forward(sid, actor="timer")

    await service.process_bar(
        sid, _observation(CROSS_BORDER, month_end, SimulationMarketPhase.CLOSE)
    )
    with pytest.raises(SimulationIsolationError, match="缺少同日"):
        await service.run_fixed_etf_forward(sid, actor="timer")
    await service.process_bar(sid, _observation(GOLD, month_end, SimulationMarketPhase.CLOSE))
    decision, orders, duplicate = await service.run_fixed_etf_forward(
        sid, actor="timer", trade_date=month_end
    )
    assert not duplicate
    assert decision.source_run_id == "RR-simulation-validation-v2"
    proof = SimulationDecisionOut.model_validate(decision).forward_evidence
    assert proof is not None
    assert proof["next_trading_day"] == following.isoformat()
    assert proof["target_weights"] == {CROSS_BORDER: "0.5", GOLD: "0.5"}
    trace_id = str(proof["signals_trace_id"])
    assert trace_id.startswith("SIM-T-")
    assert {row.signal_trace_id for row in orders} == {trace_id}
    assert {row.status for row in orders} == {"acknowledged"}
    replay = await service.run_fixed_etf_forward(sid, actor="retry", trade_date=month_end)
    assert replay[2]
    assert replay[0].checksum == decision.checksum
