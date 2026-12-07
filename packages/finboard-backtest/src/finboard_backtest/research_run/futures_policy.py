"""期货研究的发布绑定与可执行规格门。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TypedDict

from finboard_backtest.strategy_spec.contracts import (
    AllocationMethod,
    ConstraintName,
    ExecutionTiming,
    FeatureKind,
    FeatureOperator,
    ResearchStrategySpec,
    RiskExitType,
    SignalAction,
    SignalComparator,
)
from finboard_backtest.strategy_spec.universe_precheck import UniversePoolPreview
from finboard_data.futures_inputs import normalize_futures_symbol
from finboard_data.releases import ReleaseDatasetKind, ResearchDatasetRelease
from finboard_shared.types import AssetClass, Market

from .contracts import resolve_decision_schedule
from .window import research_window

FUTURES_INPUT_KEY = "futures_execution"
FUTURES_EXECUTION_VERSION = "daily_exchange_settlement_v1"
FUTURES_PIPELINE_VERSION = "futures_daily_v1"

_LIMITS = {ConstraintName.MARGIN, ConstraintName.LIQUIDITY, ConstraintName.ASSET_CLASS_CAP}


class FuturesReleaseBinding(TypedDict):
    version: str
    release_id: str
    contracts: list[str]


def futures_spec_error(
    spec: ResearchStrategySpec,
    parameters: Mapping[str, object],
    *,
    portfolio_overrides: Mapping[str, object],
    risk_overrides: Mapping[str, object],
    fee_overrides: Mapping[str, object],
) -> str | None:
    if resolve_decision_schedule(parameters) is None:
        return "期货研究需要 decision_schedule"
    if (
        portfolio_overrides
        or risk_overrides
        or set(fee_overrides) - {"slippage_bps"}
        or parameters.get("execution_price_mode") is not None
    ):
        return "期货组合与风控取冻结规格, 手续费取逐合约规则, 只接受费用倍率和滑点压力"
    execution = spec.execution_model
    if (
        execution.timing is not ExecutionTiming.NEXT_OPEN
        or execution.matching_model_version != "v2"
        or not execution.enforce_lot_size
        or not execution.enforce_price_limits
        or execution.minimum_commission != 0
        or execution.sell_tax_rate != 0
    ):
        return "期货研究只支持次交易日开盘、整手、涨跌停检查和冻结逐合约费用"
    universe = spec.universe
    if (
        universe.markets != (Market.FUTURE,)
        or universe.asset_classes != (AssetClass.DERIVATIVE,)
        or universe.min_market_cap is not None
        or universe.max_market_cap is not None
        or universe.ranking is not None
        or universe.excluded_event_types
        or set(universe.required_data_fields) - {"price", "average_amount"}
        or universe.missing_data_policy.value != "exclude"
    ):
        return "期货候选池支持具体合约、挂牌天数、价格、成交额和覆盖率筛选"
    for code in universe.explicit_symbols:
        if normalize_futures_symbol(code) != code:
            return f"期货候选池需要标准逐合约代码: {code}"
    policy = spec.portfolio_policy
    limits = {ref.name: ref.limit for ref in policy.constraint_refs}
    if (
        policy.allocation_method is not AllocationMethod.VOLATILITY_SCALED
        or not set(policy.investable_actions) <= {SignalAction.BUY, SignalAction.SELL}
        or set(limits) != _LIMITS
        or len(policy.constraint_refs) != len(_LIMITS)
        or any(value is None or not 0 < value <= 1 for value in limits.values())
    ):
        return "期货研究需声明波动率分配、保证金、参与率和交易所敞口上限"
    if any(
        rule.enabled and rule.rule_type is not RiskExitType.PORTFOLIO_DRAWDOWN_DERISK
        for rule in spec.risk_exit_policy.rules
    ):
        return "期货日级研究目前支持组合回撤降仓"
    by_id = {node.node_id: node for node in spec.feature_graph.nodes}
    for node in spec.feature_graph.nodes:
        if node.operator is FeatureOperator.IDENTITY:
            if node.kind is not FeatureKind.MARKET_INPUT or node.source != "close":
                return "期货动量入口必须为合约收盘价"
        elif node.operator is FeatureOperator.RETURN:
            if (
                not node.window
                or len(node.inputs) != 1
                or by_id[node.inputs[0]].operator is not FeatureOperator.IDENTITY
            ):
                return "期货动量收益节点需要收盘价和回看窗口"
        elif node.operator is not FeatureOperator.WEIGHTED_SUM or not node.weights:
            return f"暂不支持的期货特征: {node.operator.value}"
    if any(
        rule.threshold is None
        or rule.comparator not in {SignalComparator.GREATER_THAN, SignalComparator.LESS_THAN}
        or rule.action not in {SignalAction.BUY, SignalAction.SELL}
        for rule in spec.signal_rules.rules
    ):
        return "期货动量信号支持阈值比较后建立多头或空头"
    return None


def bind_futures_release(
    spec: ResearchStrategySpec,
    releases: Sequence[ResearchDatasetRelease],
    bars: ResearchDatasetRelease,
    parameters: Mapping[str, object],
    *,
    scope_symbols: Sequence[str] = (),
) -> FuturesReleaseBinding:
    matching = [
        row for row in releases if row.dataset_kind is ReleaseDatasetKind.FUTURES_EXECUTION_DAILY
    ]
    if len(matching) != 1 or bars.adjustment != "none" or matching[0].adjustment != "none":
        raise ValueError("期货研究需要未复权 bars 主发布和唯一的 futures_execution_daily 发布")
    execution = matching[0]
    window = research_window(dict(parameters))
    start = window["warmup_start"] if window else bars.start_date
    end = window["valuation_end"] if window else bars.end_date
    if start < execution.start_date or end > execution.end_date:
        raise ValueError("期货执行发布未覆盖预热和估值窗口")
    if start < bars.start_date or end > bars.end_date:
        raise ValueError("bars 主发布未覆盖预热和估值窗口")
    bars_contracts = {
        item.code
        for item in bars.instruments
        if item.ready and item.asset_class is AssetClass.DERIVATIVE and item.market is Market.FUTURE
    }
    explicit = set(spec.universe.explicit_symbols)
    filter_symbols = set(scope_symbols)
    if filter_symbols:
        if explicit - filter_symbols:
            raise ValueError("规格合约超出 DataScope")
        bars_contracts &= filter_symbols
    candidates: set[str] = set()
    for symbol in explicit or bars_contracts:
        try:
            concrete = normalize_futures_symbol(symbol) == symbol
        except ValueError:
            concrete = False
        if concrete:
            candidates.add(symbol)
    if not candidates or explicit - candidates:
        raise ValueError("候选池需要至少一个真实月份合约")
    members = {item.code: item for item in execution.instruments if item.ready}
    missing = sorted(candidates - (members.keys() & bars_contracts))
    if missing:
        raise ValueError(f"bars 或期货执行发布缺少具体合约: {', '.join(missing[:8])}")
    if any(members[code].coverage_pct < spec.universe.min_data_completeness for code in candidates):
        # coverage_pct 的单位由 manifest 定义为 [0, 1]。
        raise ValueError("逐合约执行覆盖率未达到冻结候选池要求")
    return {
        "version": FUTURES_EXECUTION_VERSION,
        "release_id": execution.release_id,
        "contracts": sorted(candidates),
    }


def preview_futures_universe(
    spec: ResearchStrategySpec,
    releases: Sequence[ResearchDatasetRelease],
    bars: ResearchDatasetRelease,
) -> UniversePoolPreview:
    # 规格预检只核对发布与候选池。提交时再校验用户选择的决策日历。
    params: dict[str, object] = {"decision_schedule": {"kind": "daily"}}
    error = futures_spec_error(
        spec, params, portfolio_overrides={}, risk_overrides={}, fee_overrides={},
    )
    if error:
        raise ValueError(error)
    binding = bind_futures_release(spec, releases, bars, params)
    count = len(binding["contracts"])
    return UniversePoolPreview(count, count, {}, (), (), explicit_total=len(spec.universe.explicit_symbols))
