"""用真实月份合约、点时日表和交易所结算驱动正式期货研究。"""

from __future__ import annotations

import asyncio
from bisect import bisect_left
from collections import defaultdict
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from itertools import pairwise
from zoneinfo import ZoneInfo

from finboard_backtest.futures_tsmom.config import FuturesTsmomConfig
from finboard_backtest.futures_tsmom.signals import past_return, realized_volatility
from finboard_backtest.strategy_spec.contracts import (
    ConstraintName,
    FeatureOperator,
    ResearchStrategySpec,
    RiskExitType,
    SignalAction,
    SignalComparator,
)
from finboard_data.futures_inputs import FuturesExecutionDaily, FuturesTradingStatus
from finboard_data.releases import FrozenReleaseProvider

from .config_overrides import research_fee_multiplier, section_overrides
from .contracts import (
    CapitalTierOutcome,
    ConstraintOutcome,
    DecisionBundle,
    DecisionLedgerView,
    EquityPoint,
    FeatureValue,
    NormalizedSignal,
    ResearchConstraintViolationError,
    ResearchExecutionMode,
    ResearchPipelineEvidence,
    ResearchRiskState,
    ResearchRunManifest,
    ResearchRunReport,
    RiskExitOutcome,
    TargetPosition,
    UniverseCandidate,
    pipeline_output_checksum,
    resolve_decision_schedule,
    stable_checksum,
)
from .frozen_loader import ReleaseProviderFactory
from .futures_ledger import (
    ZERO,
    FuturesLedger,
    FuturesLimits,
    contract_product,
    match_next_open,
    money,
    plan_orders,
    settlement_exit_date,
    signed_position_side,
)
from .futures_policy import (
    FUTURES_INPUT_KEY,
    FUTURES_PIPELINE_VERSION,
    FuturesReleaseBinding,
    bind_futures_release,
    futures_spec_error,
)
from .portfolio_pipeline import _curve_metrics
from .signal_engine import (
    _bars_release_ref,
    _derive_decision_dates,
    _load_benchmark_curve,
)
from .window import research_window

_SHANGHAI = ZoneInfo("Asia/Shanghai")
# 与独立 TSMOM 使用同样的波动率下限、风险目标和提前换月天数。
_TSMOM_POLICY = FuturesTsmomConfig()


@dataclass(slots=True)
class _ProductHistory:
    prices: list[float] = field(default_factory=list)
    amounts: dict[str, list[Decimal]] = field(default_factory=dict)
    previous: dict[str, FuturesExecutionDaily] = field(default_factory=dict)

    def update_amounts(self, rows: Mapping[str, FuturesExecutionDaily]) -> None:
        for symbol, row in rows.items():
            amounts = self.amounts.setdefault(symbol, [])
            amounts.append(row.amount)
            if len(amounts) > 20:
                del amounts[0]

    def observe(self, active: FuturesExecutionDaily | None) -> None:
        if active is None or active.close is None:
            self.prices.clear()
            return
        previous = self.previous.get(active.symbol)
        if previous is None or previous.close is None or not self.prices:
            self.prices = [1.0]
        else:
            # 换月时仍使用新月合约自身的前后两日价格, 不把跨月价差算成动量。
            self.prices.append(self.prices[-1] * float(active.close / previous.close))


def _limits(spec: ResearchStrategySpec) -> FuturesLimits:
    policy = spec.portfolio_policy
    values = {item.name: Decimal(str(item.limit)) for item in policy.constraint_refs}
    return FuturesLimits(
        gross=Decimal(str(policy.target_gross_exposure)),
        per_contract=Decimal(str(policy.max_target_weight)),
        per_exchange=values[ConstraintName.ASSET_CLASS_CAP],
        margin=min(Decimal(1) - Decimal(str(policy.cash_buffer)), values[ConstraintName.MARGIN]),
        participation=min(
            values[ConstraintName.LIQUIDITY],
            Decimal(str(spec.execution_model.max_volume_participation)),
        ),
    )


def _target_positions(weights: Mapping[str, Decimal]) -> tuple[TargetPosition, ...]:
    return tuple(
        TargetPosition(symbol, float(weight), signed_position_side(1 if weight > 0 else -1))
        for symbol, weight in sorted(weights.items())
        if weight
    )


