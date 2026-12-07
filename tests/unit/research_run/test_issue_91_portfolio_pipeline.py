"""#91 正式组合流水线接入 ResearchRun 的端到端回归。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from finboard_backtest.portfolio import AssetLotInfo, CovarianceEstimate, RebalancePlan
from finboard_backtest.portfolio.builder import PortfolioBuildInput, to_research_constraint_outcomes
from finboard_backtest.portfolio.contracts import PortfolioConstraints, Signal
from finboard_backtest.research_run import (
    DecisionBundle,
    FeatureValue,
    InMemoryResearchRunStore,
    NormalizedSignal,
    ResearchConstraintViolationError,
    ResearchFillAction,
    ResearchOrderStatus,
    ResearchPositionSide,
    ResearchRunConflictError,
    ResearchRunCoordinator,
    ResearchRunManifest,
    ResearchRunStatus,
    UniverseCandidate,
    stable_checksum,
)
from finboard_backtest.research_run.config_overrides import FEE_POLICY_VERSION, RankBuffer
from finboard_backtest.research_run.contracts import (
    DECISION_EXECUTION_POLICY_VERSION,
    POSITION_LIMIT_POLICY_VERSION,
    TURNOVER_PROJECTION_POLICY_VERSION,
    RebalanceInstruction,
)
from finboard_backtest.research_run.fee_schedule import freeze_stamp_duty_schedule
from finboard_backtest.research_run.portfolio_pipeline import (
    PortfolioDecisionInput,
    PortfolioPipelineAdapter,
    _build_turnover_target,
    _execute_research_plan,
    _PipelineState,
    _rank_buffer_signals,
    _target_turnover,
)
from finboard_backtest.research_run.signal_engine import evaluate_signal_rules
from finboard_backtest.strategy_spec import (
    RiskExitPolicy,
    RiskExitRule,
    RiskExitType,
)
from finboard_backtest.strategy_spec.contracts import (
    ConstraintName,
    PortfolioConstraintRef,
    ResearchStrategySpec,
    SignalAction,
    SignalComparator,
    SignalConflictPolicy,
    SignalRule,
    SignalRules,
)
from finboard_shared.types import InstrumentType, Market

SYMBOLS = ("A.SH", "B.SH", "C.SH")


async def _collect_decisions(
    adapter: PortfolioPipelineAdapter,
    manifest: ResearchRunManifest,
) -> list[DecisionBundle]:
    adapter.validate_manifest(manifest)
    return [decision async for decision in adapter.decisions(manifest)]


def _covariance() -> CovarianceEstimate:
    return CovarianceEstimate(
        matrix=np.diag([0.09, 0.01, 0.01]),
        tickers=list(SYMBOLS),
        shrinkage=0.0,
        n_observations=252,
    )


def _manifest(manifest_factory, *, run_id: str = "RR-pipeline-source"):
    manifest = manifest_factory(
        run_id=run_id,
        idempotency_key=f"idempotency-{run_id}",
    )
    return replace(
        manifest,
        portfolio_config={
            "overrides": {
                "max_weight_per_asset": 0.50,
                "max_weight_per_sleeve": 1.0,
                "max_risk_contribution": 0.40,
            }
        },
    )


def _input(
    *,
    day: int = 2,
    covariance: CovarianceEstimate | None = None,
    prices: dict[str, float] | None = None,
    fill_ratios: dict[str, float] | None = None,
    rejected: frozenset[str] = frozenset(),
) -> PortfolioDecisionInput:
    business_date = date(2025, 1, day)
    decision_at = datetime(2025, 1, day, 15, tzinfo=UTC)
    execution_at = datetime(2025, 1, day + 1, 9, 30, tzinfo=UTC)
    mark_prices = prices or dict.fromkeys(SYMBOLS, 10.0)
    return PortfolioDecisionInput(
        business_date=business_date,
        decision_at=decision_at,
        execution_at=execution_at,
        candidates=tuple(
            UniverseCandidate(
                symbol=symbol,
                included=True,
                reasons=("通过冻结候选池规则",),
                asset_class="equity",
                market="a_share",
            )
            for symbol in SYMBOLS
        ),
        features=tuple(
            FeatureValue(
                symbol=symbol,
                feature_id="close",
                value=mark_prices[symbol],
                source_artifact_ids=("release-v1",),
                available_at=decision_at,
            )
            for symbol in SYMBOLS
        ),
        signals=tuple(
            NormalizedSignal(
                symbol=symbol,
                score=1.0,
                action="buy",
                rule_id="fixed-research-signal",
                factor_snapshot_id="factor-v1",
                rationale="冻结输入中的标准化多头信号",
            )
            for symbol in SYMBOLS
        ),
        prices=mark_prices,
        execution_prices=mark_prices,
        lot_info={symbol: AssetLotInfo(code=symbol, lot_size=100) for symbol in SYMBOLS},
        input_artifact_ids=("release-v1", "factor-v1"),
        covariance=covariance,
        sleeve_map=dict.fromkeys(SYMBOLS, "equity"),
        fill_ratio_by_symbol=fill_ratios or {},
        rejected_symbols=rejected,
    )


@pytest.mark.asyncio
async def test_raw_pipeline_matches_session_price_and_settles_distribution(manifest_factory) -> None:
    from finboard_backtest.research_run.raw_execution import Distribution, VerifiedExecutionMarket

    first_day, fill_day, record, ex_day, pay_day, listing_day = (
        date(2025, 1, day) for day in range(2, 8)
    )
    symbol = SYMBOLS[0]
    action = Distribution(
        "cash_or_stock_distribution", first_day, record, ex_day, pay_day, listing_day,
        Decimal("0.5"), Decimal("0.2"),
    )

    class Market(VerifiedExecutionMarket):
        def __init__(self) -> None:
            self.calendar = [first_day, fill_day, record, ex_day, pay_day, listing_day]
            self.actions = lru_cache(maxsize=1)(self._read_actions)

        def bar_price(self, symbol: str, day: date, field: str) -> Decimal:
            return Decimal("20") if day < ex_day or symbol != SYMBOLS[0] else Decimal("16.25")

        def mark(self, symbol: str, day: date) -> Decimal:
            return self.bar_price(symbol, day, "close")

        def prior_volume(self, symbol: str, day: date) -> int:
            return 20000000

        def reject_reason(
            self, symbol: str, day: date, price: Decimal | None, *, buy: bool,
        ) -> str | None:
            return "execution_price_limit" if symbol == SYMBOLS[1] else None

        def factor(self, symbol: str, day: date) -> Decimal:
            return Decimal(1) if day < ex_day or symbol != SYMBOLS[0] else Decimal("1.23")

        def _read_actions(self, symbol: str) -> dict[date, tuple[Distribution, ...]]:
            return {record: (action,)} if symbol == SYMBOLS[0] else {}

    manifest = replace(
        _manifest(manifest_factory),
        parameters={
            "decision_schedule": {"kind": "quarterly"},
            "execution_price_mode": "verified_raw",
            "raw_execution_inputs": {
                role: {"release_id": role, "checksum": "a" * 64}
                for role in ("raw_bars", "daily_constraints", "corporate_actions")
            },
        },
    )
    adapter = PortfolioPipelineAdapter(
        strategy_kind=manifest.strategy_kind,
        decision_inputs=[_input(covariance=_covariance()), _input(day=6, covariance=_covariance())],
        verified_market=Market(),
    )
    decision, second = await _collect_decisions(adapter, manifest)
    curve = adapter.verified_equity_curve
    fill = next(item for item in decision.fills if item.symbol == symbol)
    assert fill.price == 20
    assert all(item.symbol != SYMBOLS[1] for item in decision.fills)
    assert any(item.reject_reason == "execution_price_limit" for item in decision.orders)
    shares = fill.quantity / 5
    assert curve[3].corporate_action_receivable == fill.quantity / 2 + shares * Decimal("16.25")
    assert curve[4].cash == decision.ledger.cash + fill.quantity / 2
    assert curve[4].corporate_action_receivable == shares * Decimal("16.25")
    assert curve[5].corporate_action_receivable == 0
    assert curve[3].equity == curve[4].equity
    assert curve[4].equity - curve[5].equity == (
        second.ledger.fees_paid - decision.ledger.fees_paid
        + second.ledger.tax_paid - decision.ledger.tax_paid
        + second.ledger.slippage_paid - decision.ledger.slippage_paid
    )
    assert second.ledger.corporate_action_share_credits == {symbol: shares}
    quantities: dict[tuple[str, ResearchPositionSide], Decimal] = defaultdict(Decimal)
    seen_fill_ids: set[str] = set()
    for item in (decision, second):
        ResearchRunCoordinator._validate_decision(
            item, manifest=manifest, position_quantities=quantities, seen_fill_ids=seen_fill_ids,
        )
    report = adapter.build_report(manifest, [decision, second], equity_curve=curve)
    assert report.final_cash == curve[5].cash
    from finboard_backtest.research_run.contracts import report_from_json, to_json_value

    payload = to_json_value(report)
    assert isinstance(payload, dict)
    assert report_from_json(dict(payload)) == report
    partial = adapter.build_report(manifest, [decision])
    ResearchRunCoordinator._validate_report(manifest, [decision], partial, partial=True)
    with pytest.raises(ResearchRunConflictError, match="期末现金证据"):
        ResearchRunCoordinator._validate_report(manifest, [decision], partial)
    with pytest.raises(ResearchRunConflictError, match="期末现金与账本不一致"):
        ResearchRunCoordinator._validate_report(
            manifest, [decision], replace(partial, final_cash=partial.final_cash + 1), partial=True,
        )


def test_raw_matching_gates_and_volume_use_prior_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    from finboard_backtest.research_run.raw_execution import VerifiedExecutionMarket
    from finboard_shared.types import InstrumentType

    symbol = SYMBOLS[0]
    previous, today = date(2025, 1, 2), date(2025, 1, 3)
    market = VerifiedExecutionMarket.__new__(VerifiedExecutionMarket)
    markets = {
        today: {
            "limit_status": "reported", "up_limit": 11, "down_limit": 9,
            "adj_factor": 1, "suspension_events": [],
        },
    }
    monkeypatch.setattr(market, "constraints", lambda _symbol: markets, raising=False)
    path = tmp_path / "bars.parquet"
    monkeypatch.setattr(market, "_instruments", {
        "raw_bars": {symbol: SimpleNamespace(instrument_type=InstrumentType.STOCK)},
    }, raising=False)
    monkeypatch.setattr(market, "_providers", {
        "raw_bars": SimpleNamespace(verified_artifact_path=lambda _: path),
    }, raising=False)
    market._bars = lru_cache(maxsize=1)(market._read_bars)
    pq.write_table(pa.table({
        "timestamp": [datetime(2025, 1, 3, tzinfo=UTC), datetime(2025, 1, 2, tzinfo=UTC)],
        "open": [10.0, 9.0],
        "close": [10.5, 9.5],
        "volume": [10_000_000, 10_000],
    }), path)
    assert market.bar_price(symbol, today, "open") == Decimal(10)
    assert market.bar_price(symbol, previous, "close") == Decimal("9.5")
    assert market.size_cap(symbol, today, 0.1) == 1000
    assert market.reject_reason(symbol, today, Decimal(10), buy=True) is None
    assert "execution_price_limit" in (market.reject_reason(symbol, today, Decimal(11), buy=True) or "")
    assert "execution_price_limit" in (market.reject_reason(symbol, today, Decimal(9), buy=False) or "")
    assert market.reject_reason(symbol, today, Decimal(9), buy=True) is None
    markets[today]["limit_status"] = "possible_no_limit_sentinel"
    assert "execution_limit_unverified" in (market.reject_reason(symbol, today, Decimal(10), buy=True) or "")
    markets[today]["limit_status"] = "verified_no_limit"
    assert market.reject_reason(symbol, today, Decimal(12), buy=True) is None
    markets[today]["suspension_events"] = ["S:"]
    assert "execution_suspended" in (market.reject_reason(symbol, today, Decimal(12), buy=True) or "")


@pytest.mark.asyncio
async def test_ranked_target_cap_and_unclosed_position_block_replacement(manifest_factory) -> None:
    manifest = _manifest(manifest_factory)
    policy = manifest.strategy_spec.portfolio_policy.model_copy(update={"max_positions": 1})
    spec = manifest.strategy_spec.model_copy(update={"portfolio_policy": policy})
    manifest = replace(
        manifest,
        strategy_spec=spec,
        strategy_spec_checksum=stable_checksum(spec.canonical_payload()),
        parameters={**manifest.parameters, "position_limit_policy_version": POSITION_LIMIT_POLICY_VERSION},
        portfolio_config={"overrides": {"max_risk_contribution": 1.0}},
    )
    first = replace(_input(), position_scores={"A.SH": 2.0, "B.SH": 2.0, "C.SH": 1.0})
    second = replace(
        _input(day=4, rejected=frozenset({"A.SH"})),
        position_scores={"A.SH": 1.0, "B.SH": 2.0, "C.SH": 3.0},
    )
    third = replace(_input(day=6), position_scores=second.position_scores)
    adapter = PortfolioPipelineAdapter(
        strategy_kind="ma_cross", decision_inputs=(first, second, third),
    )
    opened, blocked, switched = await _collect_decisions(adapter, manifest)
    assert [target.symbol for target in opened.targets_before_constraints] == ["A.SH"]
    assert [position.symbol for position in blocked.positions] == ["A.SH"]
    assert not blocked.fills
    assert any(
        order.symbol == "C.SH" and "max_positions" in (order.reject_reason or "")
        for order in blocked.orders
    )
    assert [position.symbol for position in switched.positions if position.quantity > 0] == ["C.SH"]
    assert [fill.action for fill in switched.fills] == [
        ResearchFillAction.CLOSE_LONG, ResearchFillAction.OPEN_LONG,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0.0, 0.2, 0.35])
async def test_target_and_fill_turnover_ceiling_on_disjoint_rankings(manifest_factory, limit) -> None:
    manifest = _manifest(manifest_factory)
    policy = manifest.strategy_spec.portfolio_policy.model_copy(update={
        "max_positions": 15,
        "target_gross_exposure": 0.85,
        "constraint_refs": (PortfolioConstraintRef(
            name=ConstraintName.TURNOVER, limit=limit, rationale="两期换手上限回归",
        ),),
    })
    spec = manifest.strategy_spec.model_copy(update={"portfolio_policy": policy})
    manifest = replace(
        manifest, initial_capital=Decimal("100000"), strategy_spec=spec,
        strategy_spec_checksum=stable_checksum(spec.canonical_payload()),
        parameters={
            **manifest.parameters,
            "position_limit_policy_version": POSITION_LIMIT_POLICY_VERSION,
            "decision_execution_policy_version": DECISION_EXECUTION_POLICY_VERSION,
            "turnover_projection_policy_version": TURNOVER_PROJECTION_POLICY_VERSION,
        },
        portfolio_config={"overrides": {"max_risk_contribution": 1.0}},
    )
    symbols = tuple(f"{value:06d}.SZ" for value in range(1, 31))

    def decision(day: int, selected: tuple[str, ...]) -> PortfolioDecisionInput:
        base = _input(day=day)
        return replace(
            base, candidates=tuple(replace(base.candidates[0], symbol=code) for code in symbols),
            features=(), signals=tuple(replace(base.signals[0], symbol=code) for code in selected),
            prices=dict.fromkeys(symbols, 10.0), execution_prices=dict.fromkeys(symbols, 10.0),
            lot_info={code: AssetLotInfo(code=code, lot_size=100) for code in symbols},
            sleeve_map=dict.fromkeys(symbols, "equity"),
        )

    adapter = PortfolioPipelineAdapter(
        strategy_kind="ma_cross",
        decision_inputs=(decision(2, symbols[:15]), decision(4, symbols[15:])),
    )
    initial, switched = await _collect_decisions(adapter, manifest)
    assert initial.fills
    outcomes = {item.constraint: item for item in switched.constraints}
    target = outcomes["turnover"]
    executed = outcomes["turnover_execution"]
    assert target.hard
    assert target.passed
    assert target.before_value is not None
    assert target.before_value > 0.35
    assert target.after_value is not None
    assert target.after_value <= limit + 1e-9
    assert executed.after_value is not None
    assert executed.after_value <= limit + 1e-9
    assert bool(switched.fills) == (limit > 0)
    retained = {item.symbol for item in switched.constraints
                if item.constraint == "turnover_retained_position"}
    if limit <= 0.2:
        assert retained
    assert retained <= set(symbols[:15])
    assert all(order.symbol not in retained or order.action is ResearchFillAction.CLOSE_LONG
               for order in switched.orders)
    quantities: dict[tuple[str, ResearchPositionSide], Decimal] = defaultdict(Decimal)
    seen_fill_ids: set[str] = set()
    for item in (initial, switched):
        ResearchRunCoordinator._validate_decision(
            item, manifest=manifest, position_quantities=quantities, seen_fill_ids=seen_fill_ids,
        )


def test_turnover_reserves_room_for_mandatory_weight_and_risk_projections() -> None:
    new_symbols = ("D.SH", "E.SH", "F.SH")
    proposed = dict.fromkeys(new_symbols, 0.2)
    build_input = PortfolioBuildInput(
        signals=tuple(Signal(code, 1.0, date(2025, 1, 1), "test") for code in new_symbols),
        method="equal_weight",
        constraints=PortfolioConstraints(
            max_weight_per_asset=0.3, max_weight_per_sleeve=1.0,
            min_cash_buffer=0.15, max_risk_contribution=0.35,
        ),
        covariance=CovarianceEstimate(
            matrix=np.diag([0.25, 0.36, 1.0, 1.0, 1.0, 1.0]),
            tickers=[*SYMBOLS, *new_symbols], shrinkage=0.0, n_observations=252,
        ),
        current_weights=dict(zip(SYMBOLS, (0.4, 0.25, 0.15), strict=True)),
        max_positions=3,
    )
    with pytest.raises(ResearchConstraintViolationError, match="turnover_hard_constraints_conflict"):
        _build_turnover_target(build_input, proposed, 0.2, reserve_budget=False)
    result = _build_turnover_target(build_input, proposed, 0.2, reserve_budget=True)
    weights = result.target_after_constraints.weights
    assert weights == pytest.approx({"A.SH": 0.3, "B.SH": 0.25, "D.SH": 0.15})
    assert _target_turnover(build_input.current_weights, weights) == pytest.approx(0.2)
    outcomes = to_research_constraint_outcomes(result)
    assert all(outcome.passed for outcome in outcomes if outcome.hard)
    assert any(outcome.constraint == "max_risk_contribution" and outcome.hard for outcome in outcomes)
    with pytest.raises(ResearchConstraintViolationError, match="turnover_hard_constraints_conflict"):
        _build_turnover_target(build_input, proposed, 0.0, reserve_budget=True)


@pytest.mark.parametrize(("quantity", "accepted"), [(100, False), (199, False), (200, True), (201, True)])
def test_star_market_order_minimum_and_increment(manifest_factory, quantity, accepted) -> None:
    manifest = _manifest(manifest_factory)
    manifest = replace(manifest, parameters={
        **manifest.parameters, "decision_execution_policy_version": DECISION_EXECUTION_POLICY_VERSION,
    })
    base = _input()
    code = "688303.SH"
    item = replace(
        base, prices={code: 10.0}, execution_prices={code: 10.0},
        lot_info={code: AssetLotInfo(code=code, lot_size=100)}, features=(),
        candidates=(replace(base.candidates[0], symbol=code),),
        signals=(replace(base.signals[0], symbol=code),),
    )
    plan = RebalancePlan(
        trades=[], total_capital=100_000, cash_before=100_000, cash_after=100_000,
        est_commission=0, est_tax=0, total_turnover=0, as_of=item.business_date,
        strategy_id=manifest.strategy_spec.strategy_id,
    )
    order = RebalanceInstruction(
        instruction_id="RR-star-boundary", symbol=code, action=ResearchFillAction.OPEN_LONG,
        target_quantity=Decimal(quantity), current_quantity=Decimal(),
        delta_quantity=Decimal(quantity), lot_size=1,
        estimated_value=Decimal(quantity * 10), reason="科创板数量边界",
    )
    orders, fills = _execute_research_plan(
        manifest=manifest, item=item, index=0, plan=plan, instructions=(order,),
        state=_PipelineState(cash=Decimal(100_000)),
        execution_model=manifest.strategy_spec.execution_model,
    )
    assert len(orders) == 1
    if accepted:
        assert fills[0].quantity == Decimal(quantity)
    else:
        assert not fills
        assert "minimum_order_quantity" in (orders[0].reject_reason or "")


@pytest.mark.parametrize("share_ratio", [Decimal(), Decimal("0.3")])
def test_raw_open_rechecks_star_exit_after_share_credit(manifest_factory, share_ratio: Decimal) -> None:
    from finboard_backtest.research_run.portfolio_pipeline import (
        _BookPosition,
        _execute_raw_open_plan,
        _RawTimeline,
    )
    from finboard_backtest.research_run.raw_execution import (
        Distribution,
        RawOpenPolicy,
        VerifiedExecutionMarket,
    )

    base = _input()
    day, first, retry = date(2025, 1, 2), date(2025, 1, 3), date(2025, 1, 6)
    code = "688303.SH"

    class MarketFixture(VerifiedExecutionMarket):
        def __init__(self) -> None:
            self.calendar = [day, first, retry]
            self.actions = lru_cache(maxsize=1)(self._read_actions)

        def _read_actions(self, symbol: str) -> dict[date, tuple[Distribution, ...]]:
            if not share_ratio:
                return {}
            return {day: (Distribution(
                "cash_or_stock_distribution", day, day, retry, None, retry, Decimal(), share_ratio,
            ),)}

        def bar_price(self, symbol: str, day: date, field: str) -> Decimal:
            return Decimal(10)

        def prior_close(self, symbol: str, day: date) -> Decimal:
            return Decimal(10)

        def mark(self, symbol: str, day: date) -> Decimal:
            return Decimal(10)

        def factor(self, symbol: str, day: date) -> Decimal:
            return Decimal(1)

        def reject_reason(
            self, symbol: str, day: date, price: Decimal | None, *, buy: bool,
        ) -> str | None:
            return None

        def size_cap(self, symbol: str, day: date, participation: float) -> int:
            return 200 if day == first else 1_000

    manifest = replace(_manifest(manifest_factory), parameters={
        "decision_execution_policy_version": DECISION_EXECUTION_POLICY_VERSION,
    })
    item = replace(
        base, execution_at=datetime(2025, 1, 3, 1, 30, tzinfo=UTC),
        prices={code: 10.0}, execution_prices={code: 10.0},
        lot_info={code: AssetLotInfo(code=code, lot_size=1)}, features=(),
        candidates=(replace(base.candidates[0], symbol=code),),
        signals=(replace(base.signals[0], symbol=code),), sleeve_map={code: "equity"},
    )
    plan = RebalancePlan(
        trades=[], total_capital=3_500, cash_before=0, cash_after=3_500,
        est_commission=0, est_tax=0, total_turnover=0, as_of=day,
        strategy_id=manifest.strategy_spec.strategy_id,
    )
    instruction = RebalanceInstruction(
        instruction_id="RR-star-raw-exit", symbol=code, action=ResearchFillAction.CLOSE_LONG,
        target_quantity=Decimal(), current_quantity=Decimal(350), delta_quantity=Decimal(-350),
        lot_size=1, estimated_value=Decimal(3_500), reason="科创板全清",
    )
    state = _PipelineState(
        cash=Decimal(), positions={code: _BookPosition(Decimal(350), Decimal(10), opened_on=day)},
    )
    orders, fills, _ = _execute_raw_open_plan(
        manifest, item, 0, plan, (instruction,), state, manifest.strategy_spec.execution_model,
        timeline=_RawTimeline(MarketFixture()), policy=RawOpenPolicy(0),
        turnover_notional_cap=None, forced_sales=frozenset(), historical_stamp_duty=False,
    )
    primary, child = orders
    assert fills[0].quantity == Decimal(200)
    assert child.raw_open is not None
    assert child.raw_open.requested_quantity == Decimal(150)
    assert child.raw_open.parent_order_id == primary.research_order_id
    if share_ratio:
        assert len(fills) == 1
        assert child.status is ResearchOrderStatus.EXPIRED
        assert "minimum_order_quantity" in (child.reject_reason or "")
        assert child.raw_open.expired_quantity == Decimal(150)
        assert child.raw_open.submitted_at is None
        assert state.positions[code].quantity == Decimal(255)
    else:
        assert [fill.quantity for fill in fills] == [Decimal(200), Decimal(150)]
        assert not state.positions[code].quantity


@pytest.mark.asyncio
async def test_formal_pipeline_generates_complete_research_lifecycle(
    manifest_factory,
) -> None:
    manifest = _manifest(manifest_factory)
    adapter = PortfolioPipelineAdapter(
        strategy_kind="ma_cross",
        decision_inputs=(
            _input(
                covariance=_covariance(),
                fill_ratios={"B.SH": 0.5},
                rejected=frozenset({"C.SH"}),
            ),
        ),
    )
    store = InMemoryResearchRunStore()
    decision = (await _collect_decisions(adapter, manifest))[0]

    record = await ResearchRunCoordinator(store).execute(manifest, adapter)

    assert record.status is ResearchRunStatus.COMPLETED, record.error_summary
    artifacts = await store.list_artifacts(manifest.run_id)
    assert len(artifacts) == 14
    risk_cap = next(
        item for item in decision.constraints if item.constraint == "max_risk_contribution"
    )
    assert risk_cap.hard is True
    assert risk_cap.passed is True
    assert risk_cap.before_value is not None
    assert risk_cap.before_value > 0.80
    assert risk_cap.after_value is not None
    assert risk_cap.after_value <= 0.40 + 1e-9

    assert {item.tier for item in decision.capital_feasibility} == {
        "100k",
        "200k",
        "500k",
    }
    assert len({item.input_checksum for item in decision.capital_feasibility}) == 1

    assert all(item.research_order_id.startswith("RR-PIPE-") for item in decision.orders)
    assert {item.status.value for item in decision.orders} == {
        ResearchOrderStatus.FILLED.value,
        ResearchOrderStatus.PARTIALLY_FILLED.value,
        ResearchOrderStatus.REJECTED.value,
    }
    assert len(decision.fills) == 2
    assert {item.symbol for item in decision.positions} == {"A.SH", "B.SH"}


@pytest.mark.asyncio
async def test_frozen_fee_policy_connects_feasibility_sizing_and_ledger(manifest_factory) -> None:
    manifest = _manifest(manifest_factory)
    manifest = replace(
        manifest,
        parameters={**manifest.parameters, "fee_policy_version": FEE_POLICY_VERSION},
    )
    first = _input(covariance=_covariance())
    lot_info = {
        "A.SH": AssetLotInfo("A.SH", commission_rate=0.001, commission_min=19, stamp_tax_rate=0.002),
        "B.SH": AssetLotInfo("B.SH", commission_rate=0.004, commission_min=13, stamp_tax_rate=0),
        "C.SH": AssetLotInfo("C.SH", commission_rate=0.002, commission_min=7, stamp_tax_rate=0.001),
    }
    second = _input(day=4, covariance=_covariance())
    adapter = PortfolioPipelineAdapter(
        strategy_kind="ma_cross",
        decision_inputs=(
            replace(first, lot_info=lot_info),
            replace(
                second,
                lot_info=lot_info,
                signals=tuple(replace(signal, score=-1, action="sell") for signal in second.signals),
            ),
        ),
    )
    baseline = await _collect_decisions(adapter, manifest)
    stressed = await _collect_decisions(
        adapter,
        replace(
            manifest,
            fee_config={"overrides": {
                "commission_rate": 0.08,
                "minimum_commission": 9500,
                "sell_tax_rate": 0.03,
                "slippage_bps": 12,
            }},
        ),
    )

    buy, sell = stressed
    assert {item.symbol for item in buy.fills} == set(lot_info)
    assert {item.symbol for item in sell.fills} == set(lot_info)
    assert all(
        stressed_tier.estimated_costs > baseline_tier.estimated_costs
        for stressed_tier, baseline_tier in zip(
            buy.capital_feasibility, baseline[0].capital_feasibility, strict=True
        )
    )
    assert sum(item.target_quantity for item in buy.rebalance_plan) < sum(
        item.target_quantity for item in baseline[0].rebalance_plan
    )
    for item in baseline[0].fills:
        terms = lot_info[item.symbol]
        assert item.commission == max(
            Decimal(str(terms.commission_min)),
            item.quantity * item.price * Decimal(str(terms.commission_rate)),
        )
    for item in (*buy.fills, *sell.fills):
        notional = item.quantity * item.price
        assert item.commission == max(Decimal("9500"), notional * Decimal("0.08"))
        assert item.slippage == notional * Decimal("0.0012")
        expected_tax = (
            notional * Decimal("0.03")
            if item.action is ResearchFillAction.CLOSE_LONG and item.symbol != "B.SH"
            else Decimal()
        )
        assert item.tax == expected_tax
    assert sell.ledger.fees_paid == sum(item.commission for item in (*buy.fills, *sell.fills))
    assert sell.ledger.tax_paid == sum(item.tax for item in sell.fills)
    assert sell.ledger.slippage_paid == sum(item.slippage for item in (*buy.fills, *sell.fills))
    assert not sell.positions
    assert sell.ledger.equity == (
        manifest.initial_capital - sell.ledger.fees_paid - sell.ledger.tax_paid
        - sell.ledger.slippage_paid
    )


@pytest.mark.asyncio
async def test_formal_pipeline_replay_is_deterministic(manifest_factory) -> None:
    manifest = _manifest(manifest_factory)
    adapter = PortfolioPipelineAdapter(
        strategy_kind="ma_cross",
        decision_inputs=(_input(covariance=_covariance()),),
    )
    store = InMemoryResearchRunStore()
    coordinator = ResearchRunCoordinator(store)
    source = await coordinator.execute(manifest, adapter)

    replay = await coordinator.replay(
        source_run_id=manifest.run_id,
        new_run_id="RR-pipeline-replay",
        idempotency_key="pipeline-replay-idempotency",
        requested_by="unit-test",
        adapter=adapter,
    )

    assert source.status is ResearchRunStatus.COMPLETED, source.error_summary
    assert replay.status is ResearchRunStatus.COMPLETED, replay.error_summary
    assert replay.result_checksum == source.result_checksum
    assert replay.manifest.input_checksum == source.manifest.input_checksum


@pytest.mark.asyncio
async def test_missing_covariance_rejects_before_research_orders(
    manifest_factory,
) -> None:
    manifest = _manifest(manifest_factory)
    store = InMemoryResearchRunStore()

    record = await ResearchRunCoordinator(store).execute(
        manifest,
        PortfolioPipelineAdapter(
            strategy_kind="ma_cross",
            decision_inputs=(_input(covariance=None),),
        ),
    )

    assert record.status is ResearchRunStatus.REJECTED
    assert record.error_code == "hard_constraint_rejected"
    assert "风险贡献硬约束缺少" in (record.error_summary or "")
    assert await store.list_artifacts(manifest.run_id) == []


@pytest.mark.asyncio
async def test_risk_exit_uses_filled_position_and_persists_state(
    manifest_factory,
) -> None:
    manifest = _manifest(manifest_factory, run_id="RR-pipeline-risk-exit")
    risk_policy = RiskExitPolicy(
        rules=(
            RiskExitRule(
                rule_type=RiskExitType.PRICE_STOP_LOSS,
                enabled=True,
                threshold=0.10,
                rationale="亏损 10% 后退出",
            ),
            RiskExitRule(
                rule_type=RiskExitType.COOLDOWN,
                enabled=True,
                days=5,
                rationale="止损后冷却五日",
            ),
        )
    )
    strategy_spec = manifest.strategy_spec.model_copy(update={"risk_exit_policy": risk_policy})
    manifest = replace(
        manifest,
        strategy_spec=strategy_spec,
        strategy_spec_checksum=stable_checksum(strategy_spec.canonical_payload()),
    )
    second_prices = {"A.SH": 8.0, "B.SH": 10.0, "C.SH": 10.0}
    adapter = PortfolioPipelineAdapter(
        strategy_kind="ma_cross",
        decision_inputs=(
            _input(covariance=_covariance()),
            _input(day=3, covariance=_covariance(), prices=second_prices),
        ),
    )
    store = InMemoryResearchRunStore()
    decisions = await _collect_decisions(adapter, manifest)

    record = await ResearchRunCoordinator(store).execute(manifest, adapter)

    assert record.status is ResearchRunStatus.COMPLETED, record.error_summary
    artifacts = await store.list_artifacts(manifest.run_id)
    assert len(artifacts) == 27
    second = decisions[1]
    assert any(
        item.rule_type == RiskExitType.PRICE_STOP_LOSS.value
        and item.symbol == "A.SH"
        and item.triggered
        for item in second.risk_exits
    )
    assert "A.SH" in second.risk_state.cooldown_until
    assert "A.SH" not in {item.symbol for item in second.targets_after_risk}
    assert any(
        item.symbol == "A.SH" and item.action is ResearchFillAction.CLOSE_LONG
        for item in second.fills
    )


@pytest.mark.asyncio
async def test_build_report_multi_period_metrics_from_curve(manifest_factory) -> None:
    """多期回放报告:指标由每日权益曲线计算,单快照路径保持旧行为。"""
    from decimal import Decimal

    from finboard_backtest.research_run import EquityPoint, ResearchExecutionMode

    manifest = replace(
        _manifest(manifest_factory),
        parameters={"decision_schedule": {"kind": "monthly"}},
    )
    adapter = PortfolioPipelineAdapter(
        strategy_kind="ma_cross",
        decision_inputs=(_input(covariance=_covariance()),),
    )
    decisions = await _collect_decisions(adapter, manifest)
    assert decisions

    # 两段日收益:+2% 与 -1%(夏普有定义),总收益约 +0.98%。
    curve = (
        EquityPoint(trade_date=date(2025, 1, 2), equity=Decimal("100000")),
        EquityPoint(trade_date=date(2025, 1, 3), equity=Decimal("102000")),
        EquityPoint(trade_date=date(2025, 1, 6), equity=Decimal("100980")),
    )
    report = adapter.build_report(manifest, decisions, equity_curve=curve)

    assert report.execution_mode is ResearchExecutionMode.MULTI_PERIOD
    assert report.equity_curve == curve
    # 总收益 = 曲线末端 / 初始资金 - 1;期末权益 = 曲线末端。
    assert report.strategy_return == pytest.approx(0.0098, abs=1e-9)
    assert report.final_equity == Decimal("100980")
    # 年化 = (1+总收益)^(252/段数) - 1;夏普 > 0(两段收益波动非零)。
    assert report.annualized_return == pytest.approx((1.0098) ** 126 - 1, rel=1e-6)
    assert report.sharpe_ratio > 0
    assert report.max_drawdown == pytest.approx(0.01, abs=1e-9)


@pytest.mark.asyncio
async def test_build_report_single_shot_keeps_legacy_fields(manifest_factory) -> None:
    """单快照路径:execution_mode=single_shot,不产出 equity_curve。"""
    from finboard_backtest.research_run import ResearchExecutionMode

    manifest = _manifest(manifest_factory)
    adapter = PortfolioPipelineAdapter(
        strategy_kind="ma_cross",
        decision_inputs=(_input(covariance=_covariance()),),
    )
    decisions = await _collect_decisions(adapter, manifest)
    report = adapter.build_report(manifest, decisions)
    assert report.execution_mode is ResearchExecutionMode.SINGLE_SHOT
    assert report.equity_curve == ()
    assert report.annualized_return == 0.0


# --------------------------------------------------------------------------- 基准收益真实计算(issue #184)


@pytest.mark.asyncio
async def test_build_report_benchmark_missing_returns_null(manifest_factory) -> None:
    """无基准曲线且无手工 override:benchmark_return/excess_return 为 None。"""
    manifest = _manifest(manifest_factory)
    adapter = PortfolioPipelineAdapter(
        strategy_kind="ma_cross",
        decision_inputs=(_input(covariance=_covariance()),),
    )
    decisions = await _collect_decisions(adapter, manifest)
    report = adapter.build_report(manifest, decisions)
    assert report.benchmark_return is None
    assert report.excess_return is None
    # 展示字段仍给出基准标的(来自验证计划 / benchmark_config)
    assert report.benchmark_symbol


@pytest.mark.asyncio
async def test_build_report_benchmark_curve_computes_real_return(
    manifest_factory,
) -> None:
    """基准曲线传入:benchmark_return 取曲线总收益,超额 = 策略 - 基准。"""
    from decimal import Decimal

    manifest = _manifest(manifest_factory)
    adapter = PortfolioPipelineAdapter(
        strategy_kind="ma_cross",
        decision_inputs=(_input(covariance=_covariance()),),
    )
    decisions = await _collect_decisions(adapter, manifest)
    bench_curve = (
        (date(2025, 1, 2), Decimal("100000")),
        (date(2025, 1, 3), Decimal("105000")),
        (date(2025, 1, 6), Decimal("110000")),
    )
    report = adapter.build_report(manifest, decisions, benchmark_curve=bench_curve)
    assert report.benchmark_return == pytest.approx(0.10, abs=1e-9)
    assert report.excess_return is not None
    assert report.excess_return == pytest.approx(
        report.strategy_return - (report.benchmark_return or 0.0), abs=1e-9
    )


@pytest.mark.asyncio
async def test_build_report_manual_benchmark_override_is_fallback(manifest_factory) -> None:
    """发布无基准行情时,手工 override.return 作为兜底(曲线优先)。"""
    from decimal import Decimal

    manifest = replace(
        _manifest(manifest_factory),
        benchmark_config={
            "symbol": "510300.SH",
            "overrides": {"return": 0.25},
        },
    )
    adapter = PortfolioPipelineAdapter(
        strategy_kind="ma_cross",
        decision_inputs=(_input(covariance=_covariance()),),
    )
    decisions = await _collect_decisions(adapter, manifest)
    # 无基准曲线 → 手工兜底生效;传入曲线时真实计算优先。
    report = adapter.build_report(manifest, decisions)
    assert report.benchmark_return == pytest.approx(0.25, abs=1e-9)
    assert report.excess_return == pytest.approx(
        report.strategy_return - 0.25, abs=1e-9
    )

    bench_curve = (
        (date(2025, 1, 2), Decimal("100000")),
        (date(2025, 1, 3), Decimal("102000")),
        (date(2025, 1, 6), Decimal("103000")),
    )
    report_real = adapter.build_report(
        manifest, decisions, benchmark_curve=bench_curve
    )
    assert report_real.benchmark_return == pytest.approx(0.03, abs=1e-9)


@pytest.mark.asyncio
async def test_benchmark_symbol_prefers_config_over_plan(manifest_factory) -> None:
    """报告的 benchmark_symbol 优先取 benchmark_config.symbol。"""
    manifest = replace(
        _manifest(manifest_factory),
        benchmark_config={"symbol": "000300.SH"},
    )
    adapter = PortfolioPipelineAdapter(
        strategy_kind="ma_cross",
        decision_inputs=(_input(covariance=_covariance()),),
    )
    decisions = await _collect_decisions(adapter, manifest)
    report = adapter.build_report(manifest, decisions)
    assert report.benchmark_symbol == "000300.SH"


@pytest.mark.asyncio
@pytest.mark.parametrize("capital", ["300000", "500000"])
@pytest.mark.parametrize("first_sale_block", [None, "execution_suspended", "execution_price_limit"])
async def test_verified_open_retries_cash_and_reprices_stamp_duty_at_fill(
    manifest_factory, capital: str, first_sale_block: str | None,
) -> None:
    from finboard_backtest.research_run.checkpoint_resume import _rebuild_order
    from finboard_backtest.research_run.contracts import to_json_value
    from finboard_backtest.research_run.raw_execution import Distribution, VerifiedExecutionMarket

    a, b, _ = SYMBOLS
    second_open, retry_open = date(2023, 8, 25), date(2023, 8, 28)

    class MarketFixture(VerifiedExecutionMarket):
        def __init__(self) -> None:
            self.calendar = [date(2023, 8, day) for day in (22, 23, 24, 25, 28, 29)]
            self.actions = lru_cache(maxsize=1)(self._read_actions)

        def _read_actions(self, symbol: str) -> dict[date, tuple[Distribution, ...]]:
            return {}

        def bar_price(self, symbol: str, day: date, field: str) -> Decimal:
            return Decimal(10)

        def prior_close(self, symbol: str, day: date) -> Decimal:
            return Decimal(10)

        def mark(self, symbol: str, day: date) -> Decimal:
            return Decimal(10)

        def factor(self, symbol: str, day: date) -> Decimal:
            return Decimal(1)

        def prior_volume(self, symbol: str, day: date) -> int:
            # 20,000 元可以在 8 月 25 日成交。余量在税率切换后的首日撮合。
            return 20_000 if symbol == a and day == second_open else 2_000_000

        def reject_reason(
            self, symbol: str, day: date, price: Decimal | None, *, buy: bool,
        ) -> str | None:
            return first_sale_block if (symbol, day, buy) == (a, second_open, False) else None

    base = _manifest(manifest_factory)
    portfolio = base.strategy_spec.portfolio_policy.model_copy(update={
        "max_positions": 2, "target_gross_exposure": 0.9, "max_target_weight": 1.0,
        "rebalance_threshold": 0.0,
    })
    execution = base.strategy_spec.execution_model.model_copy(update={
        "commission_rate": 0.0, "minimum_commission": 0.0, "slippage_bps": 0.0,
        "max_volume_participation": 0.1,
    })
    spec = base.strategy_spec.model_copy(update={
        "portfolio_policy": portfolio, "execution_model": execution,
    })
    fee = {"stamp_duty_schedule": "cn_stock_stamp_duty_v1", "commission_rate": 0.0,
           "minimum_commission": 0.0, "slippage_bps": 0.0}
    manifest = replace(
        base, initial_capital=Decimal(capital), strategy_spec=spec,
        strategy_spec_checksum=stable_checksum(spec.canonical_payload()),
        fee_config={"overrides": fee, "stamp_duty_schedule": freeze_stamp_duty_schedule(fee)},
        portfolio_config={"overrides": {"max_weight_per_asset": 1.0,
                                        "max_weight_per_sleeve": 1.0, "max_risk_contribution": 1.0}},
        parameters={
            "decision_schedule": {"kind": "custom", "dates": ["2023-08-22", "2023-08-24"]},
            "fee_policy_version": FEE_POLICY_VERSION,
            "execution_price_mode": "verified_raw",
            "raw_open_policy": {"version": "settled_open_retry_v1"},
            "position_limit_policy_version": POSITION_LIMIT_POLICY_VERSION,
            "raw_open_calendar": [day.isoformat() for day in MarketFixture().calendar],
            "raw_execution_inputs": {
                role: {"release_id": role, "checksum": "b" * 64}
                for role in ("raw_bars", "daily_constraints", "corporate_actions")
            },
        },
    )

    def rotation(day: int, symbol: str) -> PortfolioDecisionInput:
        item = _input(covariance=_covariance())
        cutoff = datetime(2023, 8, day, 10, tzinfo=UTC)
        return replace(
            item, business_date=cutoff.date(), decision_at=cutoff, execution_at=cutoff + timedelta(days=1),
            features=tuple(replace(feature, available_at=cutoff) for feature in item.features),
            signals=tuple(signal for signal in item.signals if signal.symbol == symbol),
            fee_instruments=dict.fromkeys(SYMBOLS, (Market.A_SHARE, InstrumentType.STOCK)),
        )

    adapter = PortfolioPipelineAdapter(
        strategy_kind=manifest.strategy_kind, verified_market=MarketFixture(),
        decision_inputs=(rotation(22, a), rotation(24, b)),
    )
    first, second = await _collect_decisions(adapter, manifest)
    sales = [fill for fill in second.fills if fill.action is ResearchFillAction.CLOSE_LONG]
    if first_sale_block is None:
        assert [fill.filled_at.date() for fill in sales] == [second_open, retry_open]
        assert sales[0].quantity == Decimal("2000")
        assert sales[0].tax == Decimal("20")
    else:
        assert [fill.filled_at.date() for fill in sales] == [retry_open]
        assert any(first_sale_block in (order.reject_reason or "") for order in second.orders)
    assert sales[-1].tax == sales[-1].quantity * sales[-1].price * Decimal("0.0005")
    buys = [fill for fill in second.fills if fill.action is ResearchFillAction.OPEN_LONG]
    assert {fill.filled_at.date() for fill in buys} == (
        {second_open, retry_open} if first_sale_block is None else {second_open}
    )
    before_trading = first.ledger.cash
    assert sum(fill.quantity * fill.price for fill in buys if fill.filled_at.date() == second_open) <= before_trading
    assert second.ledger.tax_paid == sum(fill.tax for fill in sales)
    assert second.ledger.cash == (
        before_trading + sum(fill.quantity * fill.price - fill.tax for fill in sales)
        - sum(fill.quantity * fill.price for fill in buys)
    )
    for order in second.orders:
        assert _rebuild_order(to_json_value(order), "order") == order
    assert any(order.raw_open is not None and order.raw_open.parent_order_id for order in second.orders)
    quantities: dict[tuple[str, ResearchPositionSide], Decimal] = defaultdict(Decimal)
    seen: set[str] = set()
    for decision in (first, second):
        ResearchRunCoordinator._validate_decision(
            decision, manifest=manifest, position_quantities=quantities, seen_fill_ids=seen,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("capital", ["300000", "500000"])
async def test_raw_rank_buffer_uses_partial_fills_and_preserves_hard_execution_guards(
    manifest_factory, capital: str,
) -> None:
    from finboard_backtest.research_run.raw_execution import Distribution, VerifiedExecutionMarket

    class MarketFixture(VerifiedExecutionMarket):
        def __init__(self) -> None:
            self.calendar = [date(2025, 1, day) for day in range(2, 10)]
            self.actions = lru_cache(maxsize=1)(self._read_actions)

        def _read_actions(self, symbol: str) -> dict[date, tuple[Distribution, ...]]:
            return {}

        def bar_price(self, symbol: str, day: date, field: str) -> Decimal:
            return Decimal(10)

        def mark(self, symbol: str, day: date) -> Decimal:
            return Decimal(10)

        def factor(self, symbol: str, day: date) -> Decimal:
            return Decimal(1)

        def prior_volume(self, symbol: str, day: date) -> int:
            return 2_000_000

        def size_cap(self, symbol: str, day: date, participation: float) -> int:
            return 2_000_000

        def reject_reason(
            self, symbol: str, day: date, price: Decimal | None, *, buy: bool,
        ) -> str | None:
            if day == self.calendar[1] and symbol == SYMBOLS[1]:
                return "execution_suspended"
            if day == self.calendar[5] and symbol == SYMBOLS[0] and not buy:
                return "execution_price_limit"
            return None

    base = _manifest(manifest_factory)
    policy = base.strategy_spec.portfolio_policy.model_copy(update={
        "max_positions": 2, "rebalance_threshold": 0.0,
        "constraint_refs": (PortfolioConstraintRef(name=ConstraintName.TURNOVER, limit=0.35, rationale="test"),),
    })
    rule = SignalRule(rule_id="buy", feature_id="close", comparator=SignalComparator.RANK_TOP,
                      action=SignalAction.BUY, threshold=0.01, rationale="test")
    spec = base.strategy_spec.model_copy(update={"portfolio_policy": policy, "signal_rules": SignalRules(rules=(rule,))})
    manifest = replace(
        base, initial_capital=Decimal(capital), strategy_spec=spec, strategy_spec_checksum=stable_checksum(spec.canonical_payload()),
        parameters={
            "decision_schedule": {"kind": "quarterly"},
            "execution_price_mode": "verified_raw",
            "position_limit_policy_version": POSITION_LIMIT_POLICY_VERSION,
            "turnover_projection_policy_version": TURNOVER_PROJECTION_POLICY_VERSION,
            "raw_execution_inputs": {
                role: {"release_id": role, "checksum": "a" * 64}
                for role in ("raw_bars", "daily_constraints", "corporate_actions")
            },
        },
        portfolio_config={"overrides": {
            **base.portfolio_config["overrides"],
            "max_risk_contribution": 1.0,
            "rank_buffer": {"version": "actual_holdings_v1", "entry_rank": 2, "exit_rank": 3},
        }},
    )
    a, b, c = SYMBOLS
    inputs = [
        _ranked(_input(covariance=_covariance(), fill_ratios={a: 0.5}), spec, rule, {a: 3, b: 2, c: 1}),
        _ranked(_input(day=4, covariance=_covariance()), spec, rule, {c: 3, b: 2, a: 1}),
        _ranked(_input(day=6, covariance=_covariance()), spec, rule, {b: 3, c: 2}),
    ]
    adapter = PortfolioPipelineAdapter(
        strategy_kind=manifest.strategy_kind, decision_inputs=inputs, verified_market=MarketFixture(),
    )
    first, second, third = await _collect_decisions(adapter, manifest)
    assert any(order.symbol == b and order.reject_reason == "execution_suspended" for order in first.orders)
    first_order = next(order for order in first.orders if order.symbol == a)
    first_fill = next(fill for fill in first.fills if fill.symbol == a)
    assert 0 < first_fill.quantity < first_order.quantity
    assert {row.symbol for row in first.positions if row.quantity > 0} == {a}
    assert {row.symbol for row in second.signals if row.action == "buy"} == {a, c}
    assert any(row.symbol == a and "实际持仓保留" in row.rationale for row in second.signals)
    assert {row.symbol for row in third.signals if row.action == "buy"} == {b, c}
    assert all(fill.symbol != a for fill in third.fills)
    assert any(row.symbol == a and row.quantity > 0 for row in third.positions)
    seen: set[str] = set()
    quantities: dict[tuple[str, ResearchPositionSide], Decimal] = defaultdict(Decimal)
    for decision in (first, second, third):
        ResearchRunCoordinator._validate_decision(
            decision, manifest=manifest, position_quantities=quantities, seen_fill_ids=seen,
        )
    assert len(seen) == sum(len(decision.fills) for decision in (first, second, third))


def _ranked(
    item: PortfolioDecisionInput, spec: ResearchStrategySpec, rule: SignalRule, scores: dict[str, float],
) -> PortfolioDecisionInput:
    def resolve(eligible: Mapping[str, str]) -> tuple[NormalizedSignal, ...]:
        return evaluate_signal_rules(
            spec, node_finals={"close": scores}, node_series={}, included_symbols=frozenset(scores),
            factor_snapshot_id=None, rank_buy=(rule, eligible),
        )

    return replace(item, position_scores=scores, rank_signal_resolver=resolve)


@pytest.mark.parametrize(("policy", "top_buy"), [
    (SignalConflictPolicy.HIGHEST_PRIORITY, True),
    (SignalConflictPolicy.NEUTRALIZE, False),
])
def test_rank_buffer_applies_signal_conflict_policy_to_actual_eligibility(
    manifest_factory, policy: SignalConflictPolicy, top_buy: bool,
) -> None:
    a, b, c = SYMBOLS
    buy = SignalRule(
        rule_id="buy", feature_id="close", comparator=SignalComparator.RANK_TOP,
        action=SignalAction.BUY, threshold=0.8, priority=100, rationale="test",
    )
    sell = SignalRule(
        rule_id="sell", feature_id="close", comparator=SignalComparator.GREATER_THAN,
        action=SignalAction.SELL, threshold=2.5, priority=50, rationale="test",
    )
    spec = _manifest(manifest_factory).strategy_spec.model_copy(
        update={"signal_rules": SignalRules(rules=(buy, sell), conflict_policy=policy)},
    )
    item = _ranked(_input(covariance=_covariance()), spec, buy, {a: 4, b: 2, c: 3})
    buffer = RankBuffer(version="actual_holdings_v1", entry_rank=1, exit_rank=3)

    signals = _rank_buffer_signals(item, frozenset({b}), buffer, max_positions=2)
    assert {(signal.symbol, signal.action) for signal in signals} == (
        {(b, "buy"), (c, "sell")} | ({(a, "buy")} if top_buy else set())
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("fill_day", "expect_rate"), [
    (date(2023, 8, 25), Decimal("0.001")),
    (date(2023, 8, 28), Decimal("0.0005")),
])
async def test_frozen_stamp_duty_uses_fill_date_and_asset_type(
    manifest_factory, fill_day: date, expect_rate: Decimal,
) -> None:
    from finboard_backtest.research_run.contracts import report_from_json, to_json_value

    base = _manifest(manifest_factory)
    fee = {
        "stamp_duty_schedule": "cn_stock_stamp_duty_v1",
        "commission_rate": 0, "minimum_commission": 0, "slippage_bps": 0,
    }
    spec = base.strategy_spec.model_copy(update={"portfolio_policy": base.strategy_spec.portfolio_policy.model_copy(
        update={"target_gross_exposure": 0.603, "target_net_exposure": 0.603},
    )})
    manifest = replace(
        base, strategy_spec=spec, strategy_spec_checksum=stable_checksum(spec.canonical_payload()),
        initial_capital=Decimal(100000), parameters={"fee_policy_version": FEE_POLICY_VERSION},
        fee_config={"overrides": fee, "stamp_duty_schedule": freeze_stamp_duty_schedule(fee)},
        portfolio_config={"overrides": {
            **base.portfolio_config["overrides"], "max_risk_contribution": 1.0,
            "allocation_method": "equal_weight",
        }},
    )
    a, b, c = SYMBOLS
    fee_instruments = {
        a: (Market.A_SHARE, InstrumentType.STOCK), b: (Market.A_SHARE, InstrumentType.ETF),
        c: (Market.A_SHARE, InstrumentType.STOCK),
    }

    def dated(day: date, source: PortfolioDecisionInput) -> PortfolioDecisionInput:
        decision_at = datetime.combine(day - timedelta(days=1), datetime.min.time(), UTC)
        return replace(
            source, business_date=decision_at.date(), decision_at=decision_at,
            execution_at=datetime.combine(day, datetime.min.time(), UTC), fee_instruments=fee_instruments,
            features=tuple(replace(row, available_at=decision_at) for row in source.features),
        )

    original = _input(prices=dict.fromkeys(SYMBOLS, 10.0), covariance=_covariance())
    reversed_signals = tuple(replace(signal, score=-1.0, action="sell") for signal in original.signals)
    adapter = PortfolioPipelineAdapter(strategy_kind=manifest.strategy_kind, decision_inputs=[
        dated(fill_day - timedelta(days=2), original),
        dated(fill_day, replace(original, signals=reversed_signals)),
    ])
    first, second = await _collect_decisions(adapter, manifest)
    assert all(fill.tax == 0 for fill in first.fills)
    assert {fill.symbol for fill in second.fills} == set(SYMBOLS)
    for fill in second.fills:
        notional = fill.price * fill.quantity
        assert notional == Decimal(20000)
        assert fill.tax == (Decimal(0) if fill.symbol == b else notional * expect_rate)
    assert second.ledger.tax_paid == sum(fill.tax for fill in second.fills)
    report = adapter.build_report(manifest, [first, second])
    assert report.tax_paid == second.ledger.tax_paid
    assert report.stamp_duty_schedule == manifest.fee_config["stamp_duty_schedule"]
    payload = to_json_value(report)
    assert isinstance(payload, dict)
    assert report_from_json(dict(payload)) == report
