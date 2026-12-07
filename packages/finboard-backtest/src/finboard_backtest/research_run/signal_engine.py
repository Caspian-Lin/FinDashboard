"""multi_factor 信号引擎:冻结输入 → ``NormalizedSignal``(issue #170)。

把 ``LoadedDecisionContext`` 的机械字段(特征快照 / 价格)+ 已发布
``ResearchStrategySpec`` 求值为 ``NormalizedSignal`` 元组:

* FeatureGraph 按拓扑序求值全部白名单算子(identity/sma/ema/return/
  volatility/zscore/cross_section_rank/winsorize/negate/subtract/ratio/
  weighted_sum);
* SignalRules 求值全部 comparator(gt/gte/lt/lte/between/cross_above/
  cross_below/rank_top/rank_bottom),并按 conflict_policy / default_action
  消解冲突;
* 信号标的必须是 included 候选子集(组合流水线 ``PortfolioPipelineAdapter``
  校验)。

求值模型:每个节点产出「值序列」``dict[symbol, list[float]]``(时间升序)。
时序算子(sma/ema/return/volatility/zscore)基于决策日前价格序列逐点滚动、
输出全序列;横截面算子(rank/negate/winsorize/subtract/ratio/weighted_sum)
取输入序列最后值(即决策时点横截面)求值、输出单点序列;identity 对因子源
输出特征快照单点值、对 ``close`` 输出价格序列。信号规则作用于最终值,
cross_* 规则比较两个节点的完整序列。

边界:纯离线研究域 —— 不连接 broker / 不发送订单 / 不修改持仓;只读冻结
发布与因子快照,产出组合流水线输入。
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import weakref
from collections import Counter
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time
from decimal import Decimal
from functools import partial
from itertools import pairwise
from pathlib import Path
from time import perf_counter, thread_time
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy.ext.asyncio import async_sessionmaker

from finboard_backtest.factors.combine import (
    CombinationConfig,
    CombinationMethod,
    FactorWeight,
    combine_scores,
)
from finboard_backtest.factors.standardize import (
    apply_direction,
    rank_normalize,
    winsorize,
)
from finboard_backtest.research_run.adapters import ResearchStrategyAdapter
from finboard_backtest.research_run.checkpoint_resume import (
    ResumeCheckpointSpool,
    ResumeLedgerSeed,
    replay_resume_bundles,
)
from finboard_backtest.research_run.config_overrides import rank_buffer_rule, section_overrides
from finboard_backtest.research_run.contracts import (
    MATRIX_DIGEST_COVARIANCE_POLICY_VERSION,
    DecisionBundle,
    DecisionLedgerRecord,
    DecisionLedgerView,
    DecisionSchedule,
    EquityPoint,
    FeatureValue,
    FrozenArtifactRef,
    JsonValue,
    NormalizedSignal,
    ResearchExecutionMode,
    ResearchRunInterruptedError,
    ResearchRunManifest,
    ResearchRunReport,
    UniverseCandidate,
    decision_ledger_record,
    execution_mode_for,
    resolve_decision_schedule,
)
from finboard_backtest.research_run.failure_context import (
    attach_decision_load_context,
)
from finboard_backtest.research_run.frozen_loader import (
    FactorSeriesProvider,
    FeatureSnapshotProvider,
    FinancialBatch,
    FrozenInputLoader,
    LoadedDecisionContext,
    PriceFeaturePrecompute,
    ReleaseProviderFactory,
    ResumeInputStub,
    SuspensionView,
    SymbolCloseHistory,
)
from finboard_backtest.research_run.industry_rotation import (
    ROTATION_DECISION_TIME,
    industry_rotation,
    load_industry_rotation,
    validate_rotation_strategy,
)
from finboard_backtest.research_run.portfolio_pipeline import (
    DeferredCovariance,
    PortfolioDecisionInput,
    PortfolioPipelineAdapter,
    RankSignalResolver,
    _ResumeReplayStub,
)
from finboard_backtest.research_run.raw_execution import (
    VerifiedExecutionMarket,
    frozen_raw_open_calendar,
    raw_open_policy,
)
from finboard_backtest.research_run.runner import research_run_work_total
from finboard_backtest.research_run.stage_timing import job_load_progress, record_stage_timing
from finboard_backtest.strategy_spec.contracts import (
    ExecutionTiming,
    FeatureNode,
    FeatureOperator,
    ResearchStrategySpec,
    SignalAction,
    SignalComparator,
    SignalConflictPolicy,
    SignalRule,
)
from finboard_backtest.strategy_spec.universe import (
    UniverseCandidate as SpecUniverseCandidate,
)
from finboard_backtest.strategy_spec.universe import explain_universe
from finboard_backtest.strategy_spec.universe_precheck import (
    RESEARCH_RELEASE_FEATURE_NAMES,
    STANDARD_PRICE_FEATURE_NAMES,
    explicit_symbol_domain,
    is_benchmark_only_instrument,
    is_st_at_decision,
    name_at_decision,
    research_release_derived_features,
    resolvable_feature_names,
    stock_name_history_missing,
    universe_filter_warnings,
)

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt

    from finboard_backtest.factor_lab import PriceFeatureProcessPool
    from finboard_backtest.portfolio import CovarianceEstimate
    from finboard_data.factor_lab import FeatureSnapshot
    from finboard_data.releases import FrozenReleaseProvider, ReleasedInstrument
    from finboard_shared.models import Symbol

logger = structlog.get_logger(__name__)

#: 信号引擎当前支持的策略类型(其余 kind 继续明确报 not_implemented)。
SIGNAL_ENGINE_STRATEGY_KINDS: frozenset[str] = frozenset({"multi_factor", "fixed_etf"})

#: 交易日历进程内缓存:provider → 发布交易日历(升序去重)。
#: 发布不可变且 checksum 已由 manifest 冻结锚定,同一 provider 的日历恒定;
#: provider 经工厂按 run memoize(#287),WeakKeyDictionary 让缓存条目随
#: provider 一起被回收 —— 不引入跨 run / 跨事件循环的长命可变状态。
_TRADING_DAYS_CACHE: weakref.WeakKeyDictionary[FrozenReleaseProvider, list[date]] = (
    weakref.WeakKeyDictionary()
)

#: 节点值序列:symbol → 时间升序数值序列(单点序列长度 1)。
NodeSeries = dict[str, list[float]]
#: 节点最终横截面值:symbol → 标量。
NodeValue = dict[str, float]


# ---------------------------------------------------------------------------
# 特征重组
# ---------------------------------------------------------------------------


def _features_by_source(
    features: Sequence[FeatureValue],
) -> dict[str, dict[str, float]]:
    """``FeatureValue`` 列表重组为 {feature_id: {symbol: value}}。

    同一 (symbol, feature_id) 多条观测(多快照)时取 ``available_at`` 最新一条,
    保证决策日语义确定。
    """
    best: dict[tuple[str, str], FeatureValue] = {}
    for feature in features:
        key = (feature.symbol, feature.feature_id)
        current = best.get(key)
        if current is None or feature.available_at > current.available_at:
            best[key] = feature
    out: dict[str, dict[str, float]] = {}
    for (symbol, feature_id), item in best.items():
        value = item.value
        if value is None:
            continue
        out.setdefault(feature_id, {})[symbol] = value
    return out


# ---------------------------------------------------------------------------
# FeatureGraph 求值
# ---------------------------------------------------------------------------


def _topological_order(nodes: Sequence[FeatureNode]) -> list[FeatureNode]:
    """Kahn 拓扑排序(contracts 已校验无环,这里保证确定性输出)。"""
    by_id = {node.node_id: node for node in nodes}
    indegree = {node.node_id: len(node.inputs) for node in nodes}
    ready = [node.node_id for node in nodes if not node.inputs]
    ordered: list[str] = []
    while ready:
        ready.sort()
        node_id = ready.pop(0)
        ordered.append(node_id)
        for node in nodes:
            if node_id in node.inputs:
                indegree[node.node_id] -= 1
                if indegree[node.node_id] == 0:
                    ready.append(node.node_id)
    if len(ordered) != len(nodes):
        raise ValueError("FeatureGraph 存在循环依赖")
    return [by_id[node_id] for node_id in ordered]


def _last_values(series: NodeSeries) -> NodeValue:
    return {symbol: values[-1] for symbol, values in series.items() if values}


def _single_point(values: NodeValue) -> NodeSeries:
    return {symbol: [value] for symbol, value in values.items()}


def _rolling_mean(values: list[float], window: int) -> list[float]:
    if not values:
        return []
    window = min(window, len(values))
    out: list[float] = []
    for index in range(len(values)):
        lo = max(0, index - window + 1)
        out.append(sum(values[lo : index + 1]) / (index - lo + 1))
    return out


def _ema(values: list[float], window: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (window + 1)
    out: list[float] = [values[0]]
    for value in values[1:]:
        out.append(alpha * value + (1 - alpha) * out[-1])
    return out


def _rolling_returns(values: list[float], window: int) -> list[float]:
    if not values:
        return []
    out: list[float] = []
    for index in range(1, len(values)):
        base_index = max(0, index - window)
        base = values[base_index]
        if base == 0 or not math.isfinite(base):
            out.append(float("nan"))
        else:
            out.append(values[index] / base - 1)
    return out


def _rolling_volatility(values: list[float], window: int) -> list[float]:
    if not values:
        return []
    returns = _rolling_returns(values, window)
    out: list[float] = []
    for index in range(len(values)):
        lo = max(0, index - window + 1)
        window_returns = [item for item in returns[lo:index] if math.isfinite(item)]
        if len(window_returns) < 2:
            out.append(float("nan"))
            continue
        mean = sum(window_returns) / len(window_returns)
        variance = sum((item - mean) ** 2 for item in window_returns) / (len(window_returns) - 1)
        out.append(math.sqrt(variance))
    return out


def _rolling_zscore(values: list[float], window: int) -> list[float]:
    if not values:
        return []
    out: list[float] = []
    for index in range(len(values)):
        lo = max(0, index - window + 1)
        window_values = values[lo : index + 1]
        if len(window_values) < 2:
            out.append(0.0)
            continue
        mean = sum(window_values) / len(window_values)
        variance = sum((item - mean) ** 2 for item in window_values) / len(window_values)
        if variance <= 1e-12:
            out.append(0.0)
        else:
            out.append((values[index] - mean) / math.sqrt(variance))
    return out


def _evaluate_node(
    node: FeatureNode,
    *,
    inputs: Mapping[str, NodeSeries],
    features_by_source: Mapping[str, Mapping[str, float]],
    prices: Mapping[str, float],
    price_series: Mapping[str, Sequence[float]],
) -> NodeSeries:
    operator = node.operator
    if operator is FeatureOperator.IDENTITY:
        assert node.source is not None
        if node.source in features_by_source:
            return _single_point(dict(features_by_source[node.source]))
        if node.source == "close" and price_series:
            return {symbol: list(values) for symbol, values in price_series.items()}
        if node.source == "close" and prices:
            return _single_point(dict(prices))
        raise ValueError(f"identity 节点缺少数据源: {node.source}")

    if (
        operator
        in {
            FeatureOperator.SIMPLE_MOVING_AVERAGE,
            FeatureOperator.EXPONENTIAL_MOVING_AVERAGE,
            FeatureOperator.RETURN,
            FeatureOperator.VOLATILITY,
            FeatureOperator.ZSCORE,
        }
        and node.window is not None
    ):
        window = node.window
        input_series = inputs[node.inputs[0]]
        transform: Callable[[list[float]], list[float]]
        if operator is FeatureOperator.SIMPLE_MOVING_AVERAGE:
            transform = lambda values: _rolling_mean(values, window)  # noqa: E731
        elif operator is FeatureOperator.EXPONENTIAL_MOVING_AVERAGE:
            transform = lambda values: _ema(values, window)  # noqa: E731
        elif operator is FeatureOperator.RETURN:
            transform = lambda values: _rolling_returns(values, window)  # noqa: E731
        elif operator is FeatureOperator.VOLATILITY:
            transform = lambda values: _rolling_volatility(values, window)  # noqa: E731
        else:
            transform = lambda values: _rolling_zscore(values, window)  # noqa: E731
        return {symbol: transform(list(values)) for symbol, values in input_series.items()}

    final_inputs = {name: _last_values(series) for name, series in inputs.items()}
    if operator is FeatureOperator.CROSS_SECTION_RANK:
        return _single_point(rank_normalize(final_inputs[node.inputs[0]]))
    if operator is FeatureOperator.NEGATE:
        return _single_point(apply_direction(final_inputs[node.inputs[0]], -1.0))
    if operator is FeatureOperator.WINSORIZE:
        assert node.lower_percentile is not None
        assert node.upper_percentile is not None
        return _single_point(
            winsorize(
                final_inputs[node.inputs[0]],
                lower_pct=node.lower_percentile,
                upper_pct=node.upper_percentile,
            )
        )
    if operator is FeatureOperator.SUBTRACT:
        left, right = final_inputs[node.inputs[0]], final_inputs[node.inputs[1]]
        symbols = sorted(set(left) | set(right))
        return _single_point(
            {
                symbol: left.get(symbol, float("nan")) - right.get(symbol, float("nan"))
                for symbol in symbols
            }
        )
    if operator is FeatureOperator.RATIO:
        left, right = final_inputs[node.inputs[0]], final_inputs[node.inputs[1]]
        symbols = sorted(set(left) | set(right))
        out: NodeValue = {}
        for symbol in symbols:
            denominator = right.get(symbol)
            out[symbol] = (
                left.get(symbol, float("nan")) / denominator
                if denominator not in (None, 0) and math.isfinite(denominator)
                else float("nan")
            )
        return _single_point(out)
    if operator is FeatureOperator.WEIGHTED_SUM:
        weights = tuple(
            FactorWeight(factor_name=name, weight=weight)
            for name, weight in zip(node.inputs, node.weights, strict=True)
        )
        config = CombinationConfig(weights=weights, method=CombinationMethod.WEIGHTED_AVERAGE)
        return _single_point(combine_scores(final_inputs, config))
    raise ValueError(f"未实现的 FeatureOperator: {operator.value}")


def evaluate_feature_graph(
    spec: ResearchStrategySpec,
    *,
    features_by_source: Mapping[str, Mapping[str, float]],
    prices: Mapping[str, float],
    price_series: Mapping[str, Sequence[float]] | None = None,
) -> tuple[dict[str, NodeSeries], dict[str, NodeValue]]:
    """按拓扑序求值全部特征节点。

    返回 ``(node_series, node_finals)``:前者保留每个节点的完整序列(供
    cross_* 规则使用),后者是每个节点输出的最终横截面值。
    """
    values: dict[str, NodeSeries] = {}
    for node in _topological_order(spec.feature_graph.nodes):
        inputs = {name: values[name] for name in node.inputs}
        values[node.node_id] = _evaluate_node(
            node,
            inputs=inputs,
            features_by_source=features_by_source,
            prices=prices,
            price_series=price_series or {},
        )
    finals = {node_id: _last_values(series) for node_id, series in values.items()}
    return values, finals


# ---------------------------------------------------------------------------
# SignalRules 求值
# ---------------------------------------------------------------------------


def _rank_ratios(values: NodeValue) -> dict[str, float]:
    """横截面排名比例:symbol → (rank-1)/n,0 为最高分、1 为最低分。"""
    pairs = sorted(
        ((value, symbol) for symbol, value in values.items() if math.isfinite(value)),
        reverse=True,
    )
    n = len(pairs)
    if n == 0:
        return {}
    ratios: dict[str, float] = {}
    for index, (_, symbol) in enumerate(pairs):
        ratios[symbol] = index / n
    return ratios


def _rule_matches(
    rule: SignalRule,
    *,
    symbol: str,
    value: float,
    finals: Mapping[str, NodeValue],
    series: Mapping[str, NodeSeries],
    rank_ratios: Mapping[str, Mapping[str, float]],
) -> bool:
    comparator = rule.comparator
    if comparator is SignalComparator.GREATER_THAN:
        assert rule.threshold is not None
        return value > rule.threshold
    if comparator is SignalComparator.GREATER_THAN_OR_EQUAL:
        assert rule.threshold is not None
        return value >= rule.threshold
    if comparator is SignalComparator.LESS_THAN:
        assert rule.threshold is not None
        return value < rule.threshold
    if comparator is SignalComparator.LESS_THAN_OR_EQUAL:
        assert rule.threshold is not None
        return value <= rule.threshold
    if comparator is SignalComparator.BETWEEN:
        assert rule.lower_bound is not None
        assert rule.upper_bound is not None
        return rule.lower_bound <= value <= rule.upper_bound
    if comparator in {SignalComparator.RANK_TOP, SignalComparator.RANK_BOTTOM}:
        assert rule.threshold is not None
        ratio = rank_ratios.get(rule.feature_id, {}).get(symbol)
        if ratio is None:
            return False
        if comparator is SignalComparator.RANK_TOP:
            return ratio < rule.threshold
        return ratio >= 1.0 - rule.threshold
    if comparator in {SignalComparator.CROSS_ABOVE, SignalComparator.CROSS_BELOW}:
        assert rule.reference_feature_id is not None
        first = series.get(rule.feature_id, {}).get(symbol)
        second = series.get(rule.reference_feature_id, {}).get(symbol)
        if not first or not second or len(first) < 2 or len(second) < 2:
            return False
        if comparator is SignalComparator.CROSS_ABOVE:
            return first[-2] <= second[-2] and first[-1] > second[-1]
        return first[-2] >= second[-2] and first[-1] < second[-1]
    raise ValueError(f"未实现的 SignalComparator: {comparator.value}")


def evaluate_signal_rules(
    spec: ResearchStrategySpec,
    *,
    node_finals: Mapping[str, NodeValue],
    node_series: Mapping[str, NodeSeries],
    included_symbols: frozenset[str],
    factor_snapshot_id: str | None,
    rank_buy: tuple[SignalRule, Mapping[str, str]] | None = None,
) -> tuple[NormalizedSignal, ...]:
    """求值信号规则并消解冲突,产出 ``NormalizedSignal`` 元组。

    * ``highest_priority``:同 conflict_group 内保留 priority 最高的一条规则
      (同 priority 取规则定义顺序靠前者);
    * ``neutralize``:同组同时命中 buy 与 sell 时整组中性化(不产出);
    * ``default_action``:未命中任何规则的标的按默认动作产出(neutral 不产出,
      buy/sell 产出 0 分信号,由组合层中性过滤)。
    """
    rules = spec.signal_rules.rules
    policy = spec.signal_rules.conflict_policy
    default_action = spec.signal_rules.default_action

    # 2026-09-13 性能(决策段 CPU 22% 热点):排名类规则的横截面排名只依赖
    # 当期 ``node_finals``,此前在 ``_rule_matches`` 内**逐标的**重算
    # (:func:`_rank_ratios` 每次全截面排序,O(n² log n):n=200 标的 x 2 条
    # 排名规则 ≈ 每期 400 次全排序)。这里按 feature_id 预计算一次复用,值与
    # 逐标的重算逐位相同(同一函数、同一输入)。
    rank_ratios: dict[str, dict[str, float]] = {}
    for rule in rules:
        if rule.comparator in {
            SignalComparator.RANK_TOP,
            SignalComparator.RANK_BOTTOM,
        } and rule.feature_id not in rank_ratios:
            rank_ratios[rule.feature_id] = _rank_ratios(
                node_finals.get(rule.feature_id, {})
            )

    hits: dict[str, list[tuple[SignalRule, float]]] = {}
    for symbol in sorted(included_symbols):
        for rule in rules:
            value = node_finals.get(rule.feature_id, {}).get(symbol)
            if value is None or not math.isfinite(value):
                continue
            if rank_buy is not None and rule is rank_buy[0]:
                if symbol in rank_buy[1]:
                    hits.setdefault(symbol, []).append((rule, value))
                continue
            if _rule_matches(
                rule,
                symbol=symbol,
                value=value,
                finals=node_finals,
                series=node_series,
                rank_ratios=rank_ratios,
            ):
                hits.setdefault(symbol, []).append((rule, value))

    resolved: dict[str, list[tuple[SignalRule, float]]] = {}
    for symbol, items in hits.items():
        groups: dict[str, list[tuple[SignalRule, float]]] = {}
        for item in items:
            groups.setdefault(item[0].conflict_group, []).append(item)
        chosen: list[tuple[SignalRule, float]] = []
        for _group, group_items in groups.items():
            if len(group_items) <= 1:
                chosen.extend(group_items)
                continue
            if policy is SignalConflictPolicy.HIGHEST_PRIORITY:
                best_priority = max(item[0].priority for item in group_items)
                chosen.append(
                    next(item for item in group_items if item[0].priority == best_priority)
                )
            else:  # NEUTRALIZE
                actions = {item[0].action for item in group_items}
                if SignalAction.BUY in actions and SignalAction.SELL in actions:
                    continue
                chosen.extend(group_items)
        resolved[symbol] = chosen

    signals: list[NormalizedSignal] = []
    for symbol in sorted(resolved):
        for rule, value in resolved[symbol]:
            if rule.action is SignalAction.NEUTRAL:
                continue
            # BUY 恒为正分、SELL 恒为负分(方向语义由动作决定,与特征值符号无关)。
            score = abs(value) if rule.action is SignalAction.BUY else -abs(value)
            rationale = rule.rationale
            if rank_buy is not None and rule is rank_buy[0]:
                score = max(score, 1e-12)
                rationale = rank_buy[1][symbol]
            signals.append(
                NormalizedSignal(
                    symbol=symbol,
                    score=score,
                    action=rule.action.value,
                    rule_id=rule.rule_id,
                    factor_snapshot_id=factor_snapshot_id,
                    rationale=rationale,
                )
            )
    if default_action is not SignalAction.NEUTRAL:
        missing = sorted(symbol for symbol in included_symbols if symbol not in resolved)
        signals.extend(
            NormalizedSignal(
                symbol=symbol,
                score=0.0,
                action=default_action.value,
                rule_id="default_action",
                factor_snapshot_id=factor_snapshot_id,
                rationale="信号规则未命中,按默认动作输出中性信号",
            )
            for symbol in missing
        )
    return tuple(signals)


def build_normalized_signals(
    spec: ResearchStrategySpec,
    *,
    features: Sequence[FeatureValue],
    prices: Mapping[str, float],
    included_symbols: frozenset[str],
    factor_snapshot_id: str | None,
    price_series: Mapping[str, Sequence[float]] | None = None,
    position_scores: dict[str, float] | None = None,
) -> tuple[NormalizedSignal, ...]:
    """单个决策时点的完整信号求值(特征重组 → 特征图 → 规则)。"""
    signals, _ = _prepare_normalized_signals(
        spec, features=features, prices=prices, included_symbols=included_symbols,
        factor_snapshot_id=factor_snapshot_id, price_series=price_series,
        position_scores=position_scores, rank_buffer=False,
    )
    return signals


def _prepare_normalized_signals(
    spec: ResearchStrategySpec,
    *,
    features: Sequence[FeatureValue],
    prices: Mapping[str, float],
    included_symbols: frozenset[str],
    factor_snapshot_id: str | None,
    price_series: Mapping[str, Sequence[float]] | None,
    position_scores: dict[str, float] | None,
    rank_buffer: bool,
) -> tuple[tuple[NormalizedSignal, ...], RankSignalResolver | None]:
    node_series, node_finals = evaluate_feature_graph(
        spec,
        features_by_source=_features_by_source(features),
        prices=prices,
        price_series=price_series,
    )
    if position_scores is not None:
        buy_rules = [rule for rule in spec.signal_rules.rules if rule.action is SignalAction.BUY]
        if len(buy_rules) == 1 and buy_rules[0].comparator in (
            SignalComparator.RANK_TOP, SignalComparator.RANK_BOTTOM
        ):
            rule = buy_rules[0]
            direction = 1 if rule.comparator is SignalComparator.RANK_TOP else -1
            position_scores.update(
                (symbol, direction * value)
                for symbol, value in node_finals.get(rule.feature_id, {}).items()
                if symbol in included_symbols and math.isfinite(value)
            )
    if rank_buffer and included_symbols:
        rule = rank_buffer_rule(spec)

        def resolve(eligible: Mapping[str, str]) -> tuple[NormalizedSignal, ...]:
            return evaluate_signal_rules(
                spec, node_finals=node_finals, node_series=node_series,
                included_symbols=included_symbols, factor_snapshot_id=factor_snapshot_id,
                rank_buy=(rule, eligible),
            )

        placeholder = NormalizedSignal(
            symbol=min(position_scores or included_symbols),
            score=0.0, action="neutral", rule_id="rank_buffer_input",
            factor_snapshot_id=factor_snapshot_id,
            rationale="排名缓冲-等候实际持仓选择",
        )
        return (placeholder,), resolve
    return evaluate_signal_rules(
        spec,
        node_finals=node_finals,
        node_series=node_series,
        included_symbols=included_symbols,
        factor_snapshot_id=factor_snapshot_id,
    ), None


# ---------------------------------------------------------------------------
# 决策输入组装(真实适配器工厂)
# ---------------------------------------------------------------------------


def _symbol_from_release(provider: FrozenReleaseProvider, code: str) -> Symbol:
    """市场以冻结发布为权威;发布无该标的时才用代码后缀兜底(#496)。"""
    from finboard_backtest.research_run.frozen_loader import _market_from_value
    from finboard_shared.models import Symbol

    instrument = next((item for item in provider.release.instruments if item.code == code), None)
    market = instrument.market if instrument is not None else code
    return Symbol(code=code, market=_market_from_value(market))


async def _load_price_series(
    provider: FrozenReleaseProvider,
    symbols: Sequence[str],
    as_of: datetime,
    close_histories: Mapping[str, SymbolCloseHistory | None] | None = None,
) -> dict[str, list[float]]:
    """PIT 门控读取各标的决策时点前可见的完整 close 序列(时间升序)。

    issue #287:提供 ``close_histories``(close 矩阵)时,序列由矩阵前缀切片
    取得,与逐期 PIT 读取逐值等价、不再读盘;矩阵未覆盖的标的回退逐标的
    读取,并以 ``asyncio.gather`` + 信号量并发化(结果与异常都按输入顺序
    组装/抛出,与串行实现一致)。
    """
    series: dict[str, list[float]] = {}
    pending: list[str] = []
    for code in symbols:
        history = close_histories.get(code) if close_histories else None
        if history is not None:
            values = history.series_until(as_of)
            if values:
                series[code] = values
        else:
            pending.append(code)
    if not pending:
        return series
    semaphore = asyncio.Semaphore(8)

    async def _fetch(code: str) -> list[float]:
        async with semaphore:
            bars = await provider.fetch_point_in_time_bars(
                _symbol_from_release(provider, code),
                provider.release.period,
                provider.release.start_date,
                as_of.date(),
                decision_at=as_of,
                adjust=provider.release.adjustment,
            )
        return [float(bar.bar.close) for bar in bars]

    results = await asyncio.gather(*(_fetch(code) for code in pending), return_exceptions=True)
    fetched: dict[str, list[float]] = {}
    for code, result in zip(pending, results, strict=True):
        if isinstance(result, BaseException):
            raise result
        if result:
            fetched[code] = result
    # 按输入顺序合并,保持与串行实现相同的字典插入序。
    for code in symbols:
        if code in fetched:
            series[code] = fetched[code]
    return series


async def load_benchmark_closes(
    provider: FrozenReleaseProvider, code: str, start: date, end: date,
) -> list[tuple[date, Decimal]]:
    """读取预检和研究报告共用的冻结基准收盘价。"""
    bars = await provider.fetch_point_in_time_bars(
        _symbol_from_release(provider, code),
        provider.release.period,
        start,
        end,
        decision_at=datetime.combine(
            provider.release.end_date, time(hour=17, tzinfo=ZoneInfo("Asia/Shanghai"))
        ),
        adjust=provider.release.adjustment,
    )
    return [(item.bar.timestamp.date(), item.bar.close) for item in bars]


async def _load_benchmark_curve(
    manifest: ResearchRunManifest,
    release_provider_factory: ReleaseProviderFactory,
) -> tuple[tuple[date, Decimal], ...]:
    """按 ``benchmark_config.symbol`` 从冻结发布取基准 bars,构建买入持有曲线。

    (issue #184)基准收益必须来自真实行情,不再依赖手工 ``overrides.return``。
    依次尝试 manifest 的每个数据发布,第一个能提供该标的 bars 的发布胜出
    (PIT 门按发布末日 17:00 放行全部日线);全部缺失返回空曲线,由
    ``build_report`` 落 null + 具名 warning。纯离线研究域,只读冻结发布。
    """
    from finboard_backtest.metrics import buy_and_hold_return
    configured = manifest.benchmark_config.get("symbol")
    if not isinstance(configured, str) or not configured:
        return ()
    from finboard_backtest.research_run.window import research_window

    window = research_window(manifest.parameters)
    refs = (
        (_bars_release_ref(manifest, release_provider_factory),)
        if window
        else manifest.dataset_releases
    )
    for release_ref in refs:
        try:
            provider = release_provider_factory(release_ref.artifact_id)
            closes = await load_benchmark_closes(
                provider,
                configured,
                window["decision_start"] if window else provider.release.start_date,
                window["valuation_end"] if window else provider.release.end_date,
            )
        except Exception:
            logger.warning(
                "research_run.benchmark_release_unavailable",
                symbol=configured,
                release=release_ref.artifact_id,
            )
            continue
        if closes:
            return tuple(buy_and_hold_return(closes, manifest.initial_capital))
    return ()


def compare_daily_exposure(
    equity: Sequence[EquityPoint], closes: Sequence[tuple[date, Decimal]],
) -> tuple[Decimal, Decimal]:
    """Compare full exposure and previous-close stock exposure on the same sessions."""
    if len(equity) < 2 or [point.trade_date for point in equity] != [day for day, _ in closes]:
        raise ValueError("exposure_benchmark_calendar_mismatch")
    if any(not close.is_finite() or close <= 0 for _, close in closes):
        raise ValueError("exposure_benchmark_unsupported_close")
    matched_total = Decimal(1)
    for index, (left, right) in enumerate(pairwise(closes)):
        point = equity[index]
        if point.cash is None or point.equity <= 0:
            raise ValueError("exposure_benchmark_accounting_evidence_missing")
        asset_value = point.equity - point.cash - (point.corporate_action_receivable or Decimal())
        if not 0 <= asset_value <= point.equity:
            raise ValueError("exposure_benchmark_invalid_stock_exposure")
        matched_total *= 1 + (asset_value / point.equity) * (right[1] / left[1] - 1)
    return closes[-1][1] / closes[0][1] - 1, matched_total - 1


#: 交易日历采样并集的标的数上限(issue #334):对 ready 标的等距采样
#: (含首尾)取 bar 日期并集,单标的(尤其代码排序恰好的第一只)的大段
#: 数据缺失由其余采样标的补齐,不再偏移决策 / 成交时点。
_TRADING_CALENDAR_SAMPLE_INSTRUMENTS = 8

#: 交易日历相邻间隔哨兵(issue #334):A 股市场级最长休市为春节 + 周末
#: (实测约 10-11 个自然日,含 2020 年疫情延长休市);多标的并集日历仍
#: 出现超过 14 个自然日的空洞只可能是发布数据整体缺口,fail-closed 拒绝
#: 在其上推导决策 / 成交时点。
_MAX_TRADING_CALENDAR_GAP_DAYS = 14


def _spread_sample_indices(count: int, size: int) -> list[int]:
    """在 ``[0, count)`` 内等距取 ``size`` 个下标(含首尾,去重升序)。"""
    if count <= size:
        return list(range(count))
    return sorted({round(index * (count - 1) / (size - 1)) for index in range(size)})


def _validate_calendar_contiguity(days: Sequence[date]) -> None:
    """交易日历相邻间隔哨兵(issue #334):超市场最长休市即数据缺口。

    正常长假(春节 + 周末 ≈ 10-11 天)不触发;多标的并集日历仍出现超过
    :data:`_MAX_TRADING_CALENDAR_GAP_DAYS` 的空洞,说明发布数据整体大段
    缺失(如 RR-26e5640 的 000001.SZ 缺 2020-07→2024-01),旧实现会在其上
    静默跳洞,把全部决策的成交时点推到空洞之后的单一 bar。
    """
    for previous, following in pairwise(days):
        gap = (following - previous).days
        if gap > _MAX_TRADING_CALENDAR_GAP_DAYS:
            logger.error(
                "research_run.trading_calendar_gap",
                previous=previous.isoformat(),
                following=following.isoformat(),
                gap_days=gap,
            )
            raise ValueError(
                f"发布交易日历存在异常空洞:{previous.isoformat()} → "
                f"{following.isoformat()}(间隔 {gap} 个自然日,超过 A 股最长"
                f"休市约 {_MAX_TRADING_CALENDAR_GAP_DAYS} 天的合理范围)。"
                "多标的并集仍出现大段缺失说明发布数据整体缺口,禁止在其上"
                "推导决策/成交时点;请重跑 data_sync 补齐后重新发布"
                "(发布审计按逐标的覆盖率会拦截缺口标的)。"
            )


#: 交易日历 DB 优先读取回调(issue #396):返回 trade_cal 全量交易日;
#: ``None`` = DB 无日历或读取失败(回退发布 bar 并集推导,行为不变)。
type TradingDaysLoader = Callable[[], Awaitable[list[date] | None]]


@dataclass(frozen=True, slots=True)
class _FrozenTradingDays:
    days: list[date]

    async def __call__(self) -> list[date]:
        return self.days


def _bind_trading_days(
    manifest: ResearchRunManifest, loader: TradingDaysLoader | None,
) -> TradingDaysLoader | None:
    if isinstance(loader, _FrozenTradingDays) or raw_open_policy(manifest.parameters) is None:
        return loader
    days = frozen_raw_open_calendar(manifest.parameters)
    if days is None:
        raise ValueError("raw_open_calendar_missing")
    return _FrozenTradingDays(days)


async def _release_trading_days(
    provider: FrozenReleaseProvider,
    *,
    trading_days_loader: TradingDaysLoader | None = None,
) -> list[date]:
    """读取发布交易日历(升序去重,fail-closed;issue #396 起 DB 优先)。

    issue #396:``trade_cal`` 落库后,发布窗口内的市场交易日历优先于 bar
    日期并集 —— 单标的(乃至采样标的集体)的数据洞不再偏移决策 / 成交
    时点;DB 无日历或加载失败回退既有并集推导(信息缺失行为不变)。DB
    日历按发布窗口过滤后同样过 :func:`_validate_calendar_contiguity` 间隙
    哨兵(fail-closed 语义不放松)。

    issue #334(fallback 路径):对 ready 标的等距采样(含首尾)取 bar
    日期并集,单标的的大段数据缺失由其余采样标的补齐;逐标的读取失败降级
    具名 warning 跳过(全部失败返回空,由调用方按既有语义报错)。

    issue #287:日历按 provider 进程内缓存(N 期回放此前每期重读完整
    parquet)。只对真实 ``FrozenReleaseProvider`` 启用 —— 其发布不可变、
    日历恒定;其它实现(测试 stub 等)保持每次推导的原行为。
    """
    from finboard_backtest.research_run.frozen_loader import _market_from_value
    from finboard_data.releases import FrozenReleaseProvider
    from finboard_shared.models import Symbol

    if isinstance(trading_days_loader, _FrozenTradingDays):
        return trading_days_loader.days
    cacheable = isinstance(provider, FrozenReleaseProvider)
    if cacheable:
        cached = _TRADING_DAYS_CACHE.get(provider)
        if cached is not None:
            logger.debug(
                "research_run.trading_calendar_cache_hit",
                release_id=provider.release.release_id,
                days=len(cached),
            )
            return cached

    if trading_days_loader is not None:
        db_days = await trading_days_loader()
        if db_days:
            window = [
                day
                for day in sorted(db_days)
                if provider.release.start_date <= day <= provider.release.end_date
            ]
            if window:
                _validate_calendar_contiguity(window)
                logger.debug(
                    "research_run.trading_calendar_source",
                    source="trade_cal",
                    release_id=provider.release.release_id,
                    days=len(window),
                )
                if cacheable:
                    _TRADING_DAYS_CACHE[provider] = window
                return window

    ready = [item for item in provider.release.instruments if item.ready]
    sample = [
        ready[index]
        for index in _spread_sample_indices(len(ready), _TRADING_CALENDAR_SAMPLE_INSTRUMENTS)
    ]
    days: set[date] = set()
    for instrument in sample:
        try:
            bars = await provider.fetch_bars(
                Symbol(
                    code=instrument.code,
                    market=_market_from_value(instrument.market),
                ),
                provider.release.period,
                provider.release.start_date,
                provider.release.end_date,
                adjust=provider.release.adjustment,
            )
        except Exception:
            # 采样单标的读取失败不掩盖其余标的 —— 并集只增不减,具名可见
            # 后继续;全部失败由下方空日历的既有调用方语义收口。
            logger.warning(
                "research_run.trading_calendar_instrument_unreadable",
                symbol=instrument.code,
                exc_info=True,
            )
            continue
        days.update(bar.timestamp.date() for bar in bars)
    calendar = sorted(days)
    _validate_calendar_contiguity(calendar)
    if calendar and cacheable:
        _TRADING_DAYS_CACHE[provider] = calendar
    return calendar


async def _resolve_decision_days(
    manifest: ResearchRunManifest,
    *,
    provider: FrozenReleaseProvider,
    snapshot_provider: FeatureSnapshotProvider,
    trading_days_loader: TradingDaysLoader | None = None,
) -> list[tuple[datetime, str | None]]:
    """决策日序列推导(单一实现,#470 后半场两流共用,防漂移)。

    multi_period 由 ``parameters.decision_schedule``(issue #361)按冻结发布
    交易日历推导;single_shot 由 ``manifest.factor_snapshots`` 的
    ``decision_at`` 去重推导(issue #356)。全量装载流
    (:func:`iter_decision_load_contexts`)与 resume 前缀 stub 流
    (:func:`iter_resume_stub_inputs`)共用本函数 —— 前缀 stub 期数与续算流
    ``skip_prefix`` 是对同一序列同一前缀的两种消费,推导分头实现就会漂移
    (错位期 / 漏期),故只保留一处。

    错误分派与旧实现逐字一致(#203:日历声明已给出但推导不出期次,与
    「未声明日历缺快照」区分根因)。
    """

    schedule = resolve_decision_schedule(manifest.parameters)
    if schedule is not None:
        decision_days = await _derive_schedule_decision_days(
            provider, schedule, trading_days_loader=trading_days_loader,
            market_session_policy=manifest.uses_market_session_policy,
        )
        if not decision_days:
            # issue #203:区分根因 —— 日历声明已给出(multi_period)但发布日历
            # 推导不出任何决策时点,与「未声明日历缺快照」是两回事,不能混报。
            raise ValueError(
                "execution_mode=multi_period:已声明 "
                f"decision_schedule(kind={schedule.kind}),"
                "但冻结发布交易日历未能推导出任何决策时点(每期期末之后必须存在"
                "下一交易日才能执行成交)。请检查发布区间是否覆盖至少一个完整"
                "周期期末,或延长发布区间后重新入队。"
            )
    else:
        decision_days = await _snapshot_decision_days(manifest, snapshot_provider)
        if not decision_days:
            raise ValueError(
                "execution_mode=single_shot:未声明 parameters.decision_schedule,"
                "该路径的决策时点只能来自冻结因子快照,但 manifest.factor_snapshots"
                " 为空。请入队时冻结 factor_snapshot_ids,或显式声明 "
                "parameters.decision_schedule 走多期回放"
                "(多期仅价格因子按发布每日重算,基本面因子仍 PIT 取自冻结快照/"
                "研究数据发布)。"
            )
    from finboard_backtest.research_run.window import research_window

    window = research_window(manifest.parameters)
    if industry_rotation(manifest.parameters) is not None:
        decision_days = [(datetime.combine(at.date(), ROTATION_DECISION_TIME), snapshot_id)
                         for at, snapshot_id in decision_days]
    if window is not None:
        decision_days = [(d, s) for d, s in decision_days
                         if window["decision_start"] <= d.date() <= window["decision_end"]]
        if not decision_days:
            raise ValueError("research_window_no_decisions")
        execution = await _next_execution_at(provider, decision_days[-1][0],
                                            trading_days_loader=trading_days_loader,
                                            market_session_policy=manifest.uses_market_session_policy)
        if execution.date() > window["valuation_end"]:
            raise ValueError("research_window_execution_tail_missing")
    open_policy = raw_open_policy(manifest.parameters)
    if open_policy is not None:
        calendar = await _release_trading_days(provider, trading_days_loader=trading_days_loader)
        scheduled = list(schedule.dates) if schedule is not None and schedule.kind == "custom" else [
            decision_at.date() for decision_at, _ in decision_days
        ]
        if window is not None:
            calendar = [day for day in calendar if day <= window["valuation_end"]]
            scheduled = [day for day in scheduled if window["decision_start"] <= day <= window["decision_end"]]
        open_policy.validate_schedule(calendar, scheduled)
    return decision_days


async def _next_execution_at(
    provider: FrozenReleaseProvider,
    decision_at: datetime,
    *,
    timing: ExecutionTiming | None = None,
    trading_days_loader: TradingDaysLoader | None = None,
    market_session_policy: bool = False,
) -> datetime:
    """推断决策时点之后最近的交易日(#396 起 DB 优先,超限 fail-closed)。

    issue #336:成交时间戳按执行假设分派——``next_open`` 为该日 **09:30**
    (A 股连续竞价首时点,开盘成交),``next_close`` 为该日 **15:00**(收盘)。
    此前恒为 15:00,与规格声明的 ``timing=next_open`` 不符。``timing`` 缺省
    保持 15:00(兼容既有调用方)。
    """
    calendar = await _release_trading_days(
        provider, trading_days_loader=trading_days_loader
    )
    if not calendar:
        raise ValueError("发布无可用行情,无法推断成交交易日")
    fill_time = time(9, 30) if timing is ExecutionTiming.NEXT_OPEN else time(15, 0)
    for day in calendar:
        if day > decision_at.date():
            if market_session_policy:
                return datetime.combine(day, fill_time, ZoneInfo("Asia/Shanghai")).astimezone(UTC)
            return datetime.combine(day, fill_time, tzinfo=decision_at.tzinfo)
    raise ValueError(
        f"决策时点 {decision_at.date().isoformat()} 之后无可用成交日"
        f"(发布交易日历止于 {calendar[-1].isoformat()})"
    )


#: 无法估计风险标的的兜底方差(估计矩阵整体退化时使用;与
#: ``portfolio.covariance.PSD_MIN_EIGENVALUE`` 同量级的保守下限)。
PSD_FLOOR_VARIANCE = 1e-12


@dataclass(frozen=True, slots=True)
class _CovariancePriceLayout:
    estimable: tuple[str, ...]
    short_history: tuple[str, ...]
    window: int
    min_points: int


def _covariance_price_layout(
    price_series: Mapping[str, Sequence[float]],
) -> _CovariancePriceLayout | None:
    """与实际估计共用覆盖判定,只依赖冻结价格序列长度。"""
    from finboard_backtest.portfolio.covariance import MIN_OBS_FOR_FULL_COVARIANCE

    symbols = sorted(symbol for symbol, values in price_series.items() if len(values) >= 2)
    if len(symbols) < 2:
        return None
    min_points = MIN_OBS_FOR_FULL_COVARIANCE + 1
    estimable = tuple(symbol for symbol in symbols if len(price_series[symbol]) >= min_points)
    if len(estimable) < 2:
        min_points = 3
        estimable = tuple(symbol for symbol in symbols if len(price_series[symbol]) >= min_points)
        if len(estimable) < 2:
            return None
    short_history = tuple(symbol for symbol in symbols if len(price_series[symbol]) < min_points)
    window = min(len(price_series[symbol]) for symbol in estimable)
    return _CovariancePriceLayout(estimable, short_history, window, min_points)


def _covariance_returns(
    price_series: Mapping[str, Sequence[float]], layout: _CovariancePriceLayout,
) -> Iterator[tuple[str, npt.NDArray[np.float64]]]:
    import numpy as np

    for symbol in layout.estimable:
        values = np.asarray(price_series[symbol][-layout.window:], dtype=np.float64)
        previous = values[:-1]
        # 零前价用零收益占位,保持最短共同窗口的各列等长。
        safe_previous = np.where(previous == 0.0, 1.0, previous)
        yield symbol, np.where(previous == 0.0, 0.0, values[1:] / safe_previous - 1.0)


def _estimate_covariance(
    price_series: Mapping[str, Sequence[float]],
    *,
    use_trace_error_bound: bool = False,
) -> CovarianceEstimate | None:
    """从决策日前价格序列估计协方差(Ledoit-Wolf 收缩 + PD 修复,日收益率尺度)。

    issue #465:此前是手写裸 ``np.cov`` 样本协方差(``shrinkage=0.0``、无 PD
    修复),而回测选股路径走 ``portfolio.covariance.estimate_covariance``
    (Ledoit-Wolf 收缩 + ``_ensure_positive_definite`` 特征值 clip)。全市场
    池在窗口初期 T≪N(次新股最短序列只有几十根)时样本协方差结构性秩亏
    (min 特征值 ≈ 0⁻ 即浮点零),builder 的 fail-closed PSD 校验把第 1 期
    组合构建整条 run 杀掉(RR-bfce655159c976931cca8c10)。现在统一走引擎路径
    的同一估计器,数值结果与回测选股路径同口径。

    对齐语义(与旧实现对齐,issue #91 的 fail-closed 不放松):

    * ≥2 个价点的标的**全部保留** —— ``pairwise_aligned_returns`` 默认
      ``min_overlap=30`` 会剔除观测不足的标的,而 builder 对「协方差缺少
      信号标的」同样 fail-closed,直接透传会把秩亏拒绝变成缺标的拒绝。
      这里先把全部标的预对齐到全池最短公共窗口(保持旧 min-length 语义,
      等长序列下估计器内部对齐是 no-op),再以 ``min_observations=2`` 喂
      估计器,产物 ``tickers`` 覆盖全部输入标的;
    * 标的 < 2 个或公共窗口观测 < 2 期返回 ``None``,由组合流水线按
      fail_closed 拒绝(风险贡献硬约束启用时缺协方差必须失败);
    * 旧实现按 ``values[index-1] != 0`` 跳过零前价跳点,各标的 returns
      长度不齐(ragged → ``np.asarray`` 出 object 数组);现在零前价跳点
      以 0.0 收益占位,全部序列严格等长。

    零方差(全常数)序列 fail-visible:计数 + 最多 10 个样例以具名 warning
    打出,标的仍留在估计域内(Ledoit-Wolf 收缩 + PD 修复保证正定)。

    窗口表决排除「历史不足」标的(2026-09-13 事故):窗口只在**可估计
    标的**(≥31 个价点 → ≥30 期观测,与 ``MIN_OBS_FOR_FULL_COVARIANCE``
    对齐)上取最短;历史不足标的(含恰好 2 个价点的新上市标的)不参与窗口
    表决,以「中位方差 + 零相关」行保守并入估计域(矩阵扩展 + PD clip),
    具名 warning 可见。此前窗口 = 全池最短序列,全市场小市值池(bottom
    market_cap 选股天然纳入次新股)只要有一只 2-3 价点标的就把窗口压到
    2 期观测 → Ledoit-Wolf 收缩强度 → 1.0 → 个别标的样本方差 ~1e-10 →
    组合方差塌到 1e-9 以下 → builder「组合方差必须为正且有限」fail-closed
    拒整条 run(RR-aec3ca74 决策 79 取证:池内 3 价点标的把 n_obs 压到 2,
    持仓 600101.SH 方差 3.2e-10)。池内可估计标的不足 2 只时退化为旧
    min-length 语义;标的 < 2 个或公共窗口观测 < 2 期返回 ``None``,由
    组合流水线按 fail_closed 拒绝(风险贡献硬约束启用时缺协方差必须失败)。
    """
    import numpy as np

    from finboard_backtest.portfolio import estimate_covariance

    layout = _covariance_price_layout(price_series)
    if layout is None:
        return None
    window = layout.window
    n_obs = window - 1

    returns_by_ticker: dict[str, npt.NDArray[np.float64]] = {}
    degenerate: list[str] = []
    for symbol, series_returns in _covariance_returns(price_series, layout):
        if float(np.var(series_returns)) == 0.0:
            degenerate.append(symbol)
        returns_by_ticker[symbol] = series_returns
    if degenerate:
        # fail-visible 不 fail-closed:常数序列不剔除(Ledoit-Wolf 收缩 +
        # PD 修复保证矩阵正定),只把退化可见化。
        logger.warning(
            "research_run.covariance_degenerate_symbols",
            count=len(degenerate),
            samples=degenerate[:10],
            n_observations=n_obs,
        )
    estimate = estimate_covariance(
        returns_by_ticker, min_observations=2, use_trace_error_bound=use_trace_error_bound,
    )
    # 退化标的可能同时落在可估计组(价点足够但序列恒定):取并集去重,避免
    # tickers 出现重复行(builder 覆盖校验会把重复判为坏矩阵)。
    imputed = sorted(set(layout.short_history) | set(degenerate))
    if imputed:
        estimate = _impute_unestimable_assets(
            estimate, imputed, use_trace_error_bound=use_trace_error_bound,
        )
        logger.warning(
            "research_run.covariance_short_history_symbols",
            count=len(imputed),
            samples=sorted(imputed)[:10],
            n_observations=n_obs,
            window_points=window,
            imputed_variance=float(np.median(np.diag(estimate.matrix))),
            min_points=layout.min_points,
        )
    return estimate


def _timed_covariance(
    price_series: Mapping[str, Sequence[float]], stage: str, *,
    use_trace_error_bound: bool = False,
) -> CovarianceEstimate | None:
    started, cpu_started = perf_counter(), thread_time()
    try:
        return _estimate_covariance(price_series, use_trace_error_bound=use_trace_error_bound)
    finally:
        record_stage_timing(stage, started, cpu_started=cpu_started)


def _validate_skipped_covariance(
    price_series: Mapping[str, Sequence[float]], layout: _CovariancePriceLayout,
) -> None:
    """复核被跳过的候选池输入,在诊断中注明没有候选池估计矩阵。"""
    import numpy as np

    started = perf_counter()
    try:
        degenerate: list[str] = []
        # 极端波动回退原估计器处理,避免把样本方差尚可表示而其平方溢出的输入视作正常。
        variance_limit = math.sqrt(np.finfo(np.float64).max) / len(layout.estimable) ** 2
        for symbol, values in _covariance_returns(price_series, layout):
            variance = float(np.var(values))
            if not math.isfinite(variance) or variance >= variance_limit:
                # 原估计器允许少量 NaN,共同观测不足或矩阵计算失败时抛出原异常。
                _timed_covariance(price_series, "initial_covariance")
                return
            if variance == 0.0:
                degenerate.append(symbol)
        if degenerate:
            logger.warning(
                "research_run.covariance_degenerate_symbols",
                count=len(degenerate), samples=degenerate[:10],
                n_observations=layout.window - 1, scope="candidate_pool", estimated=False,
            )
        imputation_candidates = sorted(set(layout.short_history) | set(degenerate))
        if imputation_candidates:
            logger.warning(
                "research_run.covariance_short_history_symbols",
                count=len(imputation_candidates), samples=imputation_candidates[:10],
                n_observations=layout.window - 1, window_points=layout.window,
                min_points=layout.min_points, scope="candidate_pool", estimated=False,
            )
    finally:
        record_stage_timing("skipped_candidate_covariance_validation", started)


def _defer_candidate_covariance(
    price_series: Mapping[str, Sequence[float]],
    *,
    use_trace_error_bound: bool = False,
) -> DeferredCovariance | None:
    layout = _covariance_price_layout(price_series)
    if layout is None:
        return None
    return DeferredCovariance(
        frozenset((*layout.estimable, *layout.short_history)),
        partial(
            _timed_covariance, price_series, "initial_covariance",
            use_trace_error_bound=use_trace_error_bound,
        ),
        partial(_validate_skipped_covariance, price_series, layout),
    )


def _impute_unestimable_assets(
    estimate: CovarianceEstimate,
    symbols: Sequence[str],
    *,
    use_trace_error_bound: bool = False,
) -> CovarianceEstimate:
    """把无法估计风险的标的以「中位方差 + 零相关」并入估计(2026-09-13)。

    覆盖两类:(1) 历史不足(价点数 < 最小估计窗口;样本方差是 2-3 期噪声,
    甚至 ~1e-10);(2) 零方差退化序列(Ledoit-Wolf 目标矩阵对 ``std=0``
    的 ``std_safe=1.0`` 替换会给出与真实尺度无关的方差)。两者都必须留在
    ``tickers`` 内 —— builder 的信号标的覆盖校验与风险贡献投影的目标覆盖
    校验都按 ``tickers`` 判定。

    方差取估计矩阵的**中位对角**(同池真实尺度),相关性置零:既不把它们
    当无风险资产(零方差行会让风险贡献投影放行任意权重、组合方差塌到
    1e-9 以下触发「组合方差必须为正且有限」fail-closed),也不虚构相关性
    (零相关下单标的风险占比偏大 → 风险贡献上限更紧,方向保守)。
    矩阵经 ``_ensure_positive_definite`` clip 保持正定过校验。
    """
    import numpy as np

    from finboard_backtest.portfolio.covariance import _estimate_from_covariance_matrix

    median_variance = float(np.median(np.diag(estimate.matrix)))
    if not np.isfinite(median_variance) or median_variance <= 0.0:
        # 估计矩阵本身已退化(全零方差等):退化为 clip 下限,保持 PD 语义。
        median_variance = PSD_FLOOR_VARIANCE
    merged = sorted({*estimate.tickers, *symbols})
    size = len(merged)
    matrix = np.zeros((size, size), dtype=np.float64)
    position = {ticker: index for index, ticker in enumerate(merged)}
    source = [position[ticker] for ticker in estimate.tickers]
    matrix[np.ix_(source, source)] = estimate.matrix
    imputed_index = [position[ticker] for ticker in symbols]
    matrix[imputed_index, imputed_index] = median_variance
    return _estimate_from_covariance_matrix(
        matrix,
        tickers=merged,
        shrinkage=estimate.shrinkage,
        n_observations=estimate.n_observations,
        method=estimate.method,
        use_trace_error_bound=use_trace_error_bound,
    )


def single_shot_snapshot_gate_error(
    *,
    strategy_kind: str,
    required_factor_sources: Collection[str],
    frozen_snapshot_count: int,
    parameters: Mapping[str, object],
) -> str | None:
    """入队期 single_shot 缺快照校验:返回拒绝原因,放行返回 None(issue #203)。

    REST 与 MCP 入队共用本口径(报错文案单一来源,不双份漂移):

    * multi_period(显式声明 decision_schedule)不要求预建快照 —— 价格因子按发布每期重算,
      基本面因子仍 PIT 取自冻结快照/研究数据发布;
    * 未声明日历即 single_shot,其决策时点**只能**来自冻结因子快照:依赖
      因子输入或可执行(multi_factor)的策略缺快照时入队秒级拒绝,报错附
      ``execution_mode`` 与缺失因子源,不再等执行期才失败;
    * 其余 kind 由 worker 报 not_implemented,这里不拦截以免遮蔽真正根因。
    """
    if resolve_decision_schedule(parameters) is not None:
        return None
    if frozen_snapshot_count > 0:
        return None
    sources = sorted(required_factor_sources)
    if sources:
        return (
            "execution_mode=single_shot(未声明 parameters.decision_schedule):"
            f"策略依赖因子输入 {sources} 但未冻结 factor_snapshot_ids。"
            "请提供覆盖上述因子源的特征快照,或显式声明 "
            "parameters.decision_schedule 走多期回放"
            "(多期仅价格因子按发布每期重算,基本面因子仍需冻结快照/研究数据发布提供)"
        )
    if strategy_kind in SIGNAL_ENGINE_STRATEGY_KINDS:
        return (
            "execution_mode=single_shot(未声明 parameters.decision_schedule):"
            "该路径的决策时点只能来自冻结因子快照,但 factor_snapshot_ids 为空。"
            "请冻结至少一份特征快照,或声明 parameters.decision_schedule"
            " 走多期回放"
        )
    if strategy_kind == "user_code":
        # issue #218:user_code 的 decide 数据面来自冻结发布,决策时点与
        # 信号引擎同口径 —— single_shot 取快照 decision_at,缺快照即无决策日。
        return (
            "execution_mode=single_shot(未声明 parameters.decision_schedule):"
            "user_code 策略该路径的决策时点只能来自冻结因子快照,但 "
            "factor_snapshot_ids 为空。请声明 parameters.decision_schedule"
            "走多期回放(decide 每期从冻结发布重算),"
            "或冻结至少一份特征快照以提供决策时点"
        )
    return None


def _multi_period_resolvable_features(
    *,
    research_release_kinds: Collection[object],
    snapshot_feature_names: Collection[str],
) -> frozenset[str]:
    """multi_period 执行期 ``identity`` 节点可解析的数据源集合。

    与 :func:`build_decision_load_contexts` 的实际供给一致:每期价格重算的
    标准价格特征、``close``(价格序列特殊分支)、attached 研究数据发布
    派生的特征(daily_metrics / financial_indicators)与冻结快照观测。
    """
    names: set[str] = set(STANDARD_PRICE_FEATURE_NAMES)
    names.add("close")
    names.update(research_release_derived_features(research_release_kinds))
    names.update(snapshot_feature_names)
    return frozenset(names)


def multi_period_feature_gate_error(
    *,
    identity_sources: Collection[str],
    parameters: Mapping[str, object],
    research_release_kinds: Collection[object],
    snapshot_feature_names: Collection[str] = (),
) -> str | None:
    """入队期 multi_period 特征可用性校验:拒绝原因或 None(放行,issue #253)。

    REST 与 MCP 入队共用本口径(#186/#203 风格):multi_period(显式声明
    ``decision_schedule``)的财务 / 自定义因子只能来自 attached 研究数据
    发布或冻结快照,此前「identity 节点缺少数据源」拖到执行期才爆 —— run
    已排队、worker 已开跑。本门控在入队秒级判定:规格 identity 源 ⊆ 多期
    可解析集合,否则具名缺失特征与所需发布 kind。single_shot 不受影响
    (决策时点与特征全部来自快照,由 :func:`single_shot_snapshot_gate_error`
    把关);非法声明值由 ``ResearchRunQueueIn`` schema 拒绝,这里不重复拦。
    """
    schedule = resolve_decision_schedule(parameters)
    if schedule is None:
        return None
    resolvable = _multi_period_resolvable_features(
        research_release_kinds=research_release_kinds,
        snapshot_feature_names=snapshot_feature_names,
    )
    missing = sorted(set(identity_sources) - resolvable)
    if not missing:
        return None
    feature_to_kinds: dict[str, list[str]] = {}
    for kind_value, names in RESEARCH_RELEASE_FEATURE_NAMES.items():
        for name in names:
            feature_to_kinds.setdefault(name, []).append(kind_value)
    lines: list[str] = []
    no_provider: list[str] = []
    for feature in missing:
        kinds = feature_to_kinds.get(feature)
        if kinds:
            lines.append(f"{feature} 需要 {' / '.join(kinds)} 研究数据发布")
        else:
            no_provider.append(feature)
    if no_provider:
        lines.append(
            f"{no_provider} 无任何发布 kind 可提供:多期仅重算标准价格特征 "
            f"({', '.join(sorted(STANDARD_PRICE_FEATURE_NAMES))}),close 来自"
            "行情;请改用标准价格特征或移除该节点"
        )
    attached = sorted(str(getattr(kind, "value", kind)) for kind in research_release_kinds)
    return (
        f"execution_mode=multi_period(已声明 decision_schedule={schedule.kind}):"
        f"策略引用的特征 {sorted(missing)} 无法由当前冻结发布派生,多期回放"
        "执行期将报「identity 节点缺少数据源」。"
        f"缺失特征所需数据源: {'; '.join(lines)}。"
        f"当前冻结的发布 kind: {attached}。"
        "请在策略验证计划 dataset_release_ids 中附加所需发布后重新入队。"
    )


def _period_bucket(day: date, frequency: str) -> tuple[int, int]:
    """交易日所属周期桶:(year, month) 或 (year, quarter)。"""
    if frequency == "monthly":
        return day.year, day.month
    if frequency == "quarterly":
        return day.year, (day.month - 1) // 3 + 1
    raise ValueError(f"未知调仓频率: {frequency}")


def _derive_decision_dates(
    trading_days: Sequence[date],
    schedule: DecisionSchedule,
) -> list[date]:
    """从发布交易日历推导决策日(issue #361 泛化 #183 的 monthly/quarterly)。

    纯函数(确定性重放的单一事实来源,manifest 冻结 schedule 原文):

    * ``daily`` —— 每个交易日;
    * ``weekly`` —— 每个 ISO 周的**最后一个交易日**(周内跳过周末/休市,
      交易日历本身已排除非交易日);
    * ``monthly`` / ``quarterly`` —— 每月 / 每季最后一个交易日(#183 既有
      语义,逐值不变);
    * ``custom`` —— ``schedule.dates`` 原样(入队期已校验 ⊆ 发布交易日且
      升序去重;此处对不在交易日历的日期 fail-closed,防御手工构造的
      manifest)。

    所有 kind 统一应用「决策日之后必须存在下一交易日」过滤:成交发生在
    决策后的下一交易日,发布末尾交易日之后的期次无法成交,直接排除。
    """
    days = sorted(set(trading_days))
    if not days:
        return []
    if schedule.kind == "daily":
        selected = days
    elif schedule.kind == "weekly":
        week_ends: dict[tuple[int, int], date] = {}
        for day in days:
            iso = day.isocalendar()
            week_ends[(iso[0], iso[1])] = day
        selected = sorted(week_ends.values())
    elif schedule.kind in ("monthly", "quarterly"):
        period_ends: dict[tuple[int, int], date] = {}
        for day in days:
            period_ends[_period_bucket(day, schedule.kind)] = day
        selected = sorted(period_ends.values())
    else:  # custom
        calendar = set(days)
        invalid = [day for day in schedule.dates if day not in calendar]
        if invalid:
            preview = ", ".join(day.isoformat() for day in invalid[:5])
            raise ValueError(
                "decision_schedule.custom 声明的日期不在发布交易日历中"
                f"(首个 {len(invalid)} 个: {preview})。custom dates 必须"
                "⊆ 发布交易日且为有效交易日;请修正 decision_schedule.dates"
                " 后重新入队"
            )
        selected = list(schedule.dates)
    last_day = days[-1]
    return [day for day in selected if day < last_day]


async def _derive_schedule_decision_days(
    provider: FrozenReleaseProvider,
    schedule: DecisionSchedule,
    *,
    trading_days_loader: TradingDaysLoader | None = None,
    market_session_policy: bool = False,
) -> list[tuple[datetime, str | None]]:
    """从发布交易日历推导多期回放的决策时点(issue #361 泛化)。

    决策日推导全部委托 :func:`_derive_decision_dates`(四频 + custom 同一
    实现);新版在日线发布的上海时间 15:30 截止,``factor_snapshot_id`` 恒为
    ``None``(决策日与 features 由管线按冻结发布重算,不绑定单一快照)。
    成交发生在决策后的下一交易日,因此发布末尾没有后续交易日的期次不产生
    决策(该期无法成交,fail-closed 语义下直接排除)。
    """
    calendar = await _release_trading_days(
        provider, trading_days_loader=trading_days_loader
    )
    if not calendar:
        raise ValueError("发布无可用行情,无法推导多期决策时点")
    days = _derive_decision_dates(calendar, schedule)
    if market_session_policy:
        from finboard_data.releases import d1_available_at
        from finboard_shared.types import Market

        return [(d1_available_at(Market.A_SHARE, day), None) for day in days]
    return [(datetime.combine(day, time(15, 0), tzinfo=UTC), None) for day in days]


async def enqueue_trading_days(
    *,
    bars_release_id: str,
    bars_release_checksum: str,
    release_root: str | Path,
    trading_days_loader: TradingDaysLoader | None = None,
) -> list[date]:
    """入队期读取 bars 主发布交易日历(issue #361,REST+MCP 共用)。

    复用 #334 的多点采样并集日历 + 间隙哨兵(``_release_trading_days``);
    ``trading_days_loader``(#396,可选)提供 trade_cal DB 日历时 DB 优先。
    供 custom dates ⊆ 发布交易日校验与 u_ 因子 series 覆盖检查的决策日推
    导消费。发布文件不可读 / 校验失败原样上抛,由调用方渲染入队错误
    (不吞错)。注意:未提供 loader 的调用方(现状)走 bar 并集 —— 并集
    ⊆ 市场日历,校验方向保守(入队通过的日期执行期必然存在)。
    """
    from finboard_data.releases import FrozenReleaseProvider

    provider = FrozenReleaseProvider(
        release_root=Path(release_root),
        release_id=bars_release_id,
        expected_checksum=bars_release_checksum,
    )
    return await _release_trading_days(
        provider, trading_days_loader=trading_days_loader
    )


def decision_schedule_dates_gate_error(
    schedule: DecisionSchedule,
    trading_days: Sequence[date],
) -> str | None:
    """custom dates ⊆ 发布交易日校验(入队期,REST+MCP 共用,issue #361)。"""
    if schedule.kind != "custom":
        return None
    calendar = set(trading_days)
    missing = [day for day in schedule.dates if day not in calendar]
    if not missing:
        return None
    preview = ", ".join(day.isoformat() for day in missing[:10])
    more = f"(共 {len(missing)} 天,仅列前 10)" if len(missing) > 10 else ""
    return (
        f"decision_schedule.custom 声明的日期不在发布交易日历中"
        f"(decision_schedule_dates_not_trading_days):{more} {preview}。"
        "custom dates 必须是发布区间内的有效交易日(升序去重已在 schema "
        "校验);请对照发布交易日历修正 dates 后重新入队"
    )


def enqueue_decision_dates(
    *,
    parameters: Mapping[str, object],
    trading_days: Sequence[date],
) -> list[date]:
    """入队期按声明推导决策日(issue #361,供 u_ 因子 series 覆盖检查)。

    与执行期 :func:`_derive_schedule_decision_days` 消费同一推导实现
    (:func:`_derive_decision_dates`),single_shot / 未声明日历返回空列表。
    非法声明值抛 ``ValueError``(入队侧 schema 先行拦截,此处防御)。
    """
    schedule = resolve_decision_schedule(parameters)
    if schedule is None:
        return []
    return _derive_decision_dates(trading_days, schedule)


async def _earliest_feasible_decision_start(
    provider: FrozenReleaseProvider,
    *,
    trading_days_loader: TradingDaysLoader | None = None,
) -> date | None:
    """动量类价格特征可用的最早决策日(#368 方案 A,best effort)。

    判定与 :func:`build_price_feature_snapshot` 的不足判定同源:决策日须为
    发布交易日历上第 ``DEFAULT_MOMENTUM_LOOKBACK + 1`` 个交易日(0 基下标
    ``>=`` lookback;不足回看时全部标的都算不出动量,观测为空即被拒绝)。
    日历读取失败返回 None——错误提示降级为原文,不掩盖原始异常。
    """
    from finboard_backtest.factor_lab import DEFAULT_MOMENTUM_LOOKBACK

    try:
        days = await _release_trading_days(provider, trading_days_loader=trading_days_loader)
    except Exception:
        return None
    if len(days) > DEFAULT_MOMENTUM_LOOKBACK:
        return days[DEFAULT_MOMENTUM_LOOKBACK]
    return None


def _benchmark_only_symbols(
    provider: FrozenReleaseProvider,
    exempt: frozenset[str] = frozenset(),
) -> frozenset[str]:
    """发布中基准专用(index / futures 主连)标的符号集(issue #380)。

    与候选池(``_build_candidates_and_lots``)共用 :func:`is_benchmark_only_instrument`
    同一谓词,两阶段口径一致;``explicit_symbols`` 显式声明的标的豁免
    (#254/#299 声明域优先——显式引用如指数动量特征是用户明确意图,
    但其不可撮合属性不变,依旧进不了候选池与目标仓位)。
    """
    return frozenset(
        inst.code
        for inst in provider.release.instruments
        if inst.code not in exempt and is_benchmark_only_instrument(inst)
    )


def _exclude_benchmark_only_features(
    features: tuple[FeatureValue, ...],
    provider: FrozenReleaseProvider,
    manifest: ResearchRunManifest,
) -> tuple[FeatureValue, ...]:
    """把信号引擎特征截面收窄到发布可交易域(issue #380)。

    基准 / 主连按设计「不进候选池、不可撮合」,其特征观测进截面只会污染
    rank_top / rank_bottom 的排名分母(universe 阶段已排除,此前 feature /
    signal 阶段没同步,截面从 40 涨到 51 后 rank 边界滑动曾把无信号持仓经
    再平衡带保留进目标仓位触发 hard_constraint_rejected)。逐期重算路径已在
    :func:`_compute_period_features` 源头收窄,这里对冻结快照 / 研究发布观测
    兜底(single_shot 与 multi_period 统一)。只影响信号引擎消费面;后台
    快照任务仍忠实记录发布全量观测,存量快照 checksum 零漂移。
    """
    exempt = frozenset(manifest.strategy_spec.universe.explicit_symbols or ())
    banned = _benchmark_only_symbols(provider, exempt)
    scope = manifest.scoped_execution_symbols
    if not banned and scope is None:
        return features
    kept = tuple(item for item in features
                 if item.symbol not in banned and (scope is None or item.symbol in scope))
    excluded = sorted({item.symbol for item in features} & banned)
    if excluded:
        logger.debug(
            "research_run.benchmark_features_excluded",
            count=len(excluded),
            symbols=excluded[:20],
            message="基准专用标的特征观测不进信号排名截面",
        )
    return kept


async def _compute_period_features(
    provider: FrozenReleaseProvider,
    manifest: ResearchRunManifest,
    decision_at: datetime,
    release_id: str,
    *,
    process_pool: PriceFeatureProcessPool | None = None,
    close_histories: Mapping[str, SymbolCloseHistory | None] | None = None,
    price_precompute: PriceFeaturePrecompute | None = None,
    trading_days_loader: TradingDaysLoader | None = None,
) -> tuple[FeatureValue, ...]:
    """按单个决策时点从冻结发布重算价格特征(issue #183)。

    ``close_histories``(#450 追续)非空时价格特征直接从 close 矩阵切片
    计算(:func:`build_price_feature_snapshot_from_close_matrix`),跳过进程
    池逐标的整文件重读;矩阵缺失标的在函数内回退 provider 读取,产出与池
    路径逐值一致。

    复用 ``build_price_feature_snapshot``(与 feature_snapshot 任务同一实现,
    避免双源漂移):PIT 门控读取各标的收盘价,计算 momentum / volatility_Nd /
    downside_volatility,并把观测映射为 ``FeatureValue``(来源绑定冻结 release)。
    冻结因子快照里的基本面特征(如 pb)由 ``FrozenInputLoader`` 另行 PIT 加载,
    两者在 ``build_decision_inputs`` 合并。

    issue #288:``process_pool`` 非空且未损坏时,特征计算在常驻 spawn 进程池
    执行(结果与进程内协程路径逐值相等);池中途损坏(BrokenProcessPool,
    进程被杀 / OOM / pickle 断裂)对本期**具名降级**为进程内协程路径重算一次
    —— 池只是性能优化,不改变结果语义;重算再失败则原样抛(真实数据 /
    代码问题,不吞)。worker 内的业务异常(如数据不足)不是池异常,原样抛。
    """
    from concurrent.futures.process import BrokenProcessPool

    from finboard_backtest.factor_lab import (
        DEFAULT_MOMENTUM_LOOKBACK,
        FactorAnalysisError,
        build_price_feature_snapshot,
    )
    from finboard_backtest.research_run.frozen_loader import (
        build_price_feature_snapshot_from_close_matrix,
    )

    async def _data_error(exc: FactorAnalysisError) -> ValueError:
        # issue #368 方案 A:保持 fail-closed,报错具名最早可行决策起点
        # (best effort,日历读不出时降级为原文),拒绝语义零变化。
        earliest = await _earliest_feasible_decision_start(
            provider, trading_days_loader=trading_days_loader
        )
        hint = ""
        if earliest is not None:
            hint = (
                f";动量类价格特征需发布内前 {DEFAULT_MOMENTUM_LOOKBACK + 1} "
                f"个交易日收盘,最早可行决策起点 {earliest.isoformat()}"
                "(请将决策窗口起点后移到该日或之后)"
            )
        return ValueError(
            f"决策时点 {decision_at.date().isoformat()} 无法从发布重算价格特征"
            f"(通常发布起点历史不足): {exc}{hint}"
        )

    if price_precompute is not None:
        # 成功查表时无需再按发布逐标的重建范围。
        values = price_precompute.feature_values(decision_at, release_id)
        if values:
            return values
        # 空集回落原路径,保持「数据不足」的具名报错。
    explicit_symbols = manifest.strategy_spec.universe.explicit_symbols
    if explicit_symbols:
        symbols_argument: tuple[str, ...] | None = tuple(explicit_symbols)
    else:
        # issue #380:未声明 explicit_symbols 时特征截面收窄到发布可交易域——
        # 基准 / 主连(index/futures)不进候选池、不可撮合,其价格特征进截面
        # 只会污染 rank_top/rank_bottom 的排名分母;与候选池
        # (_build_candidates_and_lots)同一谓词,universe 与 feature/signal
        # 两阶段口径对齐。
        symbols_argument = tuple(
            inst.code
            for inst in provider.release.instruments
            if not is_benchmark_only_instrument(inst)
        )
    scope = manifest.scoped_execution_symbols
    if scope is not None and symbols_argument is not None:
        symbols_argument = tuple(symbol for symbol in symbols_argument if symbol in scope)
    if close_histories:
        # issue #450 追续:close 矩阵已构建时直接切片算价格特征,跳过进程池
        # 逐标的整文件重读(全市场 x 多期的主要加载成本);矩阵缺失标的在
        # 内部回退 provider 读取,产出与池路径逐值一致。
        assert symbols_argument is not None  # 上述两分支必赋具体元组
        try:
            matrix_snapshot = await build_price_feature_snapshot_from_close_matrix(
                histories=close_histories,
                provider=provider,
                decision_at=decision_at,
                code_version=manifest.code_version,
                symbols=symbols_argument,
            )
        except FactorAnalysisError as exc:
            raise await _data_error(exc) from exc
        return _period_feature_values(matrix_snapshot, release_id)
    if process_pool is not None and not process_pool.broken:
        try:
            pool_snapshot = await build_price_feature_snapshot(
                provider=provider,
                decision_at=decision_at,
                code_version=manifest.code_version,
                # issue #254:声明 explicit_symbols 时只重算声明域——universe
                # 过滤域之外的价格特征无消费方,发布全市场重算是纯开销。
                symbols=symbols_argument,
                process_workers=process_pool.worker_count,
                process_executor=process_pool.executor,
            )
        except BrokenProcessPool as exc:
            # 池只是性能优化:损坏对本期与后续期具名降级,不炸 run。
            process_pool.mark_broken()
            logger.warning(
                "research_run.process_pool_degraded",
                stage="execute",
                decision_at=decision_at.date().isoformat(),
                release_id=release_id,
                error=str(exc),
                message="常驻特征计算进程池损坏,本期及后续期降级为进程内协程路径重算",
            )
        except FactorAnalysisError as exc:
            raise await _data_error(exc) from exc
        else:
            return _period_feature_values(pool_snapshot, release_id)
    try:
        snapshot = await build_price_feature_snapshot(
            provider=provider,
            decision_at=decision_at,
            code_version=manifest.code_version,
            symbols=symbols_argument,
        )
    except FactorAnalysisError as exc:
        raise await _data_error(exc) from exc
    return _period_feature_values(snapshot, release_id)


def _period_feature_values(
    snapshot: FeatureSnapshot,
    release_id: str,
) -> tuple[FeatureValue, ...]:
    """把价格特征快照观测映射为 ``FeatureValue``(两种执行路径共用,零漂移)。

    issue #454(对象税预构建):``source_artifact_ids`` 全期共享同一元组实例、
    值相等的 ``available_at`` 共享同一 datetime 实例(键含 tzinfo,保证时区
    表示逐位一致)——全市场 75 期 x ~15k 观测 ≈ 110 万个 FeatureValue,此前
    每实例各配一个 ``(release_id,)`` 元组与各自的 post-pickle datetime 副本;
    共享后字段逐值相等(:data:`FeatureValue` 契约与校验不变,外部构造路径
    照常逐实例校验),内存与纯 Python 构造开销同步下降。
    """
    artifact_ids = (release_id,)
    # (tzinfo, value) → 共享实例;datetime 相等对跨时区同瞬间也为 True,
    # 键带 tzinfo 避免把 +08:00 实例替换成 UTC 实例这类表示漂移。
    shared_available_at: dict[tuple[object, datetime], datetime] = {}
    values: list[FeatureValue] = []
    for observation in snapshot.observations:
        available_at = observation.available_at
        key = (available_at.tzinfo, available_at)
        shared = shared_available_at.get(key)
        if shared is None:
            shared_available_at[key] = available_at
            shared = available_at
        values.append(
            FeatureValue(
                symbol=observation.symbol,
                feature_id=observation.feature_name,
                value=observation.value,
                source_artifact_ids=artifact_ids,
                available_at=shared,
            )
        )
    return tuple(values)


async def _market_close_map(
    provider: FrozenReleaseProvider,
    symbols: Sequence[str],
) -> dict[str, dict[date, Decimal]]:
    """读取各标的全区间收盘价映射(非 PIT;收盘价在当日收盘即公开)。

    issue #287:逐 symbol 串行改 ``asyncio.gather`` + 信号量;异常按输入
    顺序抛出,与串行实现逐值一致。
    """
    semaphore = asyncio.Semaphore(8)

    async def _fetch(code: str) -> dict[date, Decimal]:
        from finboard_data.releases import FrozenReleaseProvider
        from finboard_shared.types import BarPeriod

        async with semaphore:
            symbol = _symbol_from_release(provider, code)
            release = provider.release
            if isinstance(provider, FrozenReleaseProvider) and release.period is BarPeriod.D1:
                # 权益计算沿用 Decimal 收盘价。日线仅解码 timestamp / close。
                points = await provider.fetch_point_in_time_prices(
                    symbol,
                    release.period,
                    release.start_date,
                    release.end_date,
                    decision_at=datetime.max.replace(tzinfo=UTC),
                    adjust=release.adjustment,
                )
                return {point.timestamp.date(): point.close for point in points}
            bars = await provider.fetch_bars(
                symbol,
                release.period,
                release.start_date,
                release.end_date,
                adjust=release.adjustment,
            )
        return {bar.timestamp.date(): bar.close for bar in bars}

    results = await asyncio.gather(*(_fetch(code) for code in symbols), return_exceptions=True)
    fetched: dict[str, dict[date, Decimal]] = {}
    for code, result in zip(symbols, results, strict=True):
        if isinstance(result, BaseException):
            raise result
        fetched[code] = result
    return fetched


async def build_daily_equity_curve(
    provider: FrozenReleaseProvider,
    manifest: ResearchRunManifest,
    decisions: Sequence[DecisionLedgerView],
    *,
    trading_days_loader: TradingDaysLoader | None = None,
) -> tuple[EquityPoint, ...]:
    """决策间每日 mark-to-market 权益曲线(issue #183)。

    以每次成交的执行日为账本切换边界,执行日之间只随行情波动:
    ``equity(d) = cash + Σ qty_i * close_i(d) * multiplier_i``;未建仓阶段
    权益 = 初始资金。覆盖发布交易日历的全部交易日;期末持仓按最后行情持续
    计值(纯回放不强制平仓)。
    边界:纯离线研究域,只读冻结发布,不连 broker / 不下单。
    issue #473:``decisions`` 只消费账本视图(fills 执行日 / positions /
    ``ledger.cash``),完整 bundle 与落库后驻留的 ``DecisionLedgerRecord``
    (适配器 ``collected`` 列表,#463 起为瘦形态、#473 起为账本级记录)皆可。
    """
    from bisect import bisect_right

    calendar = await _release_trading_days(provider, trading_days_loader=trading_days_loader)
    from finboard_backtest.research_run.window import research_window

    window = research_window(manifest.parameters)
    if window is not None:
        calendar = [d for d in calendar if window["decision_start"] <= d <= window["valuation_end"]]
    if not calendar:
        return ()
    segments: list[tuple[date, Decimal, dict[str, tuple[Decimal, Decimal]]]] = []
    for decision in decisions:
        if not decision.fills:
            continue
        execution_date = decision.fills[0].filled_at.date()
        positions: dict[str, tuple[Decimal, Decimal]] = {}
        for position in decision.positions:
            if position.quantity <= 0 or position.market_price <= 0:
                continue
            multiplier = position.market_value / (position.quantity * position.market_price)
            positions[position.symbol] = (position.quantity, multiplier)
        segments.append((execution_date, decision.ledger.cash, positions))
    segments.sort(key=lambda item: item[0])

    held_symbols = sorted({symbol for _, _, positions in segments for symbol in positions})
    started = perf_counter()
    closes_by_symbol = await _market_close_map(provider, held_symbols)
    record_stage_timing("equity_market_read", started)
    # 每标的预排好日期键,停牌日用最近历史收盘承载。
    sorted_days: dict[str, list[date]] = {
        symbol: sorted(days) for symbol, days in closes_by_symbol.items()
    }

    points: list[EquityPoint] = []
    segment_index = 0
    for day in calendar:
        while segment_index + 1 < len(segments) and segments[segment_index + 1][0] <= day:
            segment_index += 1
        if not segments or segments[segment_index][0] > day:
            points.append(EquityPoint(trade_date=day, equity=manifest.initial_capital))
            continue
        cash, positions = segments[segment_index][1], segments[segment_index][2]
        equity = cash
        for symbol, (quantity, multiplier) in positions.items():
            days = sorted_days.get(symbol)
            if not days:
                continue
            index = bisect_right(days, day) - 1
            if index < 0:
                continue
            equity += quantity * closes_by_symbol[symbol][days[index]] * multiplier
        points.append(EquityPoint(trade_date=day, equity=equity))
    return tuple(points)


def _spec_universe_candidates(
    instruments: Sequence[ReleasedInstrument],
    context: LoadedDecisionContext,
    features_by_source: Mapping[str, Mapping[str, float]],
    *,
    decision_session_only: bool = False,
    history_coverage: Mapping[str, float] | None = None,
) -> tuple[SpecUniverseCandidate, ...]:
    """把发布标的映射为 ``UniverseSpec`` 候选(近似字段见函数体)。

    字段近似:listing_days 来自 list_date;price 来自决策日 close;``is_st``
    按发布 instruments 的 ``name_history`` 区间取决策日名称 PIT 判定
    (issue #213,无覆盖区间回退当前名称近似);``market_cap`` 来自
    daily_metrics 的特征观测。

    新清单按决策日可见的全天停牌记录判定。历史清单保留 #396 的发布期
    静态近似口径,以便重放。

    ``instruments`` 由调用方按 ``explicit_symbols`` 收窄(issue #254)。
    """
    candidates: list[SpecUniverseCandidate] = []
    decision_date = context.business_date
    for instrument in instruments:
        if not instrument.ready:
            continue
        fields: dict[str, float | str | bool | None] = {
            name: by_symbol.get(instrument.code) for name, by_symbol in features_by_source.items()
        }
        price = context.prices.get(instrument.code)
        listing_days = 0
        if instrument.list_date is not None:
            listing_days = max(0, (decision_date - instrument.list_date).days)
        delisted = instrument.delist_date is not None and instrument.delist_date <= decision_date
        average_amount = fields.get("average_amount")
        market_cap = fields.get("market_cap")
        candidates.append(
            SpecUniverseCandidate(
                symbol=instrument.code,
                market=instrument.market,
                asset_class=instrument.asset_class,
                listing_days=listing_days,
                average_amount=(
                    float(average_amount) if isinstance(average_amount, (int, float)) else None
                ),
                price=price,
                market_cap=(float(market_cap) if isinstance(market_cap, (int, float)) else None),
                suspended=(
                    (not decision_session_only and instrument.suspended_sessions > 0)
                    or instrument.code in context.decision_suspended
                ),
                delisted=delisted,
                is_st=is_st_at_decision(instrument, decision_date),
                data_completeness=(
                    float(instrument.coverage_pct)
                    if history_coverage is None else history_coverage.get(instrument.code, 0.0)
                ),
                fields=fields,
            )
        )
    return tuple(candidates)


def _apply_universe_filter(
    spec: ResearchStrategySpec,
    provider: FrozenReleaseProvider,
    context: LoadedDecisionContext,
    features_by_source: Mapping[str, Mapping[str, float]],
    *,
    annotate_st_coverage: bool = False,
    decision_session_only: bool = False,
    history_coverage: Mapping[str, float] | None = None,
    require_historical_st: bool = False,
) -> tuple[UniverseCandidate, ...]:
    """``UniverseSpec`` 过滤候选池(ranking / selection_limit / 排除规则)。

    issue #254:声明 ``explicit_symbols`` 时评估域收窄为 explicit ∩ 发布
    标的(与静态预检共用 ``explicit_symbol_domain``,两边一致);声明但
    发布中缺失的标的随降级 warning 具名声明,不静默。
    """
    domain, missing_explicit = explicit_symbol_domain(spec.universe, provider.release.instruments)
    if missing_explicit:
        logger.warning(
            "research_run.universe_explicit_symbol_missing",
            decision_date=context.business_date.isoformat(),
            missing_count=len(missing_explicit),
            missing_symbols=missing_explicit[:20],
            message="explicit_symbols 声明的标的不在发布 instruments 中,已按缺失处理",
        )
    pool = _spec_universe_candidates(
        domain, context, features_by_source, decision_session_only=decision_session_only,
        history_coverage=history_coverage,
    )
    if require_historical_st:
        eligible_for_context = {item.symbol for item in context.candidates}
        pool = tuple(item for item in pool if item.symbol in eligible_for_context)
    st_coverage: dict[str, str] = {}
    missing_st: set[str] = set()
    if (annotate_st_coverage or require_historical_st) and spec.universe.exclude_st:
        for instrument in domain:
            name, exact = name_at_decision(instrument, context.business_date)
            if not exact:
                st_coverage[instrument.code] = (
                    "st_name_pit_approximate" if name is not None else "st_name_missing"
                )
                if require_historical_st and stock_name_history_missing(instrument, context.business_date):
                    missing_st.add(instrument.code)
                    st_coverage[instrument.code] = "st_history_unavailable"
    decisions = explain_universe(
        spec.universe, tuple(item for item in pool if item.symbol not in missing_st)
    )
    by_symbol = {item.symbol: item for item in decisions}
    out: list[UniverseCandidate] = []
    for candidate in context.candidates:
        if candidate.symbol in missing_st:
            out.append(replace(candidate, included=False, reasons=("st_history_unavailable",)))
            continue
        decision = by_symbol.get(candidate.symbol)
        if decision is None:
            continue
        coverage = st_coverage.get(candidate.symbol)
        out.append(
            UniverseCandidate(
                symbol=candidate.symbol,
                included=decision.included,
                reasons=(*decision.reasons, coverage) if coverage else decision.reasons,
                asset_class=candidate.asset_class,
                market=candidate.market,
            )
        )
    return tuple(out)


def _runtime_available_features(
    spec: ResearchStrategySpec,
    features_by_source: Mapping[str, Mapping[str, float]],
) -> frozenset[str]:
    """运行时特征可解析集合 = 标准价格特征 + 规格 features + 本次观测特征。"""
    return resolvable_feature_names(
        feature_graph_sources=[
            node.source for node in spec.feature_graph.nodes if node.source is not None
        ],
        snapshot_feature_names=tuple(features_by_source),
    )


def _emit_universe_degradation_warnings(
    spec: ResearchStrategySpec,
    provider: FrozenReleaseProvider,
    features_by_source: Mapping[str, Mapping[str, float]],
    decision_at: datetime,
    *,
    market_session_policy: bool = False,
) -> None:
    """逐条声明「该过滤因缺元数据/特征未生效」的运行时 warning(issue #186)。"""
    for warning in universe_filter_warnings(
        spec.universe,
        provider.release.instruments,
        available_features=_runtime_available_features(spec, features_by_source),
        decision_date=decision_at.date(),
        market_session_policy=market_session_policy,
    ):
        logger.warning(
            "research_run.universe_filter_degraded",
            decision_date=decision_at.date().isoformat(),
            condition=warning.condition,
            field=warning.field,
            code=warning.code,
            message=warning.message,
        )


def _empty_pool_error_message(
    spec: ResearchStrategySpec,
    candidates: Sequence[UniverseCandidate],
    instruments: Sequence[object],
    features_by_source: Mapping[str, Mapping[str, float]],
    decision_at: datetime,
) -> str:
    """执行期空池错误的根因信息:排除统计 + 缺失字段名(issue #186 / #213)。

    issue #254:声明 ``explicit_symbols`` 时诊断域与过滤域一致收窄,
    ``list_date`` 缺失统计不再误报声明域之外的标的。
    """
    domain, missing_explicit = explicit_symbol_domain(spec.universe, instruments)
    reasons: Counter[str] = Counter()
    for candidate in candidates:
        reasons.update(candidate.reasons)
    stats = "、".join(f"{reason}={count}" for reason, count in sorted(reasons.items()))
    missing: set[str] = set()
    for reason in reasons:
        if reason.startswith(("missing_required_field:", "missing_ranking_field:")):
            missing.add(reason.split(":", 1)[1])
        elif reason == "missing_average_amount":
            missing.add("average_amount")
        elif reason == "missing_market_cap":
            missing.add("market_cap")
        elif reason == "listing_age_below_minimum" and any(
            getattr(item, "list_date", None) is None for item in domain
        ):
            missing.add("list_date")
        elif reason == "delisted":
            missing.add("delist_date")
        elif reason == "st_history_unavailable":
            missing.add("name_history (universe_st_history_missing)")
    missing_text = "、".join(sorted(missing)) if missing else "无"
    explicit_note = ""
    if spec.universe.explicit_symbols:
        explicit_note = (
            f"(explicit_symbols 声明 {len(spec.universe.explicit_symbols)} 个,"
            f"其中 {len(missing_explicit)} 个不在发布中)"
        )
    return (
        f"决策日 {decision_at.date().isoformat()} 候选池为空: "
        f"共 {len(candidates)} 个候选标的全部被过滤{explicit_note}。"
        f"排除统计: {stats or '无'};缺失字段: {missing_text}。"
        "请检查发布 instrument 元数据(list_date 等)与冻结特征是否齐备,"
        "或放宽 universe 过滤条件。"
    )


@dataclass(frozen=True, slots=True)
class DecisionLoadContext:
    """单个决策时点的机械加载结果 + 可信号化标的(issue #218 拆出)。

    ``build_decision_inputs``(multi_factor 信号引擎)与 ``user_code``
    沙箱策略适配器共用同一加载路径:决策日推导、PIT 特征、universe 过滤、
    价格序列与协方差;差异只在「信号」如何产生 —— 前者按 feature_graph
    求值,后者调沙箱 decide。快照 id 供信号锚定(single_shot)。
    """

    context: LoadedDecisionContext
    candidates: tuple[UniverseCandidate, ...]
    features: tuple[FeatureValue, ...]
    signalable: frozenset[str]
    price_series: dict[str, list[float]]
    covariance: CovarianceEstimate | None
    snapshot_id: str | None
    #: 决策日 close 序列按需读取回调(close 矩阵前缀切片,纯同步零 IO);
    #: 组合阶段协方差覆盖回退用(2026-09-13 事故修复,见
    #: ``portfolio_pipeline._covariance_with_target_coverage``)。None =
    #: 矩阵未启用 / stub provider,组合阶段行为与历史一致。
    close_series_provider: (
        Callable[[Sequence[str]], Mapping[str, Sequence[float]]] | None
    ) = None
    deferred_covariance: DeferredCovariance | None = None


#: 加载期分块大小(issue #288):分块内的期次并发 gather,分块之间顺序推进,
#: 结果按原始期序归位。取值权衡:足以让常驻特征进程池(默认 4 worker)与
#: 线程池并发读持续有活干(每期内部各自还有 8 并发读),又不至于让过多期的
#: 全市场上下文(候选 / 价格 / 特征快照)同时驻留;4 x 8 = 至多 32 个在途
#: 读取任务,由默认线程池上限自然钳制,不与 #287 的并发读无界叠加。
_DECISION_LOAD_CHUNK = 4


#: 加载期分块探针(issue #306,进度形态 #308):(done, total) → None。
#: ``done`` = 已完成加载的决策期数,``total`` = 推导出的决策期总数。
#: 实现方(:func:`build_run_interrupt_probe`,构造于 adapter 工厂、持有 DB
#: 会话)承担两件事:(1) 轮询 run status 与 job cancel_requested,发现外部
#: 打断即抛 :class:`ResearchRunInterruptedError`(coordinator 走既有
#: INTERRUPTED → job retry_waiting 自动重试路径);(2) 尽力而为把加载进度
#: ``research_run:decision_load k/N`` 写入 background_jobs 的 phase 字段。
#: 这里同时公布根据总期数算出的整次任务总量,保持已落库工件计数不动,让
#: worker 维护路径的「无进展检测」在加载期也有进展可判,正常长加载不被
#: 误杀,job 视图实时可见 k/N 推进。
LoadChunkProbe = Callable[[int, int], Awaitable[None]]


def build_run_cancel_probe(
    session_maker: async_sessionmaker[Any],
    run_id: str,
) -> Callable[[], Awaitable[None]]:
    """构造预计算段取消探针(#450 追续):只轮询不写进度。

    与 :func:`build_run_interrupt_probe` 同一判定(run 非 RUNNING /
    job cancel_requested 即抛 :class:`ResearchRunInterruptedError`),但
    **不写任何 phase/进度**——供 :func:`_make_precompute_ticker` 在预计算
    打点步长上调用,补齐预建段(3-5 分钟)的取消检查空白区。DB 会话按次
    开关,毫秒级只读查询。
    """

    async def _probe() -> None:
        from finboard_persistence import (
            BackgroundJobRepository,
            ResearchRunRepository,
        )

        async with session_maker() as session:
            row = await ResearchRunRepository(session).get(run_id)
            if row is None:
                raise ResearchRunInterruptedError(f"运行记录在加载期消失: {run_id}")
            if row.status == "cancelled":
                raise ResearchRunInterruptedError(f"运行已被取消(cancelled),中止加载: {run_id}")
            if row.status != "running":
                raise ResearchRunInterruptedError(
                    f"运行状态已变为 {row.status}(外部打断),中止加载: {run_id}"
                )
            job_id = row.job_id
            job_status: str | None = None
            if job_id is not None:
                job_row = await BackgroundJobRepository(session).get(job_id)
                job_status = None if job_row is None else job_row.status
        if job_status == "cancel_requested":
            raise ResearchRunInterruptedError(
                f"后台任务被请求取消(cancel_requested),中止加载: {run_id}"
            )

    return _probe


def build_run_interrupt_probe(
    session_maker: async_sessionmaker[Any],
    run_id: str,
) -> LoadChunkProbe:
    """构造加载期分块探针(issue #306;进度形态 #308):轮询 + k/N 进度上报。

    僵尸场景(RR-7a74):run 行被外部标 interrupted 后,加载期毫无感知、
    心跳照常续租,job 永不回收。本探针在每个分块边界做毫秒级一次的只读
    轮询:run 非 RUNNING(被打断/取消)或 job 被 request_cancel 即抛
    :class:`ResearchRunInterruptedError`。存活时尽力把加载进度以
    ``research_run:decision_load k/N`` 写入 background_jobs,同时公布由 N
    确定的整次任务工件总量(join 后可以区分加载进度与执行进度)。
    (单条 UPDATE,失败静默 —— 可观测性不阻断执行)。DB 会话按次开关,
    不跨块持有。
    """

    async def _probe(done: int, total: int) -> None:
        from finboard_persistence import (
            BackgroundJobRepository,
            ResearchRunRepository,
        )

        async with session_maker() as session:
            row = await ResearchRunRepository(session).get(run_id)
            if row is None:
                raise ResearchRunInterruptedError(f"运行记录在加载期消失: {run_id}")
            if row.status == "cancelled":
                raise ResearchRunInterruptedError(f"运行已被取消(cancelled),中止加载: {run_id}")
            if row.status != "running":
                raise ResearchRunInterruptedError(
                    f"运行状态已变为 {row.status}(外部打断),中止加载: {run_id}"
                )
            job_id = row.job_id
            job_status: str | None = None
            if job_id is not None:
                job_row = await BackgroundJobRepository(session).get(job_id)
                job_status = None if job_row is None else job_row.status
        if job_status == "cancel_requested":
            raise ResearchRunInterruptedError(
                f"后台任务被请求取消(cancel_requested),中止加载: {run_id}"
            )
        if job_id is None:
            return
        # 加载期用 k/N 编码 phase,并公布由完整决策日历推导的整次任务总量。
        # 已落库进度仍由 Coordinator 上报。僵尸无
        # 进展检测(#306)由此在加载期获得判定依据;update_progress 顺带
        # 刷新 heartbeat_at,长加载期间心跳与进度同源推进。
        with contextlib.suppress(Exception):
            async with session_maker() as session:
                repo = BackgroundJobRepository(session)
                await repo.update_progress(
                    job_id,
                    done=0,
                    total=research_run_work_total(total) if total else None,
                    phase=f"research_run:decision_load {done}/{total}",
                )
                await repo.checkpoint()

    return _probe


#: 预计算段进度上报器(issue #450):phase 文本 → None。与 LoadChunkProbe
#: 同源同库写入约定(见 :func:`build_run_phase_reporter`),但只写 phase 文本、
#: 不做 run status / cancel 轮询 —— 打断判定仍由分块边界的探针承担,二者
#: 分开传参使既有 #306/#308 探针调用序列契约不受预计算帧影响。
LoadPhaseReporter = Callable[[str], Awaitable[None]]


def build_run_phase_reporter(
    session_maker: async_sessionmaker[Any],
    run_id: str,
) -> LoadPhaseReporter:
    """构造预计算段 phase 文本上报器(issue #450;与 #306 探针同库写入约定)。

    逐条解析 run → job_id 后把任意 phase 文本写入 background_jobs(单条
    UPDATE,失败静默 —— 纯可观测性不阻断加载);done/total 数值列不动
    (#308 口径),``update_progress`` 顺带刷新 heartbeat_at,预计算长段
    (close / daily 矩阵预建)不再是无帧盲区。
    """

    async def _report(phase: str) -> None:
        if (progress := job_load_progress.get()) is not None:
            await progress(0, None, phase)
            return

        from finboard_persistence import (
            BackgroundJobRepository,
            ResearchRunRepository,
        )

        with contextlib.suppress(Exception):
            async with session_maker() as session:
                row = await ResearchRunRepository(session).get(run_id)
                job_id = None if row is None else row.job_id
            if job_id is None:
                return
            async with session_maker() as session:
                repo = BackgroundJobRepository(session)
                await repo.update_progress(job_id, done=0, total=None, phase=phase)
                await repo.checkpoint()

    return _report


async def _start_period_feature_pool(
    provider: FrozenReleaseProvider,
    process_workers: int,
) -> PriceFeatureProcessPool | None:
    """启动本次加载期常驻的价格特征计算进程池(issue #288)。

    池是纯性能优化:构建 / 预热失败(spawn 环境损坏、发布初始化失败等)不把
    run 打挂 —— 记 ``research_run.process_pool_start_failed`` 具名 warning 后
    返回 ``None``,本次加载全部期次降级为进程内协程路径(结果逐值一致)。
    返回非 ``None`` 时调用方负责在加载结束(含异常)后 ``aclose()``。
    """
    from finboard_backtest.factor_lab import (
        PRICE_FEATURE_POOL_MAX_TASKS_PER_CHILD,
        PriceFeatureProcessPool,
    )

    pool = PriceFeatureProcessPool(provider=provider, worker_count=process_workers)
    try:
        await pool.start()
    except Exception as exc:
        logger.warning(
            "research_run.process_pool_start_failed",
            stage="decision_load",
            worker_count=process_workers,
            release_id=provider.release.release_id,
            error=str(exc),
            message="常驻特征计算进程池启动失败,本次加载全部期次降级为进程内协程路径",
        )
        return None
    logger.info(
        "research_run.process_pool_started",
        stage="decision_load",
        worker_count=process_workers,
        release_id=provider.release.release_id,
        max_tasks_per_child=PRICE_FEATURE_POOL_MAX_TASKS_PER_CHILD,
    )
    return pool


async def _aclose_asyncgen(stream: AsyncIterator[Any]) -> None:
    """尽力关闭异步生成器(#463 级联收口辅助)。

    非生成器的 ``AsyncIterator``(测试桩 / 包装对象)不可关闭,交给 GC;
    对已耗尽 / 已关闭的生成器重复关闭是 no-op。
    """
    if isinstance(stream, AsyncGenerator):
        await stream.aclose()


def _make_close_series_provider(
    loader: FrozenInputLoader,
    decision_at: datetime,
) -> Callable[[Sequence[str]], Mapping[str, Sequence[float]]]:
    """构造目标标的 close 序列读取回调(close 矩阵前缀切片,零 IO)。

    2026-09-13 事故修复:组合阶段协方差覆盖回退用 —— 仅供
    :func:`portfolio_pipeline._covariance_with_target_coverage` 在池内估计
    未覆盖全部目标标的(持仓掉出选股池 / 停牌 / 历史不足)时按需调用。
    闭包只持有 loader 引用与决策时点,close 矩阵是不可变数据,构建期与
    组合期(``asyncio.to_thread`` 工作线程)任意线程切片读取无共享可变态。
    """

    def _provider(symbols: Sequence[str]) -> dict[str, list[float]]:
        histories = loader.close_histories
        out: dict[str, list[float]] = {}
        for code in symbols:
            history = histories.get(code) if histories else None
            if history is None:
                continue
            values = history.series_until(decision_at)
            if values:
                out[code] = values
        return out

    return _provider


async def iter_decision_load_contexts(
    manifest: ResearchRunManifest,
    *,
    release_provider_factory: ReleaseProviderFactory,
    snapshot_provider: FeatureSnapshotProvider,
    process_workers: int = 0,
    process_min_symbols: int = 0,
    chunk_probe: LoadChunkProbe | None = None,
    series_provider: FactorSeriesProvider | None = None,
    suspension_view: SuspensionView | None = None,
    trading_days_loader: TradingDaysLoader | None = None,
    precompute_phase_reporter: LoadPhaseReporter | None = None,
    precompute_cancel_probe: Callable[[], Awaitable[None]] | None = None,
    skip_prefix: int = 0,
    prefetch_next_batch: bool = True,
) -> AsyncIterator[DecisionLoadContext]:
    """逐期流式产出决策的机械上下文(不含信号,issue #218 / #463)。

    issue #463:生成器化 —— 调用方逐期拉取,任一时刻常驻 O(1) 个期次的
    重对象(features / price_series / covariance),不再一次性物化全部期次
    的 ``DecisionLoadContext`` 元组;输出与 :func:`build_decision_load_contexts`
    兼容包装逐字节等值(期序 / 内容 / checksum 不变)。生成器被关闭
    (``aclose``)或抛出异常时,``finally`` 立即关闭常驻特征进程池。

    issue #470 后半场:``skip_prefix`` > 0(断点续算,前缀期已由
    ``resume_from`` 种子覆盖)时前 ``skip_prefix`` 期**零构建** —— 不进入
    ``_load_one``(features / 周期价格特征 / 价格序列 / 协方差全部不构建),
    本流从第 ``skip_prefix`` 期起按原分块与期序产出。close 历史仍提供完整
    预热数据,daily 与价格特征只为后缀日期预建截面。运行级
    进度帧的 k 从 ``skip_prefix`` 起报(种子前缀已落库 —— 「已完成期数」
    的真实值)。前缀 stub 与 ``skip_prefix`` 期数必须同源(见
    :func:`_resolve_decision_days`)。

    single_shot:决策日序列 = manifest.factor_snapshots 的 ``decision_at``
    排序去重;multi_period:决策日由 ``parameters.decision_schedule``
    (issue #361)按冻结发布交易日历
    推导,每期重算 price features 并合并冻结快照 PIT 观测。universe 过滤 /
    空池根因 / 降级 warning 语义与信号引擎一致。

    issue #288:逐期加载按 ``_DECISION_LOAD_CHUNK`` 分块 ``gather`` 并行 ——
    纯读,结果按原始期序归位(contexts 顺序 / 产物 checksum 不变);
    ``process_workers`` > 0 且 multi_period 时,逐期价格特征经常驻 spawn
    进程池计算,池构建失败 / 中途损坏均具名降级为进程内协程路径。
    #263 逐期失败标记:分块内 ``return_exceptions=True`` 收集后按原始期序
    重抛**第一个**异常(与串行首个失败一致),挂标记后类型 / 消息不变。

    issue #306:``chunk_probe``(可选)在每个分块边界(块内异常处理之后、
    下一块 gather 之前)调用 —— 轮询 run status / job cancel_requested,
    外部打断抛 ``ResearchRunInterruptedError`` 并尽力上报加载进度。打断是
    协作取消信号而非数据失败,不经 #263 的 ``attach_decision_load_context``
    标记路径。

    issue #308:加载进度以 ``research_run:decision_load k/N`` 编码进 job 的
    phase 字段(k=已完成期数、N=推导出的决策期总数,multi_period 与
    single_shot 同机制);首帧(k=0)在 close 矩阵预建**之前**上报,覆盖
    预建这段此前零进度的空白窗。

    issue #450:``precompute_phase_reporter``(可选)承担预计算段的细粒度
    进度帧 —— close / daily 矩阵预建逐标的按节流上报
    ``research_run:decision_load precompute <段> <done>/<total>``,段前后各
    一帧 ``precompute start`` / ``precompute done``;只写 phase 文本,
    done/total 数值列与分块探针调用序列(#306/#308 契约)均不受影响。
    """
    trading_days_loader = _bind_trading_days(manifest, trading_days_loader)
    if not manifest.dataset_releases:
        raise ValueError("manifest 必须冻结至少一个数据发布")
    release_ref = _bars_release_ref(manifest, release_provider_factory)
    provider = release_provider_factory(release_ref.artifact_id)
    loader = FrozenInputLoader(
        release_provider_factory=release_provider_factory,
        snapshot_provider=snapshot_provider,
        series_provider=series_provider,
        suspension_view=suspension_view,
    )
    schedule = resolve_decision_schedule(manifest.parameters)
    # #470 后半场:决策日推导经 _resolve_decision_days(与 resume 前缀
    # stub 流共用同一实现 —— 两流的期次序列必须逐位一致)。
    decision_days = await _resolve_decision_days(
        manifest,
        provider=provider,
        snapshot_provider=snapshot_provider,
        trading_days_loader=trading_days_loader,
    )
    # issue #474: freeze the run schedule before concurrent decision loads.
    # Artifact-backed series then use Arrow row-group date filtering and keep
    # only requested dates; legacy Mapping rows remain byte-for-byte unchanged.
    await loader.project_factor_series_dates(
        manifest.factor_series,
        [decision_at.date() for decision_at, _ in decision_days],
    )
    # #470 后半场:续跑前缀期(种子已覆盖,本流从 skip_prefix 期起产出)。
    skip = min(max(int(skip_prefix), 0), len(decision_days))
    remaining_dates = tuple(decision_at for decision_at, _ in decision_days[skip:])

    # issue #288:日历与 close 矩阵(#287 的惰性进程内缓存)在进入分块并行
    # 前预建 —— 并发首建只会重复读盘且打穿矩阵收益,预建收敛到单一顺序点。
    # multi_period 的日历在决策推导时已缓存,这里是 single_shot 的兜底预热。
    # issue #308:首帧探针在预建**之前**触发 —— 决策日总数已推导完成,先把
    # ``decision_load 0/N`` 透出到 job 视图,覆盖日历预热 + close 矩阵全区间
    # 读取这段此前完全无进度的最长空白窗(RR-7a74 的「数小时 0/0」)。
    # #470 后半场:续跑时 k 的语义是「已完成期数」——种子前缀已落库,
    # 首帧即从 skip 起报(与后续帧、与 resume 的真实完成度一致)。
    if chunk_probe is not None and decision_days:
        await chunk_probe(skip, len(decision_days))
    # issue #301:池启动提前到 close 矩阵预建之前——矩阵预建的 parquet 解码 +
    # 列式转换同样分发到常驻池(反序列化并行),预建与逐期特征共用一个池。
    # 池是纯性能优化:启动失败返回 None(#288 语义),矩阵预建随即降级进程内
    # 线程路径;multi_period 才启用池(#288 门槛,single_shot 维持线程路径)。
    pool: PriceFeatureProcessPool | None = None
    if schedule is not None and process_workers > 0 and (
        process_min_symbols == 0 or len(provider.release.instruments) >= process_min_symbols
    ):
        pool = await _start_period_feature_pool(provider, process_workers)
    try:
        await _release_trading_days(provider, trading_days_loader=trading_days_loader)
        # issue #450:预计算段进度帧(尽力而为)。首帧 0/N 之后到首个分块边界
        # 之间是 close / daily 矩阵预建的长段,逐标的节流帧只写 phase 文本,
        # #306 僵尸指纹(逐 phase 变化)在预建期间保持活跃。上报失败一律吞掉。
        if precompute_phase_reporter is not None:
            with contextlib.suppress(Exception):
                await precompute_phase_reporter(
                    "research_run:decision_load precompute start"
                )
        await loader.ensure_close_histories(
            manifest,
            process_pool=pool,
            progress=precompute_phase_reporter,
            cancel_probe=precompute_cancel_probe,
        )
        # issue #438:研究观测(daily_metrics)run 级预建与 close 矩阵同类——决策日
        # 全集在分块前已冻结,每标的一次列式读取覆盖待执行的决策期;逐期消费查矩阵,
        # 零 IO 零逐行解析(stub / 对象路径 provider 不预建,逐期路径行为不变)。
        await loader.ensure_daily_metrics_histories(
            manifest,
            remaining_dates,
            progress=precompute_phase_reporter,
            cancel_probe=precompute_cancel_probe,
        )
        # issue #450 追续:价格特征 run 级预计算(逐期矩阵切片仍要 5000 次
        # per-symbol 循环 + 快照 checksum,全市场 ≈ 30s/期;预建后逐期查表)。
        # issue #464:进程池分发 + 进度帧接通(该段此前单线程零帧,全市场 x
        # 全历史实测 ~17 分钟且 phase 冻结在 daily 段最后一帧)。
        await loader.ensure_price_feature_precompute(
            manifest,
            remaining_dates,
            progress=precompute_phase_reporter,
            cancel_probe=precompute_cancel_probe,
            process_pool=pool,
        )
        if precompute_phase_reporter is not None:
            with contextlib.suppress(Exception):
                await precompute_phase_reporter(
                    "research_run:decision_load precompute done"
                )
    finally:
        # 成功、预计算失败或取消后都释放 spawn 进程。逐期装载使用已建矩阵。
        if pool is not None:
            pool.retire()
            await pool.aclose()
    if pool is not None:
        logger.info(
            "research_run.process_pool_retired",
            stage="decision_load",
            release_id=release_ref.artifact_id,
        )

    async def _load_one(
        decision_at: datetime, snapshot_id: str | None, *, financial_batch: FinancialBatch,
    ) -> DecisionLoadContext:
        if precompute_phase_reporter is not None and manifest.strategy_kind == "user_code":
            await precompute_phase_reporter(
                f"research_run:user_code candidate_data {decision_at.date().isoformat()}"
            )
        started = perf_counter()
        execution_at = await _next_execution_at(
            provider,
            decision_at,
            timing=manifest.strategy_spec.execution_model.timing,
            trading_days_loader=trading_days_loader,
            market_session_policy=manifest.uses_market_session_policy,
        )
        phase_started = perf_counter()
        load_context = partial(loader.load_context, financial_batch=financial_batch) if financial_batch else loader.load_context
        context = await load_context(manifest, decision_at=decision_at, execution_at=execution_at)
        record_stage_timing("decision_frozen_input_context", phase_started)
        if precompute_phase_reporter is not None and job_load_progress.get() is not None:
            with contextlib.suppress(Exception):
                await precompute_phase_reporter(f"research_run:decision_load frozen_inputs {decision_at.date()}")
        phase_started = perf_counter()
        if schedule is not None:
            period_features = await _compute_period_features(
                provider,
                manifest,
                decision_at,
                release_ref.artifact_id,
                close_histories=loader.close_histories or None,
                price_precompute=loader.price_feature_precompute,
                trading_days_loader=trading_days_loader,
            )
            features = (*period_features, *context.features)
        else:
            features = context.features
        record_stage_timing("decision_price_features", phase_started)
        phase_started = perf_counter()
        # issue #380:信号引擎特征截面统一收窄到发布可交易域(逐期重算已在
        # 源头收窄,这里对快照 / 研究发布观测兜底,single_shot 同样覆盖)。
        features = _exclude_benchmark_only_features(features, provider, manifest)
        features_by_source = _features_by_source(features)
        history_coverage = None
        if (
            manifest.uses_market_session_policy
            and manifest.strategy_spec.universe.min_data_completeness > 0
        ):
            sessions = await _release_trading_days(provider, trading_days_loader=trading_days_loader)
            history_coverage = await loader.decision_history_coverage(
                provider, context.candidates, decision_at, sessions
            )
        candidates = _apply_universe_filter(
            manifest.strategy_spec, provider, context, features_by_source,
            annotate_st_coverage=manifest.max_positions is not None,
            decision_session_only=manifest.requires_execution_session_bar,
            history_coverage=history_coverage,
            require_historical_st=manifest.uses_market_session_policy,
        )
        included = frozenset(item.symbol for item in candidates if item.included)
        # issue #186:运行时降级 warning —— 元数据/特征缺失时声明该过滤未生效,
        # 对齐快照链路 `instrument_profiles_unavailable` 的语义(不静默)。
        _emit_universe_degradation_warnings(
            manifest.strategy_spec,
            provider,
            features_by_source,
            decision_at,
            market_session_policy=manifest.uses_market_session_policy,
        )
        if not included:
            # issue #186:执行期空池错误附根因(缺失字段名 + 排除统计),
            # 不再只有 portfolio_pipeline 的泛化「候选池为空」。
            raise ValueError(
                _empty_pool_error_message(
                    manifest.strategy_spec,
                    candidates,
                    provider.release.instruments,
                    features_by_source,
                    decision_at,
                )
            )
        signalable = included.intersection(context.prices, context.lot_info)
        if manifest.strategy_kind == "fixed_etf":
            missing = set(manifest.strategy_spec.universe.explicit_symbols) - signalable
            if missing:
                raise ValueError(
                    f"fixed_etf_decision_uncovered: {decision_at.date()} {sorted(missing)}"
                )
        if not manifest.requires_execution_session_bar:
            # 历史清单在信号前即滤掉不可执行标的,新清单由成交层拒单。
            signalable = signalable.intersection(context.execution_prices)
            signalable -= context.execution_suspended
        record_stage_timing("decision_universe_evaluation", phase_started)
        phase_started = perf_counter()
        price_series = await _load_price_series(
            provider,
            tuple(signalable),
            decision_at,
            close_histories=loader.close_histories,
        )
        signalable = frozenset(
            symbol for symbol in signalable if len(price_series.get(symbol, ())) >= 2
        )
        record_stage_timing("decision_price_history", phase_started)
        record_stage_timing("decision_load_without_covariance", started)
        covariance = None
        deferred_covariance = None
        if manifest.uses_lazy_effective_covariance:
            deferred_covariance = _defer_candidate_covariance(
                price_series,
                use_trace_error_bound=(
                    manifest.parameters.get("covariance_policy_version")
                    == MATRIX_DIGEST_COVARIANCE_POLICY_VERSION
                ),
            )
        else:
            covariance = await asyncio.to_thread(_timed_covariance, price_series, "initial_covariance")
        return DecisionLoadContext(
            context=context,
            candidates=candidates,
            features=features,
            signalable=signalable,
            price_series=price_series,
            # 协方差估计是纯 CPU 段(numpy 矩阵运算),经 to_thread 卸载
            # (issue #286);price_series 为普通数据,线程间无共享可变态。
            # 分块 gather(issue #288)下各期的卸载调用互不共享状态,安全。
            covariance=covariance,
            deferred_covariance=deferred_covariance,
            snapshot_id=snapshot_id,
            # 2026-09-13 事故修复:组合阶段按需补齐目标标的覆盖(持仓掉出
            # 选股池 / 停牌);闭包只captured loader 引用与决策时点,矩阵是
            # 不可变数据,构建期/组合期任意线程切片读取无共享可变态。
            close_series_provider=_make_close_series_provider(loader, decision_at),
        )

    async def _load_chunk(
        chunk_start: int,
        chunk: Sequence[tuple[datetime, str | None]],
        *,
        background: bool = False,
    ) -> list[DecisionLoadContext]:
        """加载并释放一个决策批次,供当前批或单个预取任务使用。

        预取只允许存在一个任务,因此调用方最多同时持有「当前批 + 下一批」
        两组上下文。异常仍按批内原始期序检查;批次资源在成功、失败、取消
        三条路径都释放,避免预取任务的异常 traceback 把半成品输入钉住。
        """

        build = chunk[max(0, skip - chunk_start) :]
        if not build:
            return []
        results: list[DecisionLoadContext | BaseException] = []
        loaded: list[DecisionLoadContext] = []
        started = perf_counter()
        try:
            # gather 也必须位于 finally 内:预取 task 在任一子任务尚未完成时
            # 被取消,仍需释放本批已占用的 price/daily 预计算槽位。
            financial_started = perf_counter()
            try:
                financial_batch = await loader.prepare_financial_batch(
                    manifest, tuple(at for at, _ in build), precompute_phase_reporter,
                )
            except Exception as exc:
                attach_decision_load_context(exc, decision_at=build[0][0], release_id=release_ref.artifact_id)
                raise
            if financial_batch:
                record_stage_timing("decision_financial_batch", financial_started)
            results = await asyncio.gather(
                *(_load_one(at, snapshot_id, financial_batch=financial_batch) for at, snapshot_id in build),
                return_exceptions=True,
            )
            # issue #263:按原始期序收集 —— 第一个失败期(与串行首个失败一致)
            # 在 bare raise 前挂决策标记;异常类型 / 消息 / traceback 不被改写。
            for (decision_at, _), result in zip(build, results, strict=True):
                if isinstance(result, BaseException):
                    if isinstance(result, Exception):
                        attach_decision_load_context(
                            result,
                            decision_at=decision_at,
                            release_id=release_ref.artifact_id,
                        )
                    # 不让 task 的异常 traceback 继续持有此前已成功加载的
                    # 上下文或 gather 结果;首异常对象本身仍原样重抛。
                    loaded.clear()
                    results = []
                    raise result
                loaded.append(result)
            return loaded
        finally:
            record_stage_timing(
                "decision_batch_background_load" if background else "decision_batch_foreground_load",
                started,
            )
            # issue #463:每批上下文构建完即释放对应预计算槽位。预取批次
            # 也必须在 task 内完成释放,否则「当前批 + 下一批」之外会继续
            # 持有全市场 daily / price feature 大数组。
            precompute = loader.price_feature_precompute
            if precompute is not None:
                for decision_at, _ in chunk:
                    precompute.release_period(decision_at)
            loader.release_daily_precompute_periods(
                [decision_at for decision_at, _ in chunk]
            )

    async def _take_prefetched(
        task: asyncio.Task[list[DecisionLoadContext]],
    ) -> list[DecisionLoadContext]:
        """取得预取结果,并在等待被取消时显式收口子任务。"""

        started = perf_counter()
        stage = "decision_batch_ready_at_join" if task.done() else "decision_batch_wait_at_join"
        try:
            return await task
        except BaseException:
            if not task.done():
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            raise
        finally:
            record_stage_timing(stage, started)

    # #470 后半场:前缀期已由种子覆盖 —— produced 从 skip 起报(加载帧的
    # k 保持「已完成期数」语义:种子前缀 + 本流已加载期)。
    produced = skip
    prefetch_task: asyncio.Task[list[DecisionLoadContext]] | None = None
    try:
        for chunk_start in range(0, len(decision_days), _DECISION_LOAD_CHUNK):
            chunk = decision_days[chunk_start : chunk_start + _DECISION_LOAD_CHUNK]
            if chunk_start + len(chunk) <= skip:
                # 整块落在续跑前缀内:零构建、零探针。
                continue
            if prefetch_task is None:
                # 首批没有可复用的预取结果,沿用原有批内 gather。
                loaded = await _load_chunk(chunk_start, chunk)
            else:
                # 当前批消费期间后台只加载了下一批;先取得并从 task 中
                # 脱离结果,随后才允许创建再下一批,严格保持双批上限。
                task = prefetch_task
                try:
                    loaded = await _take_prefetched(task)
                finally:
                    if prefetch_task is task:
                        prefetch_task = None
            produced += len(loaded)
            # issue #306/#463:分块边界探针在本块 gather 完成**之后、产出之前**
            # 触发(与流式化前相同的取值序列与加载相对位置 —— 探针 done 计数
            # 是「已加载期数」;流式化后决策持久化与下一块加载交错,探针必须
            # 先于本块的决策产出,加载期打断才能先于 worker 协作取消被感知,
            # 否则 #306 的「加载期 cancel → run INTERRUPTED」语义被抢跑)。
            if chunk_start + len(chunk) < len(decision_days) and chunk_probe is not None:
                await chunk_probe(produced, len(decision_days))
            # issue #475:探针确认当前批完成后,至多预取下一批。下一批的
            # 纯读 / 协方差计算与调用方当前批的信号、组合状态和持久化相重叠;
            # 只有在下一批被取走后才创建再下一批,内存上限为两批。
            next_start = chunk_start + _DECISION_LOAD_CHUNK
            if prefetch_next_batch and next_start < len(decision_days):
                next_chunk = decision_days[
                    next_start : next_start + _DECISION_LOAD_CHUNK
                ]
                if next_chunk and prefetch_task is None:
                    prefetch_task = asyncio.create_task(
                        _load_chunk(next_start, next_chunk, background=True),
                        name="research_run.decision_load_prefetch",
                    )
            # 保持期序,每期交给下游后立即释放本批对它的引用。
            loaded.reverse()
            consumer_started = perf_counter()
            try:
                while loaded:
                    yield loaded.pop()
            finally:
                record_stage_timing("decision_batch_consumer", consumer_started)
    finally:
        # issue #475:消费者提前关闭 / 下游抛错时,预取任务必须显式
        # cancel + await;否则其 gather 子任务可能继续读盘并把半批对象
        # 留在事件循环中,形成 task 泄漏和额外内存驻留。
        # to_thread 已开始的原生估计可在异步包装关闭后完成。等待该线程退出
        # 会让 stall watchdog 无法及时结束加载段。
        if prefetch_task is not None:
            task = prefetch_task
            prefetch_task = None
            if not task.done():
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


async def build_decision_load_contexts(
    manifest: ResearchRunManifest,
    *,
    release_provider_factory: ReleaseProviderFactory,
    snapshot_provider: FeatureSnapshotProvider,
    process_workers: int = 0,
    chunk_probe: LoadChunkProbe | None = None,
    series_provider: FactorSeriesProvider | None = None,
    suspension_view: SuspensionView | None = None,
    trading_days_loader: TradingDaysLoader | None = None,
    precompute_phase_reporter: LoadPhaseReporter | None = None,
    precompute_cancel_probe: Callable[[], Awaitable[None]] | None = None,
    skip_prefix: int = 0,
) -> tuple[DecisionLoadContext, ...]:
    """按执行模式加载全部决策的机械上下文(issue #463 兼容包装)。

    主体已移入生成器 :func:`iter_decision_load_contexts`(issue #463 流式
    化:逐期产出,任一时刻常驻 O(1) 个期次的重对象)。本函数保留原签名,
    一次性物化全部期次 —— 行为与流式化前逐字节一致(#288 等值 / 失败 /
    探针测试原样通过),新调用方应直接消费生成器。加载语义(docstring 详
    述:#288 分块 / #263 失败标记 / #306 边界探针 / #308 首帧与 k/N /
    #450 预计算帧 / #470 后半场 skip_prefix 前缀零构建)见生成器版本。
    """
    return tuple(
        [
            context
            async for context in iter_decision_load_contexts(
                manifest,
                release_provider_factory=release_provider_factory,
                snapshot_provider=snapshot_provider,
                process_workers=process_workers,
                chunk_probe=chunk_probe,
                series_provider=series_provider,
                suspension_view=suspension_view,
                trading_days_loader=trading_days_loader,
                precompute_phase_reporter=precompute_phase_reporter,
                precompute_cancel_probe=precompute_cancel_probe,
                skip_prefix=skip_prefix,
            )
        ]
    )


async def iter_decision_inputs(
    manifest: ResearchRunManifest,
    *,
    release_provider_factory: ReleaseProviderFactory,
    snapshot_provider: FeatureSnapshotProvider,
    process_workers: int = 0,
    process_min_symbols: int = 0,
    chunk_probe: LoadChunkProbe | None = None,
    series_provider: FactorSeriesProvider | None = None,
    suspension_view: SuspensionView | None = None,
    trading_days_loader: TradingDaysLoader | None = None,
    precompute_phase_reporter: LoadPhaseReporter | None = None,
    precompute_cancel_probe: Callable[[], Awaitable[None]] | None = None,
    skip_prefix: int = 0,
    prefetch_next_batch: bool = True,
    verified_market: VerifiedExecutionMarket | None = None,
) -> AsyncIterator[PortfolioDecisionInput]:
    """逐期流式产出 ``PortfolioDecisionInput``(issue #170 / #183 / #463)。

    issue #463:生成器化 —— 逐期拉取 :class:`DecisionLoadContext` →
    ``to_thread`` 信号求值 → yield 组装好的输入;任一时刻常驻 O(1) 个期次
    的重对象。``features`` 与加载上下文共享同一引用(与流式化前一致),
    输出与 :func:`build_decision_inputs` 兼容包装逐字节等值。生成器被关闭
    / 抛错时 ``finally`` 级联关闭底层加载生成器(进而关闭特征进程池)。

    * single_shot(默认):决策日序列 = manifest.factor_snapshots 的
      ``decision_at`` 排序去重,每个决策日由 ``FrozenInputLoader`` 加载机械
      字段 → 价格序列 → universe 过滤 → 信号引擎求值 → 组装输入;
    * multi_period:决策日由 ``parameters.decision_schedule``(issue #361,
      四频 + custom)按冻结发布
      交易日历推导,每期由管线重算 price features → 合并冻结快照 PIT 观测
      → 同样的 universe 过滤 / 信号求值;
    * 新清单用决策价、可见历史和执行元数据确定信号域。成交行情及执行日
      停牌状态只供组合成交消费。旧清单保留其信号域约束。

    ``process_workers``(issue #288)> 0 且 multi_period 时,逐期价格特征
    经常驻 spawn 进程池计算;结果与进程内路径逐值相等。

    issue #470 后半场:``skip_prefix`` > 0(断点续算)时前 ``skip_prefix``
    期零构建直接从第 ``skip_prefix`` 期起产出 —— 前缀五字段由 stub-only
    流提供(:func:`iter_resume_stub_inputs`),两流共用
    :func:`_resolve_decision_days` 的同一期次序列。
    """
    schedule = resolve_decision_schedule(manifest.parameters)
    rank_buffer = "rank_buffer" in section_overrides(manifest.portfolio_config)
    trading_days_loader = _bind_trading_days(manifest, trading_days_loader)
    rotation = industry_rotation(manifest.parameters)
    other_providers: tuple[FrozenReleaseProvider, ...] = ()
    rotation_calendar: list[date] = []
    if rotation is not None:
        validate_rotation_strategy(
            manifest.strategy_spec, manifest.parameters,
            portfolio_overrides=section_overrides(manifest.portfolio_config),
            risk_overrides=section_overrides(manifest.risk_config),
        )
        release_ref = _bars_release_ref(manifest, release_provider_factory)
        primary = release_provider_factory(release_ref.artifact_id)
        other_providers = tuple(release_provider_factory(ref.artifact_id) for ref in manifest.dataset_releases
                                if ref.artifact_id != release_ref.artifact_id)
        rotation_calendar = await _release_trading_days(primary, trading_days_loader=trading_days_loader)
        if verified_market is None:
            verified_market = await asyncio.to_thread(
                VerifiedExecutionMarket, release_provider_factory, manifest.parameters, rotation_calendar,
            )
    # 信号求值(特征图 + 规则)是逐决策的纯 CPU 密集段,经 asyncio.to_thread
    # 卸载(issue #286):长计算不再阻塞事件循环线程,worker 心跳可续约。
    # 特征图在该线程内完成,排名缓冲随后使用本期特征和账户实际仓位裁决。
    source = iter_decision_load_contexts(
        manifest,
        release_provider_factory=release_provider_factory,
        snapshot_provider=snapshot_provider,
        process_workers=process_workers,
        process_min_symbols=process_min_symbols,
        chunk_probe=chunk_probe,
        series_provider=series_provider,
        suspension_view=suspension_view,
        trading_days_loader=trading_days_loader,
        precompute_phase_reporter=precompute_phase_reporter,
        precompute_cancel_probe=precompute_cancel_probe,
        skip_prefix=skip_prefix,
        prefetch_next_batch=prefetch_next_batch,
    )
    try:
        async for loaded in source:
            position_scores: dict[str, float] | None = {} if manifest.max_positions is not None else None
            features, candidates = loaded.features, loaded.candidates
            sleeve_map: dict[str, str] = {}
            gross_target = None
            rank_signal_resolver = None
            if rotation is not None:
                assert verified_market is not None
                try:
                    rotated = await load_industry_rotation(
                        rotation, candidates=candidates, signalable=loaded.signalable,
                        primary=primary, others=other_providers, execution_market=verified_market,
                        calendar=rotation_calendar, decision_at=loaded.context.decision_at,
                    )
                except Exception as exc:
                    attach_decision_load_context(
                        exc, decision_at=loaded.context.decision_at, release_id=primary.release.release_id,
                    )
                    raise
                candidates, features, signals = rotated.candidates, rotated.features, rotated.signals
                sleeve_map, gross_target = rotated.industry_by_symbol, rotated.gross_target
                position_scores = rotated.position_scores
            else:
                signals, rank_signal_resolver = await asyncio.to_thread(
                    _prepare_normalized_signals,
                    manifest.strategy_spec,
                    features=features,
                    prices=loaded.context.prices,
                    included_symbols=loaded.signalable,
                    factor_snapshot_id=None if schedule is not None else loaded.snapshot_id,
                    price_series=loaded.price_series,
                    position_scores=position_scores,
                    rank_buffer=rank_buffer,
                )
            yield PortfolioDecisionInput(
                business_date=loaded.context.business_date,
                decision_at=loaded.context.decision_at,
                execution_at=loaded.context.execution_at,
                candidates=candidates,
                features=features,
                signals=signals,
                prices=loaded.context.prices,
                execution_prices=loaded.context.execution_prices,
                lot_info=loaded.context.lot_info,
                input_artifact_ids=loaded.context.input_artifact_ids,
                covariance=loaded.covariance,
                deferred_covariance=loaded.deferred_covariance,
                sleeve_map=sleeve_map,
                gross_target=gross_target,
                position_scores=position_scores or {},
                rank_signal_resolver=rank_signal_resolver,
                fee_instruments=loaded.context.fee_instruments,
                suspended_symbols=loaded.context.execution_suspended,
                allow_execution_bar_gap=manifest.requires_execution_session_bar,
                # 2026-09-13 事故修复:组合阶段协方差覆盖回退的 close 序列
                # 来源(close 矩阵切片;None = 矩阵未启用,不启用回退)。
                close_series_provider=loaded.close_series_provider,
            )
    finally:
        await _aclose_asyncgen(source)


async def build_decision_inputs(
    manifest: ResearchRunManifest,
    *,
    release_provider_factory: ReleaseProviderFactory,
    snapshot_provider: FeatureSnapshotProvider,
    process_workers: int = 0,
    chunk_probe: LoadChunkProbe | None = None,
    series_provider: FactorSeriesProvider | None = None,
    suspension_view: SuspensionView | None = None,
    trading_days_loader: TradingDaysLoader | None = None,
    precompute_phase_reporter: LoadPhaseReporter | None = None,
    precompute_cancel_probe: Callable[[], Awaitable[None]] | None = None,
    skip_prefix: int = 0,
) -> tuple[PortfolioDecisionInput, ...]:
    """按执行模式组装全部 ``PortfolioDecisionInput``(issue #463 兼容包装)。

    主体已移入生成器 :func:`iter_decision_inputs`(issue #463 流式化)。
    本函数保留原签名一次性物化全部期次,行为与流式化前逐字节一致;新调用
    方应直接消费生成器。执行模式与信号求值语义见生成器版本 docstring。
    """
    return tuple(
        [
            item
            async for item in iter_decision_inputs(
                manifest,
                release_provider_factory=release_provider_factory,
                snapshot_provider=snapshot_provider,
                process_workers=process_workers,
                chunk_probe=chunk_probe,
                series_provider=series_provider,
                suspension_view=suspension_view,
                trading_days_loader=trading_days_loader,
                precompute_phase_reporter=precompute_phase_reporter,
                precompute_cancel_probe=precompute_cancel_probe,
                skip_prefix=skip_prefix,
            )
        ]
    )


async def iter_resume_stub_inputs(
    manifest: ResearchRunManifest,
    *,
    release_provider_factory: ReleaseProviderFactory,
    snapshot_provider: FeatureSnapshotProvider,
    count: int,
    symbols: frozenset[str] | None = None,
    suspension_view: SuspensionView | None = None,
    series_provider: FactorSeriesProvider | None = None,
    trading_days_loader: TradingDaysLoader | None = None,
) -> AsyncIterator[ResumeInputStub]:
    """断点续算前缀的 stub-only 装载流(issue #470 后半场)。

    逐期产出 :class:`ResumeInputStub`(五字段,见其 docstring 的消费审计),
    期次序列取 :func:`_resolve_decision_days` 的前 ``count`` 期 —— 与全量
    装载流(:func:`iter_decision_load_contexts`,续算时 ``skip_prefix`` 同值)
    共用同一推导,两流拼出的期次序列与全新 run 逐位一致(防漂移)。

    与全量装载的差异只在「装载什么」:每期只取 close 矩阵 PIT 切片
    (决策价 / 执行价)与发布 instruments 执行元数据,不构建 features /
    研究观测 / 价格序列 / 周期价格特征 / 协方差 —— 那些对象在前缀期零消费
    (:meth:`FrozenInputLoader.load_resume_stub` 与
    ``_pipeline_state_from_resume`` 的消费面对齐)。``symbols`` 收窄装载域
    到种子成交 / 持仓涉及的标的(调用方从读回种子推导)。

    计数语义与「种子超过冻结输入数即拒绝」契约保持:冻结输入不足 ``count``
    期时按实际期数产出,由 ``resume_from`` 的数量校验拒绝(回退全量重算)。
    单期推导失败 / 发布不可读与全量装载同错同型(不吞错)。
    """

    if count <= 0:
        return
    release_ref = _bars_release_ref(manifest, release_provider_factory)
    provider = release_provider_factory(release_ref.artifact_id)
    decision_days = await _resolve_decision_days(
        manifest,
        provider=provider,
        snapshot_provider=snapshot_provider,
        trading_days_loader=trading_days_loader,
    )
    loader = FrozenInputLoader(
        release_provider_factory=release_provider_factory,
        snapshot_provider=snapshot_provider,
        series_provider=series_provider,
        suspension_view=suspension_view,
    )
    timing = manifest.strategy_spec.execution_model.timing
    for decision_at, _snapshot_id in decision_days[:count]:
        execution_at = await _next_execution_at(
            provider,
            decision_at,
            timing=timing,
            trading_days_loader=trading_days_loader,
            market_session_policy=manifest.uses_market_session_policy,
        )
        yield await loader.load_resume_stub(
            manifest,
            decision_at=decision_at,
            execution_at=execution_at,
            symbols=symbols,
        )


def _bars_release_ref(
    manifest: ResearchRunManifest,
    release_provider_factory: ReleaseProviderFactory,
) -> FrozenArtifactRef:
    """取 bars 主发布引用(issue #187:联合发布按 kind 融合)。

    行情 / 候选池 / 执行元数据必须来自唯一的 bars 发布;daily_metrics /
    financial_indicators 研究数据发布只提供因子观测,不作为主发布。
    """
    from finboard_data.releases import ReleaseDatasetKind

    bars_refs = []
    for release_ref in manifest.dataset_releases:
        provider = release_provider_factory(release_ref.artifact_id)
        if provider.release.dataset_kind is ReleaseDatasetKind.BARS:
            bars_refs.append(release_ref)
    if len(bars_refs) != 1:
        raise ValueError(
            "联合发布必须恰好包含一个 bars 主发布(行情/候选池来源),"
            "实际: " + ",".join(ref.artifact_id for ref in manifest.dataset_releases)
        )
    return bars_refs[0]


async def _snapshot_decision_days(
    manifest: ResearchRunManifest,
    snapshot_provider: FeatureSnapshotProvider,
) -> list[tuple[datetime, str | None]]:
    """按冻结因子快照的 ``decision_at`` 推导单时点决策序列。

    issue #356:**按业务日期去重**(``decision_at.date()``,与
    ``LoadedDecisionContext.business_date`` 同口径)。此前按
    ``(decision_at, snapshot_id)`` 元组去重,同一业务日期冻结多个快照
    (不同 snapshot_id,甚至同日不同时点)时逐个展开成多条重复决策 ——
    同一日期的同一决策被重复加载 / 执行 / 落库(实测 x4)。

    去重不改变决策输入:特征按**全部**冻结快照 PIT 合并(``_load_features``
    不绑定单一快照),决策价与成交日只取决于业务日期(``_next_execution_at``
    读 ``decision_at.date()``),同日重复决策的输入完全一致 —— 重复执行只是
    把同一组合构建(同一约束投影 / 同一再平衡解)重做多次;费用 / 手数取整
    下重复执行还可能产生有界矫正单,同属应消除的浪费。每个业务日期保留
    ``decision_at`` 最晚的代表项(并列取 snapshot_id 最大;排序遍历后者覆盖,
    顺序确定)—— 晚时点的 PIT 可见性是同日早时点的超集,与去重前「当日
    最后一个决策收敛出最终组合状态」的语义一致。
    """
    entries: list[tuple[datetime, str | None]] = []
    for ref in manifest.factor_snapshots:
        snapshot = await snapshot_provider(ref.artifact_id)
        if snapshot is None:
            raise ValueError(f"因子快照缺失: {ref.artifact_id}")
        entries.append((snapshot.decision_at, snapshot.snapshot_id))
    deduped: dict[date, tuple[datetime, str | None]] = {}
    for decision_at, snapshot_id in sorted(entries):
        deduped[decision_at.date()] = (decision_at, snapshot_id)
    return sorted(deduped.values())


class SignalEnginePipelineAdapter:
    """``multi_factor`` 规格的真实信号引擎适配器(惰性加载)。

    工厂同步构造本适配器,首个 ``decisions()`` 迭代时才异步加载冻结产物与
    信号 —— 加载失败会落在 ``ResearchRunCoordinator`` 的异常分流内,
    ``research_runs`` 状态正确迁移为 FAILED(issue #170 伴生缺陷 A)。

    * single_shot:决策日来自冻结因子快照,``execution_mode=single_shot``;
    * multi_period:``parameters.decision_schedule``(issue #361 四频 +
      custom)按发布交易日历推导
      多期决策,每期重算 features,signal_engine 决策间按冻结行情每日
      mark-to-market 产出 ``equity_curve``(issue #183)。
    """

    def __init__(
        self,
        *,
        manifest: ResearchRunManifest,
        release_provider_factory: ReleaseProviderFactory,
        snapshot_provider: FeatureSnapshotProvider,
        process_workers: int = 0,
        process_min_symbols: int = 0,
        chunk_probe: LoadChunkProbe | None = None,
        series_provider: FactorSeriesProvider | None = None,
        suspension_view_factory: Callable[[], Awaitable[SuspensionView | None]]
        | None = None,
        trading_days_loader: TradingDaysLoader | None = None,
        precompute_phase_reporter: LoadPhaseReporter | None = None,
        precompute_cancel_probe: Callable[[], Awaitable[None]] | None = None,
        prefetch_next_batch: bool = True,
    ) -> None:
        if manifest.strategy_kind not in SIGNAL_ENGINE_STRATEGY_KINDS:
            raise ValueError(
                f"信号引擎当前仅支持 {sorted(SIGNAL_ENGINE_STRATEGY_KINDS)}"
                f" 规格: {manifest.strategy_kind}"
            )
        self.strategy_kind = manifest.strategy_kind
        self._manifest = manifest
        self._release_provider_factory = release_provider_factory
        self._snapshot_provider = snapshot_provider
        # issue #360:因子序列工件读取回调(未声明 series 的 run 为 None,
        # 加载器走纯快照路径,历史行为不变)。
        self._series_provider = series_provider
        # issue #396:停复牌视图工厂(research_suspensions;None = 无停牌
        # 信息,行为不变)与交易日历 DB 优先读取回调(trade_cal;None =
        # 回退发布 bar 并集推导)。
        self._suspension_view_factory = suspension_view_factory
        self._trading_days_loader = _bind_trading_days(manifest, trading_days_loader)
        # issue #288:multi_period 逐期价格特征使用的常驻进程池 worker 数
        # (settings ``research_price_feature_process_workers``;0 = 进程内)。
        self._process_workers = max(0, process_workers)
        self._process_min_symbols = max(0, process_min_symbols)
        self._prefetch_next_batch = prefetch_next_batch
        # issue #306:加载期分块探针(run status / cancel 轮询 + 进度上报)。
        self._chunk_probe = chunk_probe
        # issue #450:预计算段 phase 进度上报器(只写 phase 文本,与探针
        # 分开传参,#306/#308 探针调用序列契约不受影响)。
        self._precompute_phase_reporter = precompute_phase_reporter
        self._precompute_cancel_probe = precompute_cancel_probe
        # issue #463:流式决策输入(惰性创建于 _load,由组合管线逐期拉取,
        # 不再全量物化 ``self._inputs``);加载失败 / 打断经 runner 的
        # ``aclose`` 兜底级联关闭(生成器 finally → 特征进程池即时释放)。
        self._input_iterator: AsyncIterator[PortfolioDecisionInput] | None = None
        # #470 后半场:resume 前缀的 stub-only 装载流(仅续跑且 run 未声明
        # u_ 用户因子时创建,见 ``_load``);由组合管线经 ``aprefetch_inputs``
        # 消费,种子被拒时随 ``_reset_input_stream`` 丢弃。
        self._stub_input_iterator: AsyncIterator[_ResumeReplayStub] | None = None
        #: #470 后半场:stub 前缀期数(0 = 本流未走 stub 路径)。只服务
        #: factor_screen 口径可见性告警(见 ``_compute_factor_screen``)。
        self._stub_prefix_periods = 0
        # #470:停复牌视图随首建流缓存,流重建(种子被拒)时复用
        self._suspension_view: SuspensionView | None = None
        self._suspension_loaded = False
        # issue #463:逐期捕获的 factor_screen 投影与决策日 —— 输入经
        # :meth:`_iter_captured_inputs` 拉取时登记(拉取即捕获,组合阶段
        # 失败期(#304 partial)的投影 / 日期也在内),报告阶段取用。捕获
        # 即前缀口径:拒绝路径的证据(compute_partial_evidence)也只消费
        # 这里已捕获的期次,不再全量重拉输入流。
        # #470 前半场:manifest 未声明用户因子(u_ 前缀)的 run,factor
        # screen 恒为 None —— 投影捕获降级为瘦身形态(跳过 others/prices,
        # 全市场 run 省下 ~15MB/期 x 556 期 ≈ 8GB 驻留);当期出现 u_ 观测
        # 时逐期兜底回退全量投影(factor_screen 内),screen 结果与开关无关。
        # (延迟导入:factor_screen 反向引用本模块,模块级互导成环。)
        from finboard_backtest.research_run.factor_screen import (
            manifest_declares_user_factors,
        )

        self._cross_section_series_capture = manifest_declares_user_factors(manifest)
        self._period_cross_sections: list[dict[str, Any]] = []
        self._business_dates: list[date] = []
        # issue #314 + #463:全部决策已落库的快速路径 —— 不再以
        # ``self._inputs = ()`` 表达,改用等价标志让 factor_screen 显式跳过
        # (快速路径前置已排除需要 screen 的 run,screen 恒为 None)。
        self._fast_path = False
        self._equity_curve: tuple[EquityPoint, ...] = ()
        self._benchmark_curve: tuple[tuple[date, Decimal], ...] = ()
        self._exposure_benchmark: dict[str, JsonValue] | None = None
        # issue #217:用户因子 screen 指标(决策消费后计算,report 阶段取用)。
        self._factor_screen: dict[str, Any] | None = None
        # issue #314:断点续算种子(coordinator 从 artifact 读回的已完成决策
        # 前缀,resume_from 接受后非空;decisions() 首次迭代时惰性消费)。
        self._resume_bundles: tuple[DecisionBundle, ...] | ResumeCheckpointSpool | None = None
        self._accepted_checkpoint: DecisionBundle | None = None

    @property
    def execution_mode(self) -> ResearchExecutionMode:
        return execution_mode_for(self._manifest.parameters)

    def resume_from(self, completed: Sequence[DecisionBundle]) -> bool:
        """断点续算种子(issue #314;coordinator 经 getattr 探测,#304 先例)。

        只能在首次加载前接受(惰性加载尚未发生);转发到组合管线在
        ``decisions()`` 首次迭代时完成:部分完成走完整加载 + 管线种子
        (跳过前缀重算),全部完成走快速路径(跳过整段加载,见
        ``_resume_all_completed``)。契约与 :meth:`PortfolioPipelineAdapter.
        resume_from` 一致 —— 拒绝 / 异常时零突变,coordinator 回退全量重算。
        """

        from finboard_backtest.research_run.raw_execution import uses_verified_raw

        if (uses_verified_raw(self._manifest.parameters)
                or self._input_iterator is not None or self._resume_bundles is not None):
            return False
        if not completed:
            return False
        self._resume_bundles = tuple(completed)
        return True

    def resume_from_checkpoint_spool(self, source: ResumeCheckpointSpool) -> bool:
        from finboard_backtest.research_run.raw_execution import uses_verified_raw

        if (uses_verified_raw(self._manifest.parameters)
                or self._input_iterator is not None or self._resume_bundles is not None or not source):
            return False
        self._resume_bundles = source
        return True

    def can_defer_resume_features(self) -> bool:
        """只为可能进入普通 stub 回放的前缀拆分临时特征截面。"""
        from finboard_backtest.research_run.raw_execution import uses_verified_raw

        return (
            not self._cross_section_series_capture
            and not uses_verified_raw(self._manifest.parameters)
            and getattr(self.decisions, "__func__", None) is SignalEnginePipelineAdapter.decisions
        )

    def is_accepted_checkpoint(self, decision: DecisionBundle) -> bool:
        """只确认组合管线接受的普通因子种子,在该期 yield 期间有效。"""

        return self._accepted_checkpoint is decision

    async def _resume_all_completed(
        self, resume: tuple[DecisionBundle, ...] | ResumeCheckpointSpool,
    ) -> bool:
        """全部决策均已落库时允许跳过整段加载(issue #314)。

        快速路径的两个前置:(1) 报告构建不依赖冻结输入 —— 引用用户因子
        (u_ 前缀)的 run 需要 factor_screen,而 screen 只能从已构建的冻结
        输入计算,这类 run 不走快速路径(报告等值优先于加载跳过);
        (2) 已落库决策数与当前冻结输入可推导的决策总数一致(仅日历/快照
        推导,远轻于完整加载)。推导失败返回 False 走完整路径 —— 原始错误
        会在加载期以既有语义重现(fail-closed,不吞错)。
        """

        if self._resume_observed_user_features(resume):
            return False
        total = await self._resume_schedule_total()
        return total is not None and len(resume) == total

    async def _resume_schedule_total(self) -> int | None:
        """轻量推导当前冻结输入的决策总数(不做特征/价格/协方差加载)。"""

        try:
            schedule = resolve_decision_schedule(self._manifest.parameters)
            if schedule is not None:
                release_ref = _bars_release_ref(self._manifest, self._release_provider_factory)
                provider = self._release_provider_factory(release_ref.artifact_id)
                return len(
                    await _derive_schedule_decision_days(
                        provider,
                        schedule,
                        trading_days_loader=self._trading_days_loader,
                        market_session_policy=self._manifest.uses_market_session_policy,
                    )
                )
            return len(await _snapshot_decision_days(self._manifest, self._snapshot_provider))
        except Exception:
            logger.warning(
                "research_run.resume_schedule_probe_failed",
                run_id=self._manifest.run_id,
                exc_info=True,
            )
            return None

    def validate_manifest(self, manifest: ResearchRunManifest) -> None:
        if manifest.strategy_kind != self.strategy_kind:
            raise ValueError(
                f"manifest={manifest.strategy_kind} 与 adapter={self.strategy_kind} 不一致"
            )
        delegate = PortfolioPipelineAdapter(
            strategy_kind=self.strategy_kind,
            decision_inputs=(),
            required_capabilities=(),
        )
        delegate.validate_manifest(manifest)

    async def _load_suspension_view(self) -> SuspensionView | None:
        """停复牌视图一次性加载(读取失败 → None,行为不变,issue #396)。"""
        if self._suspension_view_factory is None:
            return None
        try:
            return await self._suspension_view_factory()
        except Exception:
            logger.warning(
                "research_run.suspension_view_unavailable",
                run_id=self._manifest.run_id,
                exc_info=True,
            )
            return None

    def _iter_captured_inputs(
        self, suspension_view: SuspensionView | None, *, skip_prefix: int = 0,
        verified_market: VerifiedExecutionMarket | None = None,
    ) -> AsyncIterator[PortfolioDecisionInput]:
        """流式决策输入 + 逐期捕获包装(issue #463)。

        对 :func:`iter_decision_inputs` 的每期产出,在**拉取时**登记
        factor_screen 投影与 business_date(捕获点在拉取而非决策产出 ——
        #304 组合阶段失败期未产出决策,但输入已拉取,partial 证据仍能
        定位失败期日期与该期投影)。bundle 与 input 的 ``features`` 共享
        同一引用,投影结果只读 ``features``/``prices``/``candidates``,
        常驻为小 dict,不持有全量输入。

        #470 后半场:``skip_prefix`` > 0(续跑)时前若干期不经过本流
        (由 stub 前缀流登记 business_date),本流从第 ``skip_prefix`` 期起
        产出与捕获。
        """

        async def _stream() -> AsyncIterator[PortfolioDecisionInput]:
            from finboard_backtest.research_run.factor_screen import (
                _period_cross_section,
            )

            source = iter_decision_inputs(
                self._manifest,
                release_provider_factory=self._release_provider_factory,
                snapshot_provider=self._snapshot_provider,
                process_workers=self._process_workers,
                process_min_symbols=self._process_min_symbols,
                chunk_probe=self._chunk_probe,
                series_provider=self._series_provider,
                suspension_view=suspension_view,
                trading_days_loader=self._trading_days_loader,
                precompute_phase_reporter=self._precompute_phase_reporter,
                precompute_cancel_probe=self._precompute_cancel_probe,
                skip_prefix=skip_prefix,
                prefetch_next_batch=self._prefetch_next_batch,
                verified_market=verified_market,
            )
            try:
                async for item in source:
                    self._period_cross_sections.append(
                        _period_cross_section(
                            item, include_series=self._cross_section_series_capture
                        )
                    )
                    self._business_dates.append(item.business_date)
                    yield item
            finally:
                await _aclose_asyncgen(source)

        return _stream()

    def _resume_prefix_needs_full_load(
        self, resume: tuple[DecisionBundle, ...] | ResumeCheckpointSpool,
    ) -> bool:
        """前缀是否必须走全量装载(#470 后半场消费审计结论,两道门)。

        factor_screen 投影(``_period_cross_sections``)是前缀期唯一的重输入
        消费点:``others`` / ``prices`` 参与 screen 的 forward return 与相关性
        对照,缺期即 screen 口径漂移(期数 / 决策点 / 换手跨期都可能变)。因此
        只要前缀**可能**被 screen 消费,就不走 stub 路径:

        * 门一(manifest 声明):``_cross_section_series_capture`` —— 声明了
          ``u_`` 用户因子的 run 恒走全量(#470 前半场门控,保守超集);
        * 门二(种子实测):seed bundle 的 features 里出现 ``u_`` 观测 ——
          manifest 扫描是保守超集但**可能漏报**(u_ 名只出现在冻结快照观测、
          未写进 manifest 的 run);这类 run 的 ``_period_cross_section`` 靠
          「当期 user 桶非空即回退全量投影」兜底,兜底只能对**已拉取**的期次
          生效,前缀不拉取就兜不住 —— 前缀出现 u_ 观测时必须全量装载。

        两道门都不过 = 前缀无任何 u_ 观测残留可能 → 投影恒不被 screen 消费
        (无 u_ 观测时 ``build_factor_screen_from_periods`` 返回 None),stub
        路径零语义影响。残余情形(前缀干净、续算期出现 u_ 观测)由
        ``_compute_factor_screen`` 的 ``factor_screen_stub_prefix_scope``
        warning 具名记录,不静默。
        """

        return self._cross_section_series_capture or self._resume_observed_user_features(resume)

    @staticmethod
    def _resume_observed_user_features(
        resume: tuple[DecisionBundle, ...] | ResumeCheckpointSpool,
    ) -> bool:
        if isinstance(resume, ResumeCheckpointSpool):
            return resume.has_user_features
        from finboard_data.factor_lab import is_user_factor_name

        return any(
            is_user_factor_name(feature.feature_id)
            for bundle in resume
            for feature in bundle.features
        )

    def _iter_resume_stub_inputs(
        self, resume: tuple[DecisionBundle, ...] | ResumeCheckpointSpool,
    ) -> AsyncIterator[_ResumeReplayStub]:
        """stub-only 前缀装载流 + business_date 登记(#470 后半场)。

        装载域收窄到种子成交 / 持仓涉及的标的(重放只读这些标的的价格与
        乘数;域外标的零消费)。逐期登记 ``business_date`` 而不登记
        factor_screen 投影 —— 消费审计结论:投影(``_period_cross_sections``)
        只有引用 ``u_`` 用户因子的 run 会消费(``others`` / ``prices`` 参与
        screen 的 forward return 与相关性对照),那类 run 不走 stub 路径
        (``_cross_section_series_capture`` 为真时前缀走全量装载,见
        ``decisions()``);无 ``u_`` 因子的 run 投影恒不被消费,登记的
        business_date 只为 #304 partial 证据的期次定位(``compute_partial_
        evidence`` 按 1-based 失败决策序号索引本列表 —— 前缀不登记就会
        错位 / 丢失失败日期)。
        """

        decision_seeds: Sequence[DecisionBundle | ResumeLedgerSeed] = (
            resume.seeds if isinstance(resume, ResumeCheckpointSpool) else resume
        )
        symbols = frozenset(
            symbol
            for bundle in decision_seeds
            for symbol in (
                *(fill.symbol for fill in bundle.fills),
                *(position.symbol for position in bundle.positions),
            )
        )

        async def _stream() -> AsyncIterator[_ResumeReplayStub]:
            source = iter_resume_stub_inputs(
                self._manifest,
                release_provider_factory=self._release_provider_factory,
                snapshot_provider=self._snapshot_provider,
                count=len(resume),
                symbols=symbols,
                suspension_view=self._suspension_view,
                series_provider=self._series_provider,
                trading_days_loader=self._trading_days_loader,
            )
            try:
                async for stub in source:
                    self._business_dates.append(stub.business_date)
                    yield _ResumeReplayStub(
                        business_date=stub.business_date,
                        decision_at=stub.decision_at,
                        lot_info=stub.lot_info,
                        prices=stub.prices,
                        execution_prices=stub.execution_prices,
                    )
            finally:
                await _aclose_asyncgen(source)

        return _stream()

    async def _load(
        self, *, resume: tuple[DecisionBundle, ...] | ResumeCheckpointSpool | None = None,
    ) -> PortfolioPipelineAdapter:
        """装配管线与输入流;``resume`` 非空时按消费审计选择前缀装载方式。

        #470 后半场:``resume`` 非空且 run 未声明 u_ 用户因子时创建 stub
        only 前缀流,主线输入流 ``skip_prefix`` 与之同值 —— 两者必须同生同灭
        (前缀只覆盖一处:要么 stub 流 + 主线跳过,要么全量流从第 0 期起;
        任何「跳过前缀但无人提供前缀」的组合都会让种子校验错位而被拒)。
        声明 u_ 用户因子的 run 保留前缀全量装载 —— factor_screen 的
        ``others`` / ``prices`` 投影必须覆盖前缀期(screen 是 run 产物,
        口径不能因续跑变化),这类 run 的前缀成本本就被 screen 真实消费
        (消费审计见 ``_iter_resume_stub_inputs``)。
        """

        from finboard_backtest.research_run.raw_execution import (
            VerifiedExecutionMarket,
            uses_verified_raw,
        )
        from finboard_backtest.research_run.window import research_window

        manifest = self._manifest
        verified = uses_verified_raw(manifest.parameters)
        verified_market = None
        if verified:
            ref = _bars_release_ref(manifest, self._release_provider_factory)
            provider = self._release_provider_factory(ref.artifact_id)
            days = await _release_trading_days(provider, trading_days_loader=self._trading_days_loader)
            window = research_window(manifest.parameters)
            if window:
                days = [day for day in days if window["decision_start"] <= day <= window["valuation_end"]]
            verified_market = await asyncio.to_thread(
                VerifiedExecutionMarket, self._release_provider_factory, manifest.parameters, days,
            )
        if self._input_iterator is None:
            if not self._suspension_loaded:
                if verified_market is not None:
                    halt_scan_started = perf_counter()
                    records = await asyncio.to_thread(verified_market.full_session_halts)
                    self._suspension_view = SuspensionView(records)
                    record_stage_timing("decision_verified_halt_scan", halt_scan_started)
                else:
                    self._suspension_view = await self._load_suspension_view()
                self._suspension_loaded = True
            skip_prefix = 0
            if resume and not self._resume_prefix_needs_full_load(resume):
                if self._stub_input_iterator is None:
                    self._stub_input_iterator = self._iter_resume_stub_inputs(resume)
                self._stub_prefix_periods = len(resume)
                skip_prefix = len(resume)
            self._input_iterator = self._iter_captured_inputs(
                self._suspension_view, skip_prefix=skip_prefix, verified_market=verified_market,
            )
        return PortfolioPipelineAdapter(
            strategy_kind=self.strategy_kind,
            decision_inputs=self._input_iterator,
            resume_stub_inputs=self._stub_input_iterator,
            resume_mark_from_decision=self._manifest.requires_execution_session_bar,
            verified_market=verified_market,
        )

    async def _reset_input_stream(self) -> None:
        """关闭并重建流式输入(#470:种子被拒的全量重算兜底)。

        预取瘦身后(``aprefetch_inputs`` 只留 stub),种子被拒的「全量重算」
        无法再回放已消费的输入流 —— 关闭旧流(级联收尾加载生成器与特征
        进程池)、**丢弃 stub 前缀流**(#470 后半场:重建后从第 0 期全量
        装载,skip_prefix 归零)、重置捕获投影(重算路径按期重新捕获)、
        下次 ``_load`` 建全新流从第 0 期重拉。代价 = 预计算重建(分钟级);
        该路径仅在种子与冻结输入漂移的病态场景触发(#314 fail-closed,
        宁重算不漂移)。
        """

        iterator = self._input_iterator
        self._input_iterator = None
        stub_iterator = self._stub_input_iterator
        self._stub_input_iterator = None
        self._stub_prefix_periods = 0
        if iterator is not None:
            await _aclose_asyncgen(iterator)
        if stub_iterator is not None:
            await _aclose_asyncgen(stub_iterator)
        self._period_cross_sections = []
        self._business_dates = []

    async def decisions(
        self,
        manifest: ResearchRunManifest,
    ) -> AsyncIterator[DecisionBundle]:
        resume = self._resume_bundles
        resume_all: Iterator[DecisionBundle] | None = None
        pipeline: PortfolioPipelineAdapter | None = None
        pipeline_iter: AsyncIterator[DecisionBundle] | None = None
        accepted_checkpoints = 0
        try:
            if resume is not None:
                if await self._resume_all_completed(resume):
                    # issue #314:全部决策已落库 —— 跳过整段加载
                    # (iter_decision_load_contexts),报告构建只消费读回的
                    # 决策(快速路径标志让 factor_screen 显式跳过;快速路径
                    # 前置已排除需要 screen 的 run)。加载期探针(#306)与
                    # k/N phase(#308)随之不触发 —— 无加载即无加载进度,
                    # phase 直接进入决策执行段。
                    self._fast_path = True
                    resume_all = replay_resume_bundles(resume)
                else:
                    # #470 后半场:续跑时主线输入流从第 len(resume) 期起产出
                    # (skip_prefix),前缀五字段改由 stub-only 装载流预取 ——
                    # 前缀期不再构建完整输入(协方差 / 特征 / 价格序列),
                    # close 历史保留预热数据,daily 与价格特征只预建后缀。
                    pipeline = await self._load(resume=resume)
                    # issue #463:流式输入下 resume_from 的种子校验需要前缀
                    # 冻结输入 —— 先从输入流预取 len(resume) 期(#470 前半场:
                    # 预取只保留 resume 校验/账本重放所需的瘦 stub;后半场:
                    # 五字段由 close 矩阵 + 发布元数据直接构造,完整输入根本
                    # 不构建)。种子被拒时输入流已被预取消费,全量重算经流重建
                    # 从第 0 期重拉(fail-closed,代价 = 预计算重建,罕见路径)。
                    await pipeline.aprefetch_inputs(len(resume))
                    if not pipeline.resume_from(
                        resume, defer_features=self._stub_prefix_periods == len(resume),
                    ):
                        # 种子被拒(数量/时序与冻结输入不一致):整段回退全量
                        # 重算(#314 fail-closed 兜底,宁重算不漂移)。
                        self._resume_bundles = None
                        if isinstance(resume, ResumeCheckpointSpool):
                            resume.close()
                        await self._reset_input_stream()
                        pipeline = await self._load()
                    elif self._stub_prefix_periods == len(resume):
                        accepted_checkpoints = len(resume)
                # #470 前半场:种子已移交快速路径本地变量或组合管线(后者
                # 消费期破坏性释放);signal_engine 侧两处引用(实例属性 +
                # 本地变量)即刻放空,不再把整个前缀钉到 run 结束。
                self._resume_bundles = None
                resume = None
            collected: list[DecisionLedgerRecord] = []
            if resume_all is not None:
                for decision in resume_all:
                    yield decision
                    # issue #473:append 账本级记录 —— yield 出去的仍是完整
                    # bundle(coordinator 校验/持久化用),列表只留落库后的
                    # 账本投影(消费审计:equity 曲线只读 fills/positions/
                    # ledger.cash,candidates 不再钉住)。
                    collected.append(decision_ledger_record(decision))
                    del decision
                # 快速路径种子消费完毕,末个整前缀引用随之释放(#470)。
                resume_all = None
            else:
                if pipeline is None:
                    pipeline = await self._load()
                pipeline_iter = pipeline.decisions(manifest)
                async for decision in pipeline_iter:
                    if accepted_checkpoints:
                        self._accepted_checkpoint = decision
                        accepted_checkpoints -= 1
                    try:
                        yield decision
                    finally:
                        self._accepted_checkpoint = None
                    # issue #473:同上 —— 落库后即弃 candidates/features 重引用,
                    # 列表只留账本级记录;factor_screen 投影在输入拉取时已
                    # 捕获,与本列表无关。
                    collected.append(decision_ledger_record(decision))
            # 多期回放:决策全部产出后按冻结行情构建每日权益曲线(离线圈内,
            # 只在 coordinator 完整消费决策后执行;中断时曲线保持为空)。
            if (
                # 这里用执行时 manifest 判定,避免 replica 的 manifest 与
                # 构造期 manifest 不一致(重放时参数不变,两者等价)。
                execution_mode_for(manifest.parameters)
                is ResearchExecutionMode.MULTI_PERIOD
                and collected
            ):
                verified_curve = pipeline.verified_equity_curve if pipeline is not None else ()
                if verified_curve:
                    self._equity_curve = verified_curve
                else:
                    release_ref = _bars_release_ref(manifest, self._release_provider_factory)
                    provider = self._release_provider_factory(release_ref.artifact_id)
                    self._equity_curve = await build_daily_equity_curve(
                        provider, manifest, collected,
                        trading_days_loader=self._trading_days_loader,
                    )
            # 基准曲线(issue #184):两种执行模式都按 benchmark_config.symbol
            # 从冻结发布取行情;缺失落空曲线,由 build_report 记 warning。
            self._benchmark_curve = await _load_benchmark_curve(
                manifest, self._release_provider_factory
            )
            benchmark_overrides = manifest.benchmark_config.get("overrides")
            if isinstance(benchmark_overrides, dict) and "exposure_symbol" in benchmark_overrides:
                from finboard_data.index_returns import DAILY_CLOSE_TOTAL_RETURN

                code = benchmark_overrides["exposure_symbol"]
                if (manifest.parameters.get("execution_price_mode") != "verified_raw"
                        or not isinstance(code, str) or len(self._equity_curve) < 2):
                    raise ValueError("exposure_benchmark_requires_verified_raw")
                reference = _bars_release_ref(manifest, self._release_provider_factory)
                provider = self._release_provider_factory(reference.artifact_id)
                if provider.release.instrument(code).index_return_basis != DAILY_CLOSE_TOTAL_RETURN:
                    raise ValueError("exposure_benchmark_total_return_required")
                closes = await load_benchmark_closes(
                    provider, code, self._equity_curve[0].trade_date, self._equity_curve[-1].trade_date,
                )
                full, matched = compare_daily_exposure(self._equity_curve, closes)
                self._exposure_benchmark = {
                    "symbol": code,
                    "release_id": reference.artifact_id,
                    "release_checksum": reference.checksum,
                    "sample_sessions": len(closes),
                    "return_basis": DAILY_CLOSE_TOTAL_RETURN,
                    "weight_time": "previous_close",
                    "full_exposure_return": float(full),
                    "matched_exposure_return": float(matched),
                }
            # issue #217:用户因子 screen 指标 —— 尽力而为,计算失败只记
            # warning 不把 run 打挂(展示层指标,不影响决策/账本语义)。
            # issue #304:组合阶段拒绝时由 compute_partial_evidence 走同一补算。
            await self._compute_factor_screen(manifest)
        finally:
            # issue #463:组合管线生成器随本生成器退出(耗尽 / 关闭 / 抛错)
            # 即关闭,级联收尾输入流 → 加载生成器 → 特征进程池(aclose 对
            # 已耗尽 / 已关闭的生成器为 no-op)。
            if pipeline_iter is not None:
                await _aclose_asyncgen(pipeline_iter)

    async def _compute_factor_screen(self, manifest: ResearchRunManifest) -> str | None:
        """用户因子 screen 指标(issue #217/#304):尽力而为,幂等。

        成功把结果暂存 ``self._factor_screen``(report 阶段取用)并返回
        None;失败记具名 warning 并返回失败原因(不把 run 打挂)。已有
        结果不重算。issue #463:计算只消费逐期捕获的横截面投影(不再持有
        全量冻结输入);快速路径(#314)前置已排除需要 screen 的 run,
        经 ``_fast_path`` 显式跳过,行为与旧「inputs 置空即跳过」等值。
        """
        if (
            self._factor_screen is not None
            or self._fast_path
            or not self._period_cross_sections
        ):
            return None
        try:
            from finboard_backtest.research_run.factor_screen import (
                build_factor_screen_from_periods,
            )

            self._factor_screen = await build_factor_screen_from_periods(
                manifest,
                self._period_cross_sections,
                self._release_provider_factory,
            )
            if self._factor_screen is not None and self._stub_prefix_periods:
                # #470 后半场防御性可见性:stub 前缀路径只在 manifest 扫描
                # 判定「无 u_ 用户因子」时启用(那时 screen 恒为 None);这里
                # 出现非空 screen 说明有 u_ 观测绕过了扫描(理论不可能),
                # 其口径只覆盖续算期次 —— 具名 warning 记录,不静默。
                logger.warning(
                    "research_run.factor_screen_stub_prefix_scope",
                    run_id=manifest.run_id,
                    stub_prefix_periods=self._stub_prefix_periods,
                    screen_periods=len(self._period_cross_sections),
                    message=(
                        "stub 前缀路径下 factor_screen 仅覆盖续算期次:"
                        "manifest 未声明 u_ 用户因子但观测中出现 u_ 特征,"
                        "前缀期投影未捕获(不冒充全期次口径)"
                    ),
                )
            return None
        except Exception as exc:
            logger.warning(
                "factor_screen_computation_failed",
                run_id=manifest.run_id,
                exc_info=True,
            )
            return f"factor_screen_computation_failed: {exc}"

    async def compute_partial_evidence(
        self,
        manifest: ResearchRunManifest,
        *,
        completed_decisions: int,
    ) -> dict[str, JsonValue] | None:
        """组合阶段硬约束拒绝后的部分证据补算(issue #304,#463 前缀口径)。

        factor_screen 只依赖冻结决策输入的投影(与组合阶段是否失败无关);
        这里基于**已拉取的前缀捕获**(#463:输入经 :meth:`_iter_captured_inputs`
        拉取即登记,失败期次在内)尽力补算并暂存,``build_report`` 照常携带。
        拒绝路径不再全量重拉输入流(旧行为 ``_ensure_full_captures`` 对 556 期
        全市场 run 意味着重建 loader / close 矩阵 / 特征预计算的 3-6 小时
        单核重算,而多数 run 无 u_ 用户因子、screen 产物为 None,毫无产出,
        期间 phase 指纹冻结还会撞 #306 僵尸击杀形成重试死循环)。引用 u_
        用户因子(screen 有真实产出)的 run,前缀 screen 口径与全期次不同
        —— marker.warnings 追加 ``factor_screen_prefix_scope`` 具名条目说明
        覆盖 0..N 期;无 u_ 因子时 screen 本就 None,零额外动作。

        返回 partial 标记(失败决策 1-based 定位 + 补算 warning),无已拉取
        输入可补算时返回 None。本方法不改变失败语义,只保留不依赖组合阶段
        的证据;失败决策的日期取自同序号的前缀捕获(该决策未产出,runner
        只知道已完成期数)。
        """
        if self._fast_path:
            return None
        if not self._business_dates:
            return None
        marker: dict[str, JsonValue] = {
            "completed_decisions": completed_decisions,
            "failed_decision_index": completed_decisions + 1,
        }
        if completed_decisions < len(self._business_dates):
            marker["decision_date"] = self._business_dates[completed_decisions].isoformat()
        warnings: list[JsonValue] = []
        screen_failure = await self._compute_factor_screen(manifest)
        if screen_failure is not None:
            warnings.append(screen_failure)
        if self._factor_screen is not None:
            # u_ 因子分档:screen 有真实产出时,其口径是已拉取的前缀期次
            # (0..N)而非全期次 —— 拒绝路径的证据照实标注,不冒充全量。
            warnings.append(
                {
                    "factor_screen_prefix_scope": True,
                    "screen_periods": len(self._period_cross_sections),
                    "message": (
                        "factor_screen 基于拒绝时已拉取的前缀期次(0..N)计算,"
                        "不代表全期次口径(issue #463:拒绝路径不再全量重拉输入)"
                    ),
                }
            )
        if warnings:
            marker["warnings"] = warnings
        return marker

    def build_report(
        self,
        manifest: ResearchRunManifest,
        decisions: Sequence[DecisionLedgerView],
    ) -> ResearchRunReport:
        # issue #463:delegate 只读 decisions 与权益 / 基准曲线,不读决策
        # 输入 —— 传空元组,流式化后适配器不再持有全量输入。
        # issue #473:decisions 为账本视图(runner 传 DecisionLedgerRecord)。
        delegate = PortfolioPipelineAdapter(
            strategy_kind=self.strategy_kind,
            decision_inputs=(),
        )
        report = delegate.build_report(
            manifest,
            decisions,
            equity_curve=self._equity_curve,
            benchmark_curve=self._benchmark_curve,
        )
        if self._factor_screen is not None:
            report = replace(report, factor_screen=self._factor_screen)
        if self._exposure_benchmark is not None:
            report = replace(report, exposure_benchmark=self._exposure_benchmark)
        return report


def _resolve_period_feature_process_config(
    settings_factory: Callable[[], Any] | None,
) -> tuple[int, int]:
    """从 settings 解析价格特征进程池 worker 数及启用进程池的标的数门槛。

    ``research_price_feature_process_workers``(默认 4,0 = 关闭);settings
    工厂缺失 / 抛错 / 返回 None 一律按 0(进程内协程路径)处理 —— 该配置
    只是性能开关,解析失败不能阻断 run 入口。
    """
    if settings_factory is None:
        return 0, 0
    try:
        settings = settings_factory()
    except Exception:
        logger.warning(
            "research_run.process_workers_settings_unavailable",
            message="settings 工厂抛错,逐期价格特征多进程关闭",
        )
        return 0, 0
    if settings is None:
        return 0, 0
    try:
        value = int(getattr(settings, "research_price_feature_process_workers", 0) or 0)
        minimum = int(getattr(settings, "research_price_feature_process_min_symbols", 0) or 0)
    except (TypeError, ValueError):
        return 0, 0
    return max(0, value), max(0, minimum)


def build_signal_engine_adapter_factory(
    session_maker: async_sessionmaker[Any],
    *,
    release_root: str | Path | None = None,
    settings_factory: Callable[[], Any] | None = None,
    prefetch_next_batch: bool = True,
) -> Callable[[ResearchRunManifest], ResearchStrategyAdapter]:
    """构造 CLI 可注入的 ``AdapterFactory``(multi_factor / user_code 分发)。

    延迟导入 persistence / data 依赖(finboard-backtest 不直接依赖
    finboard-persistence);其余规格继续明确报 not_implemented。
    ``settings_factory`` 供 user_code 沙箱调用方解析镜像/资源限制/代码仓库
    路径(#218)与 multi_period 逐期特征进程池 worker 数(#288);缺省时
    user_code 运行在加载期报 sandbox 未启用、特征走进程内协程路径。
    """

    def _factory(manifest: ResearchRunManifest) -> ResearchStrategyAdapter:
        from finboard_backtest.research_run.raw_execution import frozen_execution_refs
        from finboard_data.releases import FrozenReleaseProvider
        from finboard_persistence import FeatureSnapshotRepository

        root = Path(
            release_root
            if release_root is not None
            else os.getenv("FINBOARD_DATA_RELEASE_ROOT", "data_releases")
        )

        # manifest 冻结的 release checksum 即 DB release_checksum(issue #202):
        # 锚定校验替代代码版本敏感的整清单重算,worker 与发布端代码漂移不误伤。
        release_checksums = {ref.artifact_id: ref.checksum for ref in manifest.dataset_releases}
        for release_id, checksum in frozen_execution_refs(manifest.parameters).values():
            if release_checksums.setdefault(release_id, checksum) != checksum:
                raise ValueError(f"raw_execution_release_checksum_conflict: {release_id}")

        # issue #287:provider 按 release_id 在本 run(工厂闭包)内 memoize。
        # 发布不可变且 checksum 已由 manifest 锚定,实例复用使逐文件 SHA256
        # 校验缓存(_verified)与 manifest 加载每发布只付一次 —— 此前 loader
        # 每决策 3 处调用工厂,per-instance 校验缓存被打穿、每次重验整文件。
        # 缓存生命周期 = 闭包生命周期 = 单次 run 适配器,无跨 run / 跨事件
        # 循环共享的可变状态。
        provider_memo: dict[str, FrozenReleaseProvider] = {}

        def _release_factory(release_id: str) -> FrozenReleaseProvider:
            provider = provider_memo.get(release_id)
            if provider is not None:
                logger.debug("research_run.release_provider_reused", release_id=release_id)
                return provider
            provider = FrozenReleaseProvider(
                release_root=root,
                release_id=release_id,
                expected_checksum=release_checksums.get(release_id),
            )
            provider_memo[release_id] = provider
            logger.debug("research_run.release_provider_created", release_id=release_id)
            return provider

        async def _snapshot_provider(snapshot_id: str) -> object:
            async with session_maker() as session:
                return await FeatureSnapshotRepository(session).get(snapshot_id)

        # issue #360:因子序列工件读取回调(与 _snapshot_provider 同域;
        # 未声明 series 的 run 不触发任何读取)。
        # issue #450:序列工件按 series_id 在本 run(工厂闭包)内 memoize
        # (#287 provider_memo 同构)。序列记录是不可变 frozen dataclass 且
        # 内容寻址(同 series_id 必然同内容),跨决策期共享安全;``get`` 每次拉
        # 整行(values JSON 可达数十 MB)+ 全量反序列化,逐期 x 逐序列的重复
        # 读取此前是加载期主导热点 —— memo 后每 run 每序列至多一次 DB 读取。
        # 缓存生命周期 = 闭包生命周期 = 单次 run 适配器,无跨 run 共享。
        # issue #463:工件根目录随 settings 传递(缺省/解析失败回退 repo
        # 默认);工件行的 record.values 为惰性映射,单日 get 首访才读
        # parquet 并验 sha256(同步段毫秒~百毫秒级,加载期一次性)。
        settings_artifact_root: str | Path | None = None
        if settings_factory is not None:
            try:
                candidate = getattr(
                    settings_factory(), "factor_series_artifact_root", None
                )
            except Exception:
                candidate = None
            if isinstance(candidate, (str, Path)):
                settings_artifact_root = candidate

        series_memo: dict[str, object] = {}

        async def _series_provider(series_id: str) -> object:
            cached = series_memo.get(series_id)
            if cached is not None:
                logger.debug("research_run.series_record_reused", series_id=series_id)
                return cached
            from finboard_persistence import FactorSeriesRepository

            async with session_maker() as session:
                # settings 未提供 root 时按旧签名构造(注入的替身 repo 兼容)
                repo = (
                    FactorSeriesRepository(session, artifact_root=settings_artifact_root)
                    if settings_artifact_root is not None
                    else FactorSeriesRepository(session)
                )
                record = await repo.get(series_id)
            if record is not None:
                series_memo[series_id] = record
                logger.debug("research_run.series_record_created", series_id=series_id)
            return record

        # issue #306:加载期分块探针 —— run status / job cancel_requested 轮询 +
        # 加载进度上报。打断路径(run 被外部标 interrupted 等)在此秒级感知,
        # 不再出现「run 已 interrupted、job 靠心跳续租僵死 7.5 小时」的僵尸。
        # 按 manifest.run_id 在工厂闭包内构造,与 provider memo 同生命周期。
        chunk_probe = build_run_interrupt_probe(session_maker, manifest.run_id)
        # issue #450:预计算段 phase 进度上报器(与探针同生命周期 = 单次 run;
        # 覆盖 close / daily 矩阵预建长段的 0/N 盲区)。
        precompute_phase_reporter = build_run_phase_reporter(
            session_maker, manifest.run_id
        )
        # issue #450 追续:预计算段取消探针(只查不报)——预建长段此前是
        # 取消检查空白区,cancel_requested 要等首个分块边界才被看见。
        precompute_cancel_probe = build_run_cancel_probe(
            session_maker, manifest.run_id
        )

        # issue #396:停复牌视图 + trade_cal 日历 DB 优先回调(与 provider
        # memo 同生命周期 = 单次 run)。两个回调都尽力而为:research_suspensions
        # 批次不存在 / trade_cal 表不可用时返回 None,消费端行为与历史一致。
        suspension_memo: dict[str, SuspensionView | None] = {}

        async def _suspension_view_factory() -> SuspensionView | None:
            if "view" in suspension_memo:
                return suspension_memo["view"]
            from finboard_persistence import ResearchDatasetRepository

            view: SuspensionView | None = None
            try:
                release_ref = _bars_release_ref(manifest, _release_factory)
                release = _release_factory(release_ref.artifact_id).release
                async with session_maker() as session:
                    records = await ResearchDatasetRepository(
                        session
                    ).list_suspensions_as_of(
                        start_date=release.start_date,
                        end_date=release.end_date,
                        decision_at=datetime.now(UTC),
                        source="tushare",
                    )
                    await session.commit()
                view = SuspensionView(
                    [
                        (item.trade_date, item.symbol, item.available_at)
                        for item in records
                        if item.suspend_kind == "suspension_day"
                    ]
                )
            except Exception as exc:
                logger.warning(
                    "research_run.suspension_view_unavailable",
                    run_id=manifest.run_id,
                    error=str(exc),
                    message="停复牌研究数据不可用,本次 run 不做停牌标注/拒单(行为不变)",
                )
            suspension_memo["view"] = view
            return view

        trading_days_memo: dict[str, list[date] | None] = {}

        async def _trading_days_loader() -> list[date] | None:
            if "days" in trading_days_memo:
                return trading_days_memo["days"]
            from finboard_persistence import TradeCalRepository

            days: list[date] | None = None
            try:
                async with session_maker() as session:
                    db_days = await TradeCalRepository(session).list_trading_days()
                    await session.commit()
                days = sorted(db_days) or None
            except Exception as exc:
                logger.warning(
                    "research_run.trade_cal_unavailable",
                    run_id=manifest.run_id,
                    error=str(exc),
                    message="trade_cal 日历不可用,发布交易日回退 bar 并集推导(行为不变)",
                )
            trading_days_memo["days"] = days
            return days

        if manifest.strategy_kind == "futures_tsmom":
            from finboard_backtest.research_run.futures_engine import FuturesResearchAdapter

            return FuturesResearchAdapter(_release_factory)

        if manifest.strategy_kind == "user_code":
            from finboard_backtest.research_run.user_code_engine import (
                UserCodeStrategyAdapter,
            )

            return UserCodeStrategyAdapter(
                manifest=manifest,
                release_provider_factory=_release_factory,
                snapshot_provider=_snapshot_provider,  # type: ignore[arg-type]
                settings_factory=settings_factory,
                chunk_probe=chunk_probe,
                series_provider=_series_provider,  # type: ignore[arg-type]
                precompute_phase_reporter=precompute_phase_reporter,
                precompute_cancel_probe=precompute_cancel_probe,
                trading_days_loader=_trading_days_loader,
                suspension_view_factory=_suspension_view_factory,
            )

        if manifest.strategy_kind not in SIGNAL_ENGINE_STRATEGY_KINDS:
            from finboard_backtest.background_jobs.contracts import ExecutorError

            raise ExecutorError(
                code="signal_engine_not_implemented",
                summary=(
                    f"信号引擎当前仅支持 {sorted(SIGNAL_ENGINE_STRATEGY_KINDS)}"
                    f"+user_code+futures_tsmom 规格;{manifest.strategy_kind} 尚未实现"
                ),
                retryable=False,
            )

        process_workers, process_min_symbols = _resolve_period_feature_process_config(
            settings_factory
        )
        return SignalEnginePipelineAdapter(
            manifest=manifest,
            release_provider_factory=_release_factory,
            snapshot_provider=_snapshot_provider,  # type: ignore[arg-type]
            process_workers=process_workers,
            process_min_symbols=process_min_symbols,
            chunk_probe=chunk_probe,
            series_provider=_series_provider,  # type: ignore[arg-type]
            suspension_view_factory=_suspension_view_factory,
            trading_days_loader=_trading_days_loader,
            precompute_phase_reporter=precompute_phase_reporter,
            precompute_cancel_probe=precompute_cancel_probe,
            prefetch_next_batch=prefetch_next_batch,
        )

    return _factory


__all__ = [
    "SIGNAL_ENGINE_STRATEGY_KINDS",
    "DecisionLoadContext",
    "LoadChunkProbe",
    "LoadPhaseReporter",
    "SignalEnginePipelineAdapter",
    "TradingDaysLoader",
    "build_daily_equity_curve",
    "build_decision_inputs",
    "build_decision_load_contexts",
    "build_normalized_signals",
    "build_run_interrupt_probe",
    "build_run_phase_reporter",
    "build_signal_engine_adapter_factory",
    "decision_schedule_dates_gate_error",
    "enqueue_decision_dates",
    "enqueue_trading_days",
    "evaluate_feature_graph",
    "evaluate_signal_rules",
    "iter_decision_inputs",
    "iter_decision_load_contexts",
    "single_shot_snapshot_gate_error",
]