def _scale(weights: dict[str, Decimal], limit: Decimal) -> None:
    gross = sum((abs(value) for value in weights.values()), ZERO)
    if gross > limit:
        for symbol in weights:
            weights[symbol] = weights[symbol] * limit / gross


def _weight_projection(
    weights: Mapping[str, Decimal],
    rows: Mapping[str, FuturesExecutionDaily],
    spec: ResearchStrategySpec,
    limits: FuturesLimits,
) -> tuple[dict[str, Decimal], tuple[ConstraintOutcome, ...]]:
    policy = spec.portfolio_policy
    target_net = Decimal(str(policy.target_net_exposure))
    signed: list[dict[str, Decimal]] = [{}, {}]
    for symbol in sorted(weights, key=lambda code: (-abs(weights[code]), code))[
        : policy.max_positions
    ]:
        raw = weights[symbol]
        qty = min(abs(raw), limits.per_contract)
        signed[0 if raw > 0 else 1][symbol] = qty if raw > 0 else -qty
    _scale(signed[0], (limits.gross + target_net) / 2)
    _scale(signed[1], (limits.gross - target_net) / 2)
    by_exchange: dict[str, dict[str, Decimal]] = defaultdict(dict)
    for side in signed:
        for symbol, value in side.items():
            by_exchange[contract_product(symbol)[1]][symbol] = value
    for group in by_exchange.values():
        _scale(group, limits.per_exchange)
    result = {symbol: value for group in by_exchange.values() for symbol, value in group.items()}
    margin = sum((abs(value) * rows[symbol].margin_rate for symbol, value in result.items()), ZERO)
    if margin > limits.margin:
        result = {symbol: value * limits.margin / margin for symbol, value in result.items()}
    result = {
        symbol: value
        for symbol, value in result.items()
        if value and abs(value) >= Decimal(str(policy.min_target_weight))
    }
    projected_gross = sum((abs(value) for value in result.values()), ZERO)
    return result, (
        ConstraintOutcome(
            "futures_gross_leverage",
            True,
            float(sum(map(abs, weights.values()))),
            float(projected_gross),
            float(limits.gross),
            "双边名义敞口分别受预算约束",
        ),
        ConstraintOutcome(
            "futures_exchange_cap",
            True,
            None,
            None,
            float(limits.per_exchange),
            "各交易所按总名义敞口限制集中度",
        ),
        ConstraintOutcome(
            "futures_margin",
            True,
            float(margin),
            float(sum((abs(w) * rows[s].margin_rate for s, w in result.items()), ZERO)),
            float(limits.margin),
            "按冻结的逐合约保证金比例预检",
        ),
        ConstraintOutcome(
            "futures_open_participation",
            True,
            None,
            None,
            float(limits.participation),
            "开盘估算引用上一可见交易日成交量",
        ),
    )


def _size(
    weights: Mapping[str, Decimal],
    rows: Mapping[str, FuturesExecutionDaily],
    cash: Decimal,
    limits: FuturesLimits,
    multiplier: Decimal,
    tier: str,
    checksum: str,
) -> tuple[dict[str, int], CapitalTierOutcome]:
    desired: dict[str, int] = {}
    unfillable: list[str] = []
    margin = fees = tracking = pressure = ZERO
    for symbol, weight in sorted(weights.items()):
        row = rows[symbol]
        lot_value = row.settlement_price * row.multiplier
        requested = int(cash * abs(weight) / lot_value)
        capacity = int(row.volume * limits.participation)
        lots = min(requested, capacity)
        if not requested or lots < requested:
            unfillable.append(symbol)
        desired[symbol] = lots if weight > ZERO else -lots
        margin += money(lots * lot_value * row.margin_rate)
        fees += money(lots * (lot_value * row.open_fee_rate + row.open_fee_per_lot) * multiplier)
        tracking += abs(abs(weight) - lots * lot_value / cash)
        if capacity:
            pressure = max(pressure, Decimal(requested) / capacity)
    affordable = margin + fees <= cash and margin <= cash * limits.margin + Decimal("0.01")
    reasons = []
    if unfillable:
        reasons.append("部分目标不足一手或超出滞后容量")
    if not affordable:
        reasons.append("保证金与费用超过资金约束")
    if not reasons:
        reasons.append("整手、滞后容量及预计占款已核对")
    return (desired if affordable else {}), CapitalTierOutcome(
        tier,
        cash,
        not unfillable and affordable,
        float(margin / cash),
        float(tracking),
        tuple(unfillable),
        float(pressure),
        margin,
        fees,
        tuple(reasons),
        checksum,
    )


def _feature_values(
    spec: ResearchStrategySpec, prices: Sequence[float], actual_close: Decimal
) -> dict[str, float | None]:
    by_id = {node.node_id: node for node in spec.feature_graph.nodes}
    values: dict[str, float | None] = {}

    def evaluate(node_id: str) -> float | None:
        if node_id in values:
            return values[node_id]
        node = by_id[node_id]
        value: float | None
        if node.operator is FeatureOperator.IDENTITY:
            value = float(actual_close)
        elif node.operator is FeatureOperator.RETURN:
            assert node.window is not None
            value = past_return(prices, node.window) if len(prices) > node.window else None
        else:
            inputs = [evaluate(key) for key in node.inputs]
            value = (
                None
                if any(item is None for item in inputs)
                else sum(
                    (item or 0.0) * weight
                    for item, weight in zip(inputs, node.weights, strict=True)
                )
            )
        values[node_id] = value
        return value

    for node in spec.feature_graph.nodes:
        evaluate(node.node_id)
    return values


def _as_signal(
    spec: ResearchStrategySpec,
    symbol: str,
    values: Mapping[str, float | None],
) -> NormalizedSignal | None:
    for rule in spec.signal_rules.rules:
        score = values[rule.feature_id]
        if (
            score is None
            or rule.threshold is None
            or rule.action not in spec.portfolio_policy.investable_actions
        ):
            continue
        if (rule.comparator is SignalComparator.GREATER_THAN and score > rule.threshold) or (
            rule.comparator is SignalComparator.LESS_THAN and score < rule.threshold
        ):
            return NormalizedSignal(
                symbol, score, rule.action.value, rule.rule_id, rationale=rule.rationale
            )
    return None


class FuturesResearchAdapter:
    strategy_kind = "futures_tsmom"

    def __init__(self, release_provider_factory: ReleaseProviderFactory) -> None:
        self._factory = release_provider_factory
        self._valuation_dates: dict[date, date] = {}
        self._benchmark_curve: tuple[tuple[date, Decimal], ...] = ()

    def validate_manifest(self, manifest: ResearchRunManifest) -> None:
        self._validated_binding(manifest)

    def _validated_binding(self, manifest: ResearchRunManifest) -> FuturesReleaseBinding:
        raw = manifest.parameters.get(FUTURES_INPUT_KEY)
        if manifest.strategy_kind != self.strategy_kind or not isinstance(raw, dict):
            raise ValueError("缺少正式期货执行发布绑定")
        error = futures_spec_error(
            manifest.strategy_spec,
            manifest.parameters,
            portfolio_overrides=section_overrides(manifest.portfolio_config),
            risk_overrides=section_overrides(manifest.risk_config),
            fee_overrides=section_overrides(manifest.fee_config),
        )
        if error:
            raise ValueError(error)
        bars_ref = _bars_release_ref(manifest, self._factory)
        releases = []
        for ref in manifest.dataset_releases:
            provider = self._factory(ref.artifact_id)
            release = provider.release
            if ref.checksum != release.release_checksum or not provider.verify_files:
                raise ValueError(f"冻结发布校验失败: {ref.artifact_id}")
            releases.append(release)
        scope = manifest.data_scope or {}
        symbols = scope.get("execution_symbols", [])
        if not isinstance(symbols, list) or any(not isinstance(item, str) for item in symbols):
            raise ValueError("冻结期货 DataScope 合约解析无效")
        bound = bind_futures_release(
            manifest.strategy_spec,
            releases,
            self._factory(bars_ref.artifact_id).release,
            manifest.parameters,
            scope_symbols=[str(item) for item in symbols],
        )
        if raw != bound:
            raise ValueError("期货发布或具体合约清单与冻结绑定不一致")
        return bound

    async def _daily_rows(
        self,
        contracts: Sequence[str],
        provider: FrozenReleaseProvider,
        start: date,
        end: date,
    ) -> dict[date, dict[str, FuturesExecutionDaily]]:
        all_rows: dict[date, dict[str, FuturesExecutionDaily]] = defaultdict(dict)
        for symbol in contracts:
            member = provider.release.instrument(symbol)
            if member.start_date > end or member.end_date < start:
                continue
            rows = await provider.fetch_futures_execution_daily(symbol, start, end)
            if not rows:
                raise ResearchConstraintViolationError(f"futures_daily_coverage_missing: {symbol}")
            last = None
            for row in rows:
                if last is not None and (
                    row.previous_settlement_price != last.settlement_price
                    or row.multiplier != last.multiplier
                    or row.available_at < last.available_at
                ):
                    raise ResearchConstraintViolationError(
                        f"futures_daily_rule_or_settlement_chain_changed: {symbol} {row.trade_date}"
                    )
                all_rows[row.trade_date][symbol] = row
                last = row
            await asyncio.sleep(0)
        days = sorted(all_rows)
        for symbol in contracts:
            member = provider.release.instrument(symbol)
            missing = [
                day
                for day in days
                if member.start_date <= day <= member.end_date and symbol not in all_rows[day]
            ]
            if missing:
                raise ResearchConstraintViolationError(
                    f"futures_daily_missing_trading_day: {symbol} {missing[0]}"
                )
        return all_rows

    async def decisions(self, manifest: ResearchRunManifest) -> AsyncIterator[DecisionBundle]:
        binding = self._validated_binding(manifest)
        self._valuation_dates.clear()
        spec = manifest.strategy_spec
        release_id = binding["release_id"]
        provider = self._factory(release_id)
        window = research_window(manifest.parameters)
        start = window["warmup_start"] if window else provider.release.start_date
        end = window["valuation_end"] if window else provider.release.end_date
        days_by_symbol = await self._daily_rows(binding["contracts"], provider, start, end)
        days = sorted(days_by_symbol)
        schedule = resolve_decision_schedule(manifest.parameters)
        assert schedule is not None
        decision_start = window["decision_start"] if window else start
        decision_end = window["decision_end"] if window else end
        scheduled = {
            day
            for day in _derive_decision_dates(days, schedule)
            if decision_start <= day <= decision_end
        }
        if not scheduled:
            raise ResearchConstraintViolationError(
                "futures_decision_window_has_no_executable_session"
            )
        self._benchmark_curve = await _load_benchmark_curve(manifest, self._factory)
        ledger = FuturesLedger(manifest.initial_capital)
        high_water = manifest.initial_capital
        groups: dict[tuple[str, str], list[str]] = defaultdict(list)
        for symbol in binding["contracts"]:
            groups[contract_product(symbol)].append(symbol)
        histories = {key: _ProductHistory() for key in groups}
        options = section_overrides(manifest.fee_config)
        fee_multiplier = Decimal(
            str(research_fee_multiplier(manifest.fee_config.get("cost_multiplier", 1)))
        )
        slippage = Decimal(str(options.get("slippage_bps", spec.execution_model.slippage_bps)))
        limits = _limits(spec)
        rule = next(
            (
                r
                for r in spec.risk_exit_policy.rules
                if r.enabled and r.rule_type is RiskExitType.PORTFOLIO_DRAWDOWN_DERISK
            ),
            None,
        )
        cutoff = min(scheduled)

        for index, (day, next_day) in enumerate(pairwise(days)):
            rows = days_by_symbol[day]
            decision_at = max(row.available_at for row in rows.values()).astimezone(_SHANGHAI)
            candidates: list[UniverseCandidate] = []
            features: list[FeatureValue] = []
            signals: list[NormalizedSignal] = []
            weights: dict[str, Decimal] = {}
            for product, symbols in groups.items():
                history = histories[product]
                group = {symbol: rows[symbol] for symbol in symbols if symbol in rows}
                history.update_amounts(group)
                eligible = {
                    symbol: row
                    for symbol, row in group.items()
                    if self._eligible(
                        spec,
                        row,
                        provider,
                        days,
                        index,
                        history.amounts[symbol],
                    )
                }
                active = min(
                    eligible.values(),
                    key=lambda row: (settlement_exit_date(row), row.symbol),
                    default=None,
                )
                history.observe(active)
                history.previous = group
                if active is not None and active.close is not None:
                    values = _feature_values(spec, history.prices, active.close)
                    signal = _as_signal(spec, active.symbol, values)
                    if signal is not None:
                        signals.append(signal)
                        vol = max(
                            realized_volatility(history.prices, _TSMOM_POLICY.vol_lookback),
                            _TSMOM_POLICY.vol_floor,
                        )
                        direction = 1 if signal.action == SignalAction.BUY.value else -1
                        weights[active.symbol] = Decimal(
                            str(direction * _TSMOM_POLICY.vol_target / vol)
                        )
                    features.extend(
                        FeatureValue(active.symbol, key, value, (release_id,), decision_at)
                        for key, value in sorted(values.items())
                    )
                for symbol in symbols:
                    chosen = active is not None and active.symbol == symbol
                    reason = (
                        "满足点时规则的最近可交易月份"
                        if chosen
                        else "同品种保留更近的可交易月份"
                        if symbol in eligible
                        else "按挂牌、流动性、状态或交割边界排除"
                    )
                    candidates.append(
                        UniverseCandidate(symbol, chosen, (reason,), "derivative", "future")
                    )

            selected = {
                item.symbol
                for item in sorted(
                    signals,
                    key=lambda item: (-abs(item.score), item.symbol),
                )[: spec.universe.selection_limit]
            }
            weights = {code: weight for code, weight in weights.items() if code in selected}
            if day < cutoff:
                continue
            # 先用当前日已结算权益决定仓位, 再按下一交易日开盘执行, 最后结算下一日。
            high_water = max(high_water, ledger.cash)
            drawdown = 1 - float(ledger.cash / high_water)
            projected, constraints = _weight_projection(weights, rows, spec, limits)
            risk_weights = projected.copy()
            triggered = (
                rule is not None and rule.threshold is not None and drawdown >= rule.threshold
            )
            risk_limit = limits.gross
            if triggered and rule is not None:
                risk_limit = min(risk_limit, Decimal(str(rule.target_gross_exposure)))
                _scale(risk_weights, risk_limit)
            risk_exits = (
                ()
                if rule is None
                else (
                    RiskExitOutcome(
                        rule.rule_type.value,
                        None,
                        triggered,
                        drawdown,
                        rule.threshold,
                        float(sum(map(abs, projected.values()))),
                        float(sum(map(abs, risk_weights.values()))),
                        rule.rationale,
                    ),
                )
            )
            key = stable_checksum((manifest.input_checksum, day))[:24]
            evidence = stable_checksum(
                (manifest.input_checksum, day, rows, risk_weights, ledger.cash)
            )
            tiers = tuple(
                _size(risk_weights, rows, Decimal(capital), limits, fee_multiplier, tier, evidence)[
                    1
                ]
                for tier, capital in (("100k", 100000), ("200k", 200000), ("500k", 500000))
            )
            expiring = any(
                code in rows
                and bisect_left(days, settlement_exit_date(rows[code])) - index
                <= _TSMOM_POLICY.roll_days_before_expiry
                for code in ledger.positions
            )
            desired = self._desired(
                risk_weights,
                ledger,
                rows,
                day in scheduled or (expiring and day <= decision_end),
                triggered,
                next_day,
                limits,
                fee_multiplier,
                evidence,
                spec.portfolio_policy.rebalance_threshold,
            )
            intents = plan_orders(ledger, desired)
            next_rows = days_by_symbol[next_day]
            plan, orders, fills = match_next_open(
                ledger,
                references=rows,
                execution_rows=next_rows,
                intents=intents,
                decision_at=decision_at,
                decision_key=key,
                slippage_bps=slippage,
                limits=replace(limits, gross=risk_limit),
                fee_multiplier=fee_multiplier,
            )
            ledger.mark_to_exchange(next_rows)
            positions, snapshot = ledger.snapshots(next_rows)
            self._valuation_dates[day] = next_day
            decision = DecisionBundle(
                business_date=day,
                decision_at=decision_at,
                candidates=tuple(candidates),
                features=tuple(features),
                signals=tuple(signals),
                targets_before_constraints=_target_positions(weights),
                constraints=constraints,
                targets_after_constraints=_target_positions(projected),
                risk_exits=risk_exits,
                targets_after_risk=_target_positions(risk_weights),
                risk_state=ResearchRiskState({}, {}, {}, high_water, drawdown, triggered),
                capital_feasibility=tiers,
                rebalance_plan=plan,
                orders=orders,
                fills=fills,
                positions=positions,
                ledger=snapshot,
            )
            yield replace(
                decision,
                pipeline_evidence=ResearchPipelineEvidence(
                    manifest.input_checksum,
                    evidence,
                    pipeline_output_checksum(decision),
                    True,
                    pipeline_version=FUTURES_PIPELINE_VERSION,
                ),
            )

    @staticmethod
    def _eligible(
        spec: ResearchStrategySpec,
        row: FuturesExecutionDaily,
        provider: FrozenReleaseProvider,
        days: Sequence[date],
        index: int,
        amounts: Sequence[Decimal],
    ) -> bool:
        universe = spec.universe
        listed = provider.release.instrument(row.symbol).list_date
        return (
            row.trading_status is FuturesTradingStatus.TRADING
            and row.close is not None
            and (universe.min_price is None or row.close >= Decimal(str(universe.min_price)))
            and (universe.max_price is None or row.close <= Decimal(str(universe.max_price)))
            and (
                universe.min_average_amount is None
                or (
                    len(amounts) == 20
                    and sum(amounts, ZERO) / 20 >= Decimal(str(universe.min_average_amount))
                )
            )
            and (
                universe.min_listing_days == 0
                or (
                    listed is not None
                    and (row.trade_date - listed).days >= universe.min_listing_days
                )
            )
            and (
                settlement_exit_date(row) > days[-1]
                or bisect_left(days, settlement_exit_date(row)) - index
                > _TSMOM_POLICY.roll_days_before_expiry
            )
        )

    @staticmethod
    def _desired(
        weights: Mapping[str, Decimal],
        ledger: FuturesLedger,
        rows: Mapping[str, FuturesExecutionDaily],
        scheduled: bool,
        derisk: bool,
        next_day: date,
        limits: FuturesLimits,
        fee_multiplier: Decimal,
        checksum: str,
        rebalance_threshold: float,
    ) -> dict[str, int]:
        held = {symbol: position.quantity for symbol, position in ledger.positions.items()}
        missing = held.keys() - rows.keys()
        if missing:
            raise ResearchConstraintViolationError(
                f"futures_current_settlement_missing: {sorted(missing)}"
            )
        if scheduled or derisk:
            desired, _ = _size(weights, rows, ledger.cash, limits, fee_multiplier, "run", checksum)
            for symbol in desired.keys() & held.keys():
                row = rows[symbol]
                current = held[symbol]
                new = desired[symbol]
                change = abs(current - new) * row.settlement_price * row.multiplier / ledger.cash
                if not derisk and current * new > 0 and change < Decimal(str(rebalance_threshold)):
                    desired[symbol] = current
        else:
            desired = held.copy()
        for symbol in held:
            row = rows[symbol]
            if next_day >= settlement_exit_date(row):
                desired[symbol] = 0
        return desired

    def build_report(
        self,
        manifest: ResearchRunManifest,
        decisions: Sequence[DecisionLedgerView],
    ) -> ResearchRunReport:
        final = decisions[-1].ledger
        curve = (
            EquityPoint(
                decisions[0].business_date, manifest.initial_capital, manifest.initial_capital
            ),
            *(
                EquityPoint(
                    self._valuation_dates[item.business_date], item.ledger.equity, item.ledger.cash
                )
                for item in decisions
            ),
        )
        total, annualized, sharpe, drawdown = _curve_metrics(curve, manifest.initial_capital)
        benchmark = tuple(
            value
            for day, value in self._benchmark_curve
            if curve[0].trade_date <= day <= curve[-1].trade_date
        )
        benchmark_return = float(benchmark[-1] / benchmark[0] - 1) if len(benchmark) > 1 else None
        configured = manifest.benchmark_config.get("symbol")
        return ResearchRunReport(
            strategy_kind=self.strategy_kind,
            strategy_return=total,
            benchmark_symbol=configured if isinstance(configured, str) else "",
            benchmark_return=benchmark_return,
            excess_return=total - benchmark_return if benchmark_return is not None else None,
            sharpe_ratio=sharpe,
            max_drawdown=drawdown,
            final_equity=final.equity,
            final_cash=final.cash,
            commission_paid=final.fees_paid,
            tax_paid=ZERO,
            slippage_paid=final.slippage_paid,
            fill_shortfall=final.fill_shortfall,
            constraint_impact={},
            decision_count=len(decisions),
            order_count=sum(len(item.orders) for item in decisions),
            fill_count=sum(len(item.fills) for item in decisions),
            execution_mode=ResearchExecutionMode.MULTI_PERIOD,
            annualized_return=annualized,
            equity_curve=curve,
        )
