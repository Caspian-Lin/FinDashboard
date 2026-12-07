"""ResearchRun 的强制组合风控与确定性研究成交编排(issue #91)。

本模块只消费冻结研究输入并生成 ``RR-`` 命名空间产物。它不导入 Broker、
实盘 OrderManager、PositionManager 或风控包,也不会把研究订单转换为实盘请求。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
from time import perf_counter, thread_time
from typing import Any, NamedTuple, cast

import numpy as np
import structlog

from finboard_backtest.metrics import sharpe_from_equity_values, total_return
from finboard_backtest.portfolio.allocators import AllocationError
from finboard_backtest.portfolio.builder import (
    PortfolioBuildInput,
    PortfolioBuildResult,
    SignalConflictPolicy,
    build_portfolio,
    to_research_constraint_outcomes,
    to_research_rebalance_instructions,
    to_research_targets,
)
from finboard_backtest.portfolio.contracts import (
    MAX_WEIGHT_EPSILON,
    AssetLotInfo,
    CovarianceFailureMode,
    PortfolioConstraints,
    RebalancePlan,
    RiskFactorLimit,
    Signal,
)
from finboard_backtest.portfolio.covariance import CovarianceEstimate
from finboard_backtest.portfolio.exits import (
    ExitPositionSnapshot,
    execute_risk_exit_policy,
)
from finboard_backtest.portfolio.feasibility import (
    CapitalFeasibilityInput,
    evaluate_capital_tiers,
)
from finboard_backtest.portfolio.sizing import (
    PositionSnapshot,
    SizingError,
    SizingInput,
    solve_sizing,
)
from finboard_backtest.research_run.adapters import (
    SUPPORTED_RESEARCH_STRATEGIES,
    validate_strategy_dataset_capabilities,
)
from finboard_backtest.research_run.checkpoint_resume import (
    ResumeCheckpointSpool,
    ResumeLedgerSeed,
    replay_resume_bundles,
)
from finboard_backtest.research_run.config_overrides import (
    FEE_POLICY_VERSION,
    RankBuffer,
    effective_max_risk_contribution,
    merge_fee_overrides,
    merge_risk_exit_policy,
    rank_buffer_from_overrides,
    research_fee_multiplier,
    section_overrides,
)
from finboard_backtest.research_run.contracts import (
    MATRIX_DIGEST_COVARIANCE_POLICY_VERSION,
    TURNOVER_PROJECTION_POLICY_VERSION,
    CapitalTierOutcome,
    ConstraintOutcome,
    DecisionBundle,
    DecisionLedgerView,
    EquityPoint,
    FeatureValue,
    LedgerSnapshot,
    NormalizedSignal,
    RawOrderEvidence,
    RebalanceInstruction,
    ResearchConstraintViolationError,
    ResearchFill,
    ResearchFillAction,
    ResearchOrder,
    ResearchOrderStatus,
    ResearchPipelineEvidence,
    ResearchPosition,
    ResearchPositionSide,
    ResearchRiskState,
    ResearchRunManifest,
    ResearchRunReport,
    RiskExitOutcome,
    UniverseCandidate,
    UnsupportedResearchCapabilityError,
    canonical_json_digest,
    canonical_json_normalized,
    execution_mode_for,
    iter_canonical_json_parts,
    pipeline_output_checksum,
    stable_checksum,
)
from finboard_backtest.research_run.fee_schedule import (
    historical_stamp_duty_rate,
    verified_stamp_duty_schedule,
)
from finboard_backtest.research_run.raw_execution import (
    ActionAccount,
    Entitlement,
    RawOpenPolicy,
    VerifiedExecutionMarket,
    frozen_execution_refs,
    raw_open_policy,
    uses_verified_raw,
)
from finboard_backtest.research_run.stage_timing import measure_stage, record_stage_timing
from finboard_backtest.strategy_spec.contracts import (
    AllocationMethod,
    ConstraintName,
    ExecutionModel,
    RiskExitPolicy,
)
from finboard_backtest.strategy_spec.contracts import (
    SignalConflictPolicy as SpecSignalConflictPolicy,
)
from finboard_backtest.strategy_spec.registry import get_strategy_capability
from finboard_shared.types import InstrumentType, Market

logger = structlog.get_logger(__name__)

type RankSignalResolver = Callable[[Mapping[str, str]], tuple[NormalizedSignal, ...]]


@dataclass(frozen=True, slots=True)
class DeferredCovariance:
    """候选池估计的覆盖范围和按需求值入口。"""

    tickers: frozenset[str]
    evaluate: Callable[[], CovarianceEstimate | None]
    validate_skipped_input: Callable[[], None] | None = None


@dataclass(frozen=True, slots=True)
class PortfolioDecisionInput:
    """一个决策时点的冻结研究输入,不含目标、订单、成交或持仓结果。"""

    business_date: date
    decision_at: datetime
    execution_at: datetime
    candidates: tuple[UniverseCandidate, ...]
    features: tuple[FeatureValue, ...]
    signals: tuple[NormalizedSignal, ...]
    prices: dict[str, float]
    execution_prices: dict[str, float]
    lot_info: dict[str, AssetLotInfo]
    input_artifact_ids: tuple[str, ...]
    covariance: CovarianceEstimate | None = None
    sleeve_map: dict[str, str] = field(default_factory=dict)
    disabled_symbols: frozenset[str] = frozenset()
    betas: dict[str, float] = field(default_factory=dict)
    realized_volatility: dict[str, float] = field(default_factory=dict)
    atr: dict[str, float] = field(default_factory=dict)
    fill_ratio_by_symbol: dict[str, float] = field(default_factory=dict)
    rejected_symbols: frozenset[str] = frozenset()
    # issue #396:执行日全天停牌的标的 —— 当日指令一律拒单(fail-visible),
    # 不再按停牌前最后一个可见 close 静默「昨收成交」。空集 = 无停牌信息,
    # 行为与历史一致;checksum 按「空键省略」语义,存量 run 零漂移。
    suspended_symbols: frozenset[str] = frozenset()
    #: 决策日 close 序列读取回调(close 矩阵前缀切片,纯同步零 IO,2026-09-13
    #: 事故修复):协方差覆盖回退用 —— 池内估计的 ``tickers`` 未覆盖全部目标
    #: 标的(持仓掉出选股池 / 停牌 / 历史不足)或池内估计为 None 时,按
    #: 「信号标的与当前持仓」重建协方差。None = 不启用回退(矩阵缺失仍由
    #: fail_closed 拒绝,行为与历史一致)。
    close_series_provider: Callable[[Sequence[str]], Mapping[str, Sequence[float]]] | None = (
        None
    )
    deferred_covariance: DeferredCovariance | None = None
    position_scores: dict[str, float] = field(default_factory=dict)
    allow_execution_bar_gap: bool = False
    rank_signal_resolver: RankSignalResolver | None = None
    fee_instruments: Mapping[str, tuple[Market, InstrumentType]] = field(default_factory=dict)
    gross_target: float | None = None

    def __post_init__(self) -> None:
        for name, value in (
            ("decision_at", self.decision_at),
            ("execution_at", self.execution_at),
        ):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{name} 必须带时区")
        if self.execution_at <= self.decision_at:
            raise ValueError("研究成交时间必须晚于决策时间,禁止同 Bar 成交")
        if self.decision_at.date() < self.business_date:
            raise ValueError("decision_at 不能早于业务日期")
        if self.gross_target is not None and not 0 <= self.gross_target <= 1:
            raise ValueError("gross_target 必须落在 [0, 1]")
        if not self.candidates or not self.signals:
            raise ValueError("组合流水线输入必须包含候选池和标准化信号")
        candidate_symbols = [item.symbol for item in self.candidates]
        if len(candidate_symbols) != len(set(candidate_symbols)):
            raise ValueError("组合流水线候选标的不允许重复")
        included_symbols = {
            item.symbol for item in self.candidates if item.included
        }
        signal_symbols = {item.symbol for item in self.signals}
        if not signal_symbols <= included_symbols:
            raise ValueError("标准化信号包含未通过候选池筛选的标的")
        if any(item.available_at > self.decision_at for item in self.features):
            raise ValueError("特征 available_at 不能晚于组合决策时间")
        if not self.input_artifact_ids:
            raise ValueError("组合流水线输入必须绑定冻结 artifact")
        if len(self.input_artifact_ids) != len(set(self.input_artifact_ids)):
            raise ValueError("input_artifact_ids 不允许重复")
        required_inputs = [("决策价格", self.prices.keys()), ("执行元数据", self.lot_info.keys())]
        if not self.allow_execution_bar_gap:
            required_inputs.insert(1, ("成交价格", self.execution_prices.keys()))
        for label, symbols in required_inputs:
            missing = sorted(signal_symbols.difference(symbols))
            if missing:
                raise ValueError(f"{label}缺少信号标的: {missing}")
        if any(value <= 0 or not math.isfinite(value) for value in self.prices.values()):
            raise ValueError("决策价格必须为正且有限")
        if any(
            value <= 0 or not math.isfinite(value)
            for value in self.execution_prices.values()
        ):
            raise ValueError("成交价格必须为正且有限")
        if any(
            not 0 <= value <= 1 or not math.isfinite(value)
            for value in self.fill_ratio_by_symbol.values()
        ):
            raise ValueError("fill ratio 必须落在 [0, 1]")

    @property
    def checksum_payload(self) -> dict[str, object]:
        """输入 checksum 载荷(键序无关;canonical 组装按 key 排序)。

        issue #472:与 ``checksum`` 拆开 —— ``_build_decision`` 需要在同一次
        编码里捕获截面 canonical 片段(capture)供 artifact 落库复用,
        不能只拿最终 hex。
        """

        return self._checksum_payload(self.covariance)

    def _checksum_payload(self, covariance: CovarianceEstimate | None) -> dict[str, object]:
        covariance_payload: object = None
        if covariance is not None:
            covariance_payload = {
                "tickers": covariance.tickers,
                "matrix": covariance.matrix.tolist(),
                "shrinkage": covariance.shrinkage,
                "n_observations": covariance.n_observations,
                "method": covariance.method,
            }
        checksum_payload: dict[str, object] = {
            "business_date": self.business_date,
            "decision_at": self.decision_at,
            "execution_at": self.execution_at,
            "candidates": self.candidates,
            "features": self.features,
            "signals": self.signals,
            "prices": self.prices,
            "execution_prices": self.execution_prices,
            "lot_info": self.lot_info,
            "input_artifact_ids": self.input_artifact_ids,
            "covariance": covariance_payload,
            "sleeve_map": self.sleeve_map,
            "disabled_symbols": sorted(self.disabled_symbols),
            "betas": self.betas,
            "realized_volatility": self.realized_volatility,
            "atr": self.atr,
            "fill_ratio_by_symbol": self.fill_ratio_by_symbol,
            "rejected_symbols": sorted(self.rejected_symbols),
        }
        # issue #396:空集省略键 —— 未消费停牌数据的 run 与旧版本逐字节一致
        # (replay_source_status / factor_series 条件键同先例)。
        if self.suspended_symbols:
            checksum_payload["suspended_symbols"] = sorted(self.suspended_symbols)
        if self.gross_target is not None:
            checksum_payload["gross_target"] = self.gross_target
        if self.position_scores:
            checksum_payload["position_scores"] = self.position_scores
        return checksum_payload

    @property
    def checksum(self) -> str:
        # issue #472:走流式 canonical 组装(截面分块编码,全文不常驻);
        # 输出与 ``stable_checksum(checksum_payload)`` 逐字节一致(回归测试钉死)。
        return canonical_json_digest(self.checksum_payload)


@dataclass(slots=True)
class _BookPosition:
    quantity: Decimal = Decimal()
    average_price: Decimal = Decimal()
    realized_pnl: Decimal = Decimal()
    opened_on: date | None = None
    high_water_price: Decimal = Decimal()


@dataclass(slots=True)
class _PipelineState:
    cash: Decimal
    positions: dict[str, _BookPosition] = field(default_factory=dict)
    fees_paid: Decimal = Decimal()
    tax_paid: Decimal = Decimal()
    slippage_paid: Decimal = Decimal()
    fill_shortfall: Decimal = Decimal()
    cooldown_until: dict[str, date] = field(default_factory=dict)
    equity_high_water: Decimal = Decimal()
    portfolio_paused: bool = False
    action_receivable: Decimal = Decimal()


class _RawTimeline:
    def __init__(self, market: VerifiedExecutionMarket) -> None:
        self.market = market
        self.account = ActionAccount()
        self.points: list[EquityPoint] = []
        self.share_credits: dict[str, Decimal] = {}
        self.cursor = 0

    def advance(self, state: _PipelineState, through: date) -> None:
        calendar = self.market.calendar
        while self.cursor < len(calendar) and calendar[self.cursor] <= through:
            day = calendar[self.cursor]
            self.close_day(state, day, self.open_day(state, day))

    def open_day(self, state: _PipelineState, day: date) -> list[str]:
        if self.cursor >= len(self.market.calendar) or self.market.calendar[self.cursor] != day:
            raise ValueError(f"raw_execution_session_outside_calendar: {day}")
        events: list[str] = []
        ex_symbols = {ent.symbol for ent in self.account.pending if ent.action.ex == day}
        for symbol, book in sorted(state.positions.items()):
            if book.quantity <= 0 or self.market.bar_price(symbol, day, "close") is None:
                continue
            factor = self.market.factor(symbol, day)
            previous = self.account.factors.get(symbol, factor)
            if not factor:
                raise ValueError(f"raw_execution_adjustment_factor_missing: {symbol} {day}")
            if abs(factor / previous - 1) > Decimal("0.0001") and symbol not in ex_symbols:
                raise ValueError(f"raw_execution_corporate_action_unverified: {symbol} {day}")
            self.account.factors[symbol] = factor
        for ent in self.account.pending:
            action = ent.action
            book = state.positions[ent.symbol]
            if not ent.ex_processed and action.ex is not None and action.ex <= day:
                ent.ex_processed = True
                before = book.quantity
                if before and ent.shares:
                    ent.basis = book.average_price * before * ent.shares / (before + ent.shares)
                    book.average_price -= ent.basis / before
                if before:
                    per_share_cash = action.cash if action.kind == "cash_or_stock_distribution" else Decimal()
                    book.high_water_price = max(
                        Decimal(),
                        (book.high_water_price - per_share_cash) * before / (before + ent.shares),
                    )
                events.append(f"{ent.symbol} {action.kind} ex={action.ex} cash={ent.cash} shares={ent.shares}")
            if ent.ex_processed and ent.shares and action.listing is not None and action.listing <= day:
                cost = book.average_price * book.quantity + ent.basis
                book.quantity += ent.shares
                self.share_credits[ent.symbol] = self.share_credits.get(ent.symbol, Decimal()) + ent.shares
                book.average_price = cost / book.quantity
                if book.opened_on is None:
                    book.opened_on = day
                events.append(f"{ent.symbol} shares_listed={ent.shares}")
                ent.shares = Decimal()
        return events

    def close_day(self, state: _PipelineState, day: date, events: list[str]) -> dict[str, float]:
        marks: dict[str, float] = {}
        market_value = Decimal()
        receivable = Decimal()
        for ent in self.account.pending:
            if not ent.ex_processed:
                continue
            if ent.cash and ent.action.pay is not None and ent.action.pay <= day:
                state.cash += ent.cash
                state.positions[ent.symbol].realized_pnl += ent.cash
                events.append(f"{ent.symbol} gross_cash_paid={ent.cash}")
                ent.cash = Decimal()
            receivable += ent.cash
            if ent.shares:
                receivable += ent.shares * self.market.mark(ent.symbol, day)
        self.account.pending = [
            ent for ent in self.account.pending if not ent.ex_processed or ent.cash or ent.shares
        ]
        for symbol, book in sorted(state.positions.items()):
            if book.quantity <= 0:
                self.account.factors.pop(symbol, None)
                continue
            mark = self.market.mark(symbol, day)
            marks[symbol] = float(mark)
            market_value += book.quantity * mark
            factor = self.market.factor(symbol, day)
            if factor:
                self.account.factors[symbol] = factor
            for action in self.market.actions(symbol).get(day, ()):
                if (action.announced is None or action.announced > day
                        or action.ex is None or action.ex <= day):
                    raise ValueError(f"raw_execution_action_dates_unverified: {symbol} {day}")
                if action.kind == "rights_offering":
                    self.account.pending.append(Entitlement(symbol, action, Decimal(), Decimal()))
                    events.append(f"{symbol} rights_subscription_declined")
                    continue
                if (action.kind != "cash_or_stock_distribution"
                        or (action.cash and (action.pay is None or action.pay < action.ex))
                        or (action.shares and (action.listing is None or action.listing < action.ex))):
                    raise ValueError(f"raw_execution_action_terms_unverified: {symbol} {day}")
                shares = Decimal(int(book.quantity * action.shares))
                self.account.pending.append(Entitlement(symbol, action, book.quantity * action.cash, shares))
                events.append(f"{symbol} record_qty={book.quantity} shares_due={shares}")
        state.action_receivable = receivable
        equity = state.cash + market_value + receivable
        state.equity_high_water = max(state.equity_high_water, equity)
        self.points.append(EquityPoint(day, equity, state.cash, receivable, tuple(events)))
        self.cursor += 1
        return marks


class PortfolioPipelineAdapter:
    """把原始研究信号强制编排为完整 ``DecisionBundle``。

    这是正式 ResearchRun 入口。目标、约束、退出、sizing、研究订单、成交、
    持仓和账本均在同一确定性适配器内生成,调用方不能预先提交这些结果。
    """

    def __init__(
        self,
        *,
        strategy_kind: str,
        decision_inputs: Iterable[PortfolioDecisionInput]
        | AsyncIterator[PortfolioDecisionInput],
        required_capabilities: Iterable[str] = (),
        resume_stub_inputs: AsyncIterator[_ResumeReplayStub] | None = None,
        resume_mark_from_decision: bool = False,
        verified_market: VerifiedExecutionMarket | None = None,
    ) -> None:
        if strategy_kind not in SUPPORTED_RESEARCH_STRATEGIES:
            raise UnsupportedResearchCapabilityError(
                f"未注册策略适配器: {strategy_kind}"
            )
        get_strategy_capability(strategy_kind)
        self.strategy_kind = strategy_kind
        # #470 后半场:resume 前缀的 stub-only 装载流(可选)。提供时
        # :meth:`aprefetch_inputs` 只从这里拉瘦记录,主线
        # ``decision_inputs`` 从第 ``len(种子)`` 期起产出(signal_engine
        # 侧 skip_prefix)—— 前缀期不再构建完整输入(协方差 / 特征 / 价格
        # 序列),续跑峰值与重放耗时回到「全新 run + 续算增量」。
        self._resume_stub_stream = resume_stub_inputs
        self._resume_mark_from_decision = resume_mark_from_decision
        # issue #463:decision_inputs 支持 Sequence(归一为 tuple,旧行为)或
        # AsyncIterator(流式逐期拉取,原样保存)。流式模式下 ``self._inputs``
        # 只作 resume 种子预取缓冲(:meth:`aprefetch_inputs` 填充,长度 =
        # 种子前缀),不再全量物化。
        if isinstance(decision_inputs, AsyncIterator):
            self._input_stream: AsyncIterator[PortfolioDecisionInput] | None = (
                decision_inputs
            )
            self._inputs: tuple[PortfolioDecisionInput, ...] = ()
            # #470 前半场:流式模式下 resume 校验缓冲只保留 5 个瘦字段
            # (business_date/decision_at/lot_info/prices/execution_prices),
            # 完整输入(features/candidates/signals/covariance,全市场期均
            # 数万 FeatureValue)在拉取期即时释放 —— 此前 273 期完整输入被
            # ``self._inputs`` 钉到 run 结束(实测 ≈5-9GB)。
            self._prefetch_stubs: list[_ResumeReplayStub] = []
        else:
            self._input_stream = None
            self._inputs = tuple(decision_inputs)
            self._prefetch_stubs = []
        self._required_capabilities = tuple(
            sorted(set(required_capabilities))
        )
        # issue #314:断点续算种子(resume_from 接受后非空)。decisions() 先
        # 原样产出前缀(零重算),再从其后继续组合构建,账本状态由种子接续。
        self._resume_bundles: tuple[DecisionBundle, ...] | ResumeCheckpointSpool | None = None
        self._defer_resume_features = False
        self._resume_state: _PipelineState | None = None
        self._raw = _RawTimeline(verified_market) if verified_market is not None else None

    @property
    def planned_decision_count(self) -> int | None:
        return len(self._inputs) if self._input_stream is None else None

    @property
    def verified_equity_curve(self) -> tuple[EquityPoint, ...]:
        return tuple(self._raw.points) if self._raw is not None else ()

    async def aprefetch_inputs(self, count: int) -> None:
        """从流式输入预取前 ``count`` 期到缓冲(resume 种子校验用,#463)。

        :meth:`resume_from` 是同步契约(validate-then-mutate),无法拉取异步
        迭代器;种子校验所需的逐期 ``business_date`` / ``decision_at`` /
        账本重放所需的 ``lot_info`` / 决策价 / 执行价由调用方(signal_engine
        决策循环)先经本方法从输入流预取。Sequence 输入为 no-op;流被提前
        耗尽时取到多少算多少(不足即由 ``resume_from`` 以数量不符拒绝,与旧
        「种子超过冻结输入数即拒绝」语义等值)。

        #470 前半场:缓冲只保留 :class:`_ResumeReplayStub` 瘦记录(~MB/期),
        完整输入在返回前释放 —— 校验与账本重放只消费这五个字段(消费面
        见 :func:`_pipeline_state_from_resume`),features/candidates 等重
        对象不再驻留。

        #470 后半场:``resume_stub_inputs`` 非空(前缀 stub-only 装载流)
        时改从该流拉取,连「先构建完整输入再瘦身」都不再发生 —— 五字段由
        close 矩阵 + 发布 instruments 元数据直接构造;主线输入流的
        ``skip_prefix`` 与之同源(同一次决策日推导),两流按序恰好拼出
        全期次序列(前缀期由 stub 流登记、续算期由主线登记)。
        """

        stream = self._resume_stub_stream or self._input_stream
        if stream is None or count <= 0:
            return
        pulled: list[_ResumeReplayStub] = list(self._prefetch_stubs)
        while len(pulled) < count:
            try:
                item = await stream.__anext__()
            except StopAsyncIteration:
                break
            pulled.append(_resume_stub_of(item))
        self._prefetch_stubs = pulled

    async def _close_input_stream(self) -> None:
        """关闭流式输入(级联收尾加载生成器与特征进程池,#463)。

        Sequence 输入无流可关;AsyncGenerator 之外的迭代器不可关闭,静默跳过
        (交给 GC)。对已耗尽 / 已关闭的生成器重复关闭是 no-op。

        #470 后半场:stub 前缀流一并关闭 —— 预取次数取满后它停在最后一次
        yield 上,不关会钉住 loader(含窄化 close 矩阵)直到 GC。
        """

        for stream in (self._input_stream, self._resume_stub_stream):
            if isinstance(stream, AsyncGenerator):
                await stream.aclose()

    async def _next_input(self, index: int) -> PortfolioDecisionInput | None:
        """第 ``index`` 期冻结输入;``None`` = 输入耗尽(#463)。

        Sequence 输入按索引读取(旧行为);流式输入直接从迭代器续拉
        (#470:预取期已瘦身为 stub 只服务 resume 校验,不再回放完整输入,
        种子被拒的全量重算由 signal_engine 重建全新输入流兜底)。
        """

        stream = self._input_stream
        if stream is None:
            if index >= len(self._inputs):
                return None
            return self._inputs[index]
        try:
            return await stream.__anext__()
        except StopAsyncIteration:
            return None

    def resume_from(
        self, completed: Sequence[DecisionBundle] | ResumeCheckpointSpool,
        *, defer_features: bool = False,
    ) -> bool:
        """断点续算种子(issue #314):接受已落库的决策前缀,跳过其重算。

        契约(validate-then-mutate):返回 False 或抛错时本适配器零突变,
        coordinator 回退全量重算路径(幂等去重保证正确性,只是不省计算)。
        接受后 :meth:`decisions` 先原样产出前缀,再从 ``len(前缀)`` 期继续
        构建 —— 全局 decision_index 连续(指令/订单/成交 ID 内嵌序号不漂移),
        内部账本状态由最后一个已完成决策精确重建。
        """

        if self._resume_bundles is not None or not completed:
            return False
        # #470 前半场:校验源 = 流式模式的瘦预取缓冲或 Sequence 模式的
        # 完整输入(两者都提供 resume 校验/账本重放所需的五个字段)。
        if self._input_stream is not None:
            validation_inputs: Sequence[Any] = self._prefetch_stubs
        else:
            validation_inputs = self._inputs
        if len(completed) > len(validation_inputs):
            return False
        decision_seeds: Sequence[DecisionBundle | ResumeLedgerSeed] = (
            completed.seeds if isinstance(completed, ResumeCheckpointSpool) else completed
        )
        previous_at: datetime | None = None
        for index, bundle in enumerate(decision_seeds):
            if previous_at is not None and bundle.decision_at <= previous_at:
                return False
            previous_at = bundle.decision_at
            # 种子重放的 lot_info / business_date 取自对应期冻结输入,
            # 输入-决策错位(理论上不可能,漂移防护)一律拒绝。
            item = validation_inputs[index]
            if (
                item.business_date != bundle.business_date
                or item.decision_at != bundle.decision_at
            ):
                return False
        try:
            seeded = _pipeline_state_from_resume(
                decision_seeds, validation_inputs,
                mark_from_decision=self._resume_mark_from_decision,
            )
        except Exception:
            logger.warning(
                "research_run.resume_seed_rejected",
                strategy_kind=self.strategy_kind,
                completed_decisions=len(completed),
                exc_info=True,
                message="断点续算状态种子构建/校验失败,回退全量重算",
            )
            return False
        self._resume_bundles = (
            completed if isinstance(completed, ResumeCheckpointSpool) else tuple(completed)
        )
        self._defer_resume_features = defer_features
        self._resume_state = seeded
        return True

    def validate_manifest(self, manifest: ResearchRunManifest) -> None:
        if manifest.strategy_kind != self.strategy_kind:
            raise UnsupportedResearchCapabilityError(
                f"manifest={manifest.strategy_kind} 与 adapter={self.strategy_kind} 不一致"
            )
        available = {
            capability
            for release in manifest.dataset_releases
            for capability in release.capabilities
        }
        missing = sorted(set(self._required_capabilities) - available)
        if missing:
            raise UnsupportedResearchCapabilityError(
                f"冻结数据缺少策略能力: {missing}"
            )
        validate_strategy_dataset_capabilities(self.strategy_kind, available)
        frozen_ids = {
            item.artifact_id
            for item in (
                *manifest.dataset_releases,
                *manifest.factor_snapshots,
                *manifest.factor_series,
            )
        }
        factor_snapshot_ids = {
            item.artifact_id for item in manifest.factor_snapshots
        }
        seen_dates: set[date] = set()
        previous_at: datetime | None = None
        for item in self._inputs:
            unknown = sorted(set(item.input_artifact_ids) - frozen_ids)
            if unknown:
                raise UnsupportedResearchCapabilityError(
                    f"组合输入引用未冻结 artifact: {unknown}"
                )
            feature_sources = {
                artifact_id
                for feature in item.features
                for artifact_id in feature.source_artifact_ids
            }
            unknown_sources = sorted(
                feature_sources - set(item.input_artifact_ids)
            )
            if unknown_sources:
                raise UnsupportedResearchCapabilityError(
                    f"特征引用未绑定本期冻结输入: {unknown_sources}"
                )
            unknown_snapshots = sorted(
                {
                    signal.factor_snapshot_id
                    for signal in item.signals
                    if signal.factor_snapshot_id is not None
                }
                - factor_snapshot_ids
            )
            if unknown_snapshots:
                raise UnsupportedResearchCapabilityError(
                    f"信号引用未冻结因子快照: {unknown_snapshots}"
                )
            if item.business_date in seen_dates:
                raise UnsupportedResearchCapabilityError(
                    f"同一业务日存在重复组合决策: {item.business_date}"
                )
            if previous_at is not None and item.decision_at <= previous_at:
                raise UnsupportedResearchCapabilityError(
                    "组合决策必须按时间严格递增"
                )
            seen_dates.add(item.business_date)
            previous_at = item.decision_at

    async def decisions(
        self,
        manifest: ResearchRunManifest,
    ) -> AsyncIterator[DecisionBundle]:
        if uses_verified_raw(manifest.parameters) != (self._raw is not None):
            raise UnsupportedResearchCapabilityError("unadjusted_execution_inputs_unavailable")
        if self._resume_state is not None:
            # issue #314:断点续算 —— 账本状态已由 resume_from 从最后一个
            # 已完成决策精确重建(现金/费用/持仓/风险状态与全新执行逐值一致)。
            state = self._resume_state
        else:
            state = _PipelineState(
                cash=manifest.initial_capital,
                equity_high_water=manifest.initial_capital,
            )
        constraints = _constraints_from_manifest(manifest)
        # issue #303:risk_config.overrides 在此解析为生效风险退出策略(此前该
        # manifest 分区无任何业务消费者)。非法覆盖 fail-closed 转换为
        # ResearchConstraintViolationError,与组合硬约束同走 REJECTED 语义。
        try:
            risk_exit_policy = _risk_exit_policy_from_manifest(manifest)
        except ValueError as exc:
            raise ResearchConstraintViolationError(str(exc)) from exc
        # issue #482:fee_config.overrides 在此解析为生效执行模型(此前该
        # manifest 分区无任何业务消费者)。非法覆盖 fail-closed 转换为
        # ResearchConstraintViolationError,与风险退出覆盖同走 REJECTED 语义。
        try:
            execution_model = _execution_model_from_manifest(manifest)
            open_policy = raw_open_policy(manifest.parameters)
            if open_policy is not None and execution_model.timing.value != "next_open":
                raise ValueError("raw_open_policy_requires_next_open")
            stamp_duty_schedule = verified_stamp_duty_schedule(
                manifest.fee_config, section_overrides(manifest.fee_config),
            )
            if stamp_duty_schedule is not None and manifest.parameters.get("fee_policy_version") != FEE_POLICY_VERSION:
                raise ValueError("stamp_duty_schedule_requires_explicit_fee_policy")
            rank_buffer = rank_buffer_from_overrides(
                section_overrides(manifest.portfolio_config), manifest.strategy_spec,
                verified_raw=self._raw is not None, max_positions=manifest.max_positions,
            )
        except ValueError as exc:
            raise ResearchConstraintViolationError(str(exc)) from exc
        allocation_method = _allocation_method(manifest)
        conflict_policy = (
            SignalConflictPolicy.NEUTRALIZE
            if manifest.strategy_spec.signal_rules.conflict_policy
            is SpecSignalConflictPolicy.NEUTRALIZE
            else SignalConflictPolicy.NET
        )
        target_gross = manifest.strategy_spec.portfolio_policy.target_gross_exposure

        try:
            # issue #314:已落库的决策前缀原样产出(零重算),其内容已由
            # coordinator 读回校验并将再次通过 _validate_decision + 幂等持久化。
            # #470 前半场:种子破坏性消费 —— 逐期 pop 产出,产出一期释放一
            # 期;种子(含全量 features,期均数万 FeatureValue)不再被
            # ``_resume_bundles`` 钉到 run 结束。
            start_index = 0
            seeds = self._resume_bundles
            if seeds is not None:
                self._resume_bundles = None
                pending = replay_resume_bundles(seeds, defer_features=self._defer_resume_features)
                del seeds
                for decision in pending:
                    yield decision
                    start_index += 1
                    del decision

            # issue #463:决策输入支持 Sequence(按索引读取,旧行为)或
            # AsyncIterator(逐期拉取,任一时刻常驻 O(1) 期次)。从
            # start_index 继续:Sequence 越界即结束;流式耗尽(StopAsyncIteration)
            # 即结束 —— 两种输入的产出序列逐字节一致。
            index = start_index
            while True:
                item = await self._next_input(index)
                if item is None:
                    break
                try:
                    # 逐决策 CPU 密集段(组合构建 / 约束 / 风险退出 / 资金
                    # 可行性 / sizing / 账本)是纯同步计算,经 asyncio.to_thread
                    # 卸载(issue #286):事件循环线程被解放,worker 心跳不被
                    # 饿死。无 session / 数据 IO 触碰;state 由本协程独占,
                    # 线程间无竞争。
                    yield await asyncio.to_thread(
                        self._build_decision,
                        manifest=manifest,
                        item=item,
                        index=index,
                        state=state,
                        constraints=constraints,
                        risk_exit_policy=risk_exit_policy,
                        execution_model=execution_model,
                        allocation_method=allocation_method,
                        conflict_policy=conflict_policy,
                        target_gross=target_gross,
                        rank_buffer=rank_buffer,
                        historical_stamp_duty=stamp_duty_schedule is not None,
                        open_policy=open_policy,
                    )
                except (AllocationError, SizingError, ValueError) as exc:
                    raise ResearchConstraintViolationError(str(exc)) from exc
                index += 1
            if self._raw is not None and self._raw.market.calendar:
                await asyncio.to_thread(self._raw.advance, state, self._raw.market.calendar[-1])
        finally:
            # issue #463:本生成器退出(耗尽 / 关闭 / 抛错)即关闭流式输入,
            # 级联收尾输入捕获包装 → 加载生成器 → 特征进程池(即时释放,
            # 不等 GC);对 Sequence 输入与已关闭流均为 no-op。
            await self._close_input_stream()

    def build_report(
        self,
        manifest: ResearchRunManifest,
        decisions: Sequence[DecisionLedgerView],
        *,
        equity_curve: tuple[EquityPoint, ...] = (),
        benchmark_curve: tuple[tuple[date, Decimal], ...] = (),
    ) -> ResearchRunReport:
        # issue #473:只消费账本视图字段(ledger/constraints/orders/fills 计数),
        # 完整 DecisionBundle 与落库后驻留的 DecisionLedgerRecord 皆可传入。
        execution_mode = execution_mode_for(manifest.parameters)
        if decisions:
            final = decisions[-1].ledger
        else:
            final = LedgerSnapshot(
                cash=manifest.initial_capital,
                market_value=Decimal(),
                margin_used=Decimal(),
                realized_pnl=Decimal(),
                unrealized_pnl=Decimal(),
                equity=manifest.initial_capital,
                fees_paid=Decimal(),
                tax_paid=Decimal(),
                slippage_paid=Decimal(),
            )
        benchmark_return = _benchmark_return(manifest, benchmark_curve)
        benchmark_symbol = _benchmark_symbol(manifest)
        impact: dict[str, float] = {}
        for decision in decisions:
            for outcome in decision.constraints:
                before = outcome.before_value or 0.0
                after = outcome.after_value or 0.0
                impact[outcome.constraint] = impact.get(
                    outcome.constraint, 0.0
                ) + abs(before - after)

        if equity_curve:
            strategy_return, annualized, sharpe, drawdown = _curve_metrics(
                equity_curve, manifest.initial_capital
            )
            final_equity = equity_curve[-1].equity
        else:
            strategy_return = float(final.equity / manifest.initial_capital - 1)
            equity_values = [float(manifest.initial_capital), *[
                float(item.ledger.equity) for item in decisions
            ]]
            period_returns = [
                equity_values[index] / equity_values[index - 1] - 1
                for index in range(1, len(equity_values))
                if equity_values[index - 1] > 0
            ]
            # 期收益率口径(决策间频率,非日频):rf=0、ddof=1,与主路径
            # 的 rf0/ddof=1 一致,但年化因子为名义 252(期频不精确日化)。
            sharpe = 0.0
            if len(period_returns) >= 2:
                volatility = float(np.std(period_returns, ddof=1))
                if volatility > 0:
                    sharpe = float(np.mean(period_returns) / volatility * np.sqrt(252))
            peak = equity_values[0]
            drawdown = 0.0
            for equity in equity_values:
                peak = max(peak, equity)
                if peak > 0:
                    drawdown = max(drawdown, (peak - equity) / peak)
            # 单快照路径保持既有语义:不产出年化(年化只对全区间多期回放有意义)。
            annualized = 0.0
            final_equity = final.equity

        return ResearchRunReport(
            strategy_kind=self.strategy_kind,
            strategy_return=strategy_return,
            benchmark_symbol=benchmark_symbol,
            benchmark_return=benchmark_return,
            excess_return=(
                strategy_return - benchmark_return
                if benchmark_return is not None
                else None
            ),
            sharpe_ratio=sharpe,
            max_drawdown=drawdown,
            final_equity=final_equity,
            final_cash=(equity_curve[-1].cash if equity_curve and equity_curve[-1].cash is not None
                        else final.cash),
            commission_paid=final.fees_paid,
            tax_paid=final.tax_paid,
            slippage_paid=final.slippage_paid,
            fill_shortfall=final.fill_shortfall,
            constraint_impact=dict(sorted(impact.items())),
            decision_count=len(decisions),
            order_count=sum(len(item.orders) for item in decisions),
            fill_count=sum(len(item.fills) for item in decisions),
            execution_mode=execution_mode,
            annualized_return=annualized,
            equity_curve=equity_curve,
            stamp_duty_schedule=verified_stamp_duty_schedule(
                manifest.fee_config, section_overrides(manifest.fee_config),
            ),
        )

    def _build_decision(
        self,
        *,
        manifest: ResearchRunManifest,
        item: PortfolioDecisionInput,
        index: int,
        state: _PipelineState,
        constraints: PortfolioConstraints,
        risk_exit_policy: RiskExitPolicy,
        execution_model: ExecutionModel,
        allocation_method: str,
        conflict_policy: SignalConflictPolicy,
        target_gross: float,
        rank_buffer: RankBuffer | None = None,
        historical_stamp_duty: bool = False,
        open_policy: RawOpenPolicy | None = None,
    ) -> DecisionBundle:
        if self._raw is not None:
            with measure_stage("decision_raw_advance"):
                self._raw.advance(state, item.business_date)
            raw_started, raw_cpu_started = perf_counter(), thread_time()
            if rank_buffer is not None:
                assert manifest.max_positions is not None
                item = replace(item, signals=_rank_buffer_signals(
                    item,
                    frozenset(symbol for symbol, book in state.positions.items() if book.quantity > 0),
                    rank_buffer,
                    manifest.max_positions,
                ))
            market = self._raw.market
            symbols = {signal.symbol for signal in item.signals}
            symbols.update(symbol for symbol, book in state.positions.items() if book.quantity > 0)
            if any(symbol not in item.lot_info or item.lot_info[symbol].multiplier != 1 for symbol in symbols):
                raise ValueError("raw_execution_stock_lot_metadata_required")
            price_field = "open" if execution_model.timing.value == "next_open" else "close"
            if open_policy is not None:
                session, _ = open_policy.sessions(market.calendar, item.business_date)
                item = replace(item, execution_at=datetime.combine(session, time(1, 30), UTC))
            execution_day = item.execution_at.date()
            prices: dict[str, float] = {}
            execution_prices: dict[str, float] = {}
            lot_info = dict(item.lot_info)
            # Reuse each symbol's verified bars for both dates and its volume estimate.
            with market.prefetch_bars(sorted(symbols)) as ordered_symbols:
                for symbol in ordered_symbols:
                    if (price := market.bar_price(symbol, execution_day, price_field)) is not None:
                        execution_prices[symbol] = float(price)
                    prices[symbol] = float(market.mark(symbol, item.business_date))
                    lot_info[symbol] = replace(
                        lot_info[symbol],
                        available_volume=market.prior_volume(
                            symbol, item.business_date + timedelta(days=1)
                            if open_policy is not None else execution_day,
                        ),
                        max_participation=execution_model.max_volume_participation,
                    )
            bound_ids = (ref[0] for ref in frozen_execution_refs(manifest.parameters).values())
            item = replace(
                item,
                prices=prices,
                execution_prices=execution_prices,
                input_artifact_ids=tuple(dict.fromkeys((*item.input_artifact_ids, *bound_ids))),
                suspended_symbols=frozenset(),
                allow_execution_bar_gap=True,
                # Sizing sees only completed volume through the decision session.
                lot_info=lot_info,
            )
            record_stage_timing("decision_raw_prepare", raw_started, cpu_started=raw_cpu_started)
        order_minimums = _research_order_minimums(manifest, item)
        if order_minimums:
            item = replace(item, lot_info={
                symbol: replace(info, lot_size=1) if symbol in order_minimums else info
                for symbol, info in item.lot_info.items()
            })
        fee_policy = manifest.parameters.get("fee_policy_version")
        if fee_policy == FEE_POLICY_VERSION:
            if historical_stamp_duty and (item.lot_info.keys() - item.fee_instruments.keys()):
                raise ValueError("stamp_duty_asset_metadata_missing")
            overrides = section_overrides(manifest.fee_config)
            multiplier = research_fee_multiplier(manifest.fee_config.get("cost_multiplier", 1))
            item = replace(item, lot_info={
                code: _effective_research_lot_fees(
                    info, execution_model, overrides, multiplier,
                    historical_tax=(
                        historical_stamp_duty_rate(item.execution_at.date(), *item.fee_instruments[code])
                        if historical_stamp_duty else None
                    ),
                )
                for code, info in item.lot_info.items()
            })
        elif fee_policy == "explicit_overrides_v1":
            overrides = section_overrides(manifest.fee_config)
            item = replace(item, lot_info={code: replace(info,
                commission_rate=execution_model.commission_rate if "commission_rate" in overrides else info.commission_rate,
                commission_min=execution_model.minimum_commission if "minimum_commission" in overrides else info.commission_min,
                stamp_tax_rate=execution_model.sell_tax_rate if "sell_tax_rate" in overrides and info.stamp_tax_rate != 0 else info.stamp_tax_rate,
                slippage_bps=execution_model.slippage_bps if "slippage_bps" in overrides else info.slippage_bps,
            ) for code, info in item.lot_info.items()})
        current_positions, current_weights, equity = _mark_current_book(
            state, item
        )
        state.equity_high_water = max(state.equity_high_water, equity)
        portfolio_drawdown = (
            float((state.equity_high_water - equity) / state.equity_high_water)
            if state.equity_high_water > 0
            else 0.0
        )
        signals = tuple(
            Signal(
                symbol=signal.symbol,
                score=signal.score,
                timestamp=item.business_date,
                strategy_id=manifest.strategy_spec.strategy_id,
                confidence=1.0,
                factor_snapshot_id=signal.factor_snapshot_id,
            )
            for signal in item.signals
        )
        # issue #266:风险因子中性化的暴露观测取自本期冻结特征 —— 按
        # 声明的因子名(feature_id)过滤;缺失的观测不由管线补造,
        # 交给 build_portfolio 的具名降级路径(factor_neutralization_inactive)。
        # _features_by_source 惰性导入:signal_engine 反向导入本模块,
        # 模块级互相导入会构成环。
        from finboard_backtest.research_run.signal_engine import _features_by_source

        if item.gross_target is not None:
            from finboard_backtest.research_run.industry_rotation import INDUSTRY_LIMIT

            target_gross = item.gross_target
            constraints = replace(
                constraints,
                max_weight_per_asset=min(constraints.max_weight_per_asset, 0.08),
                max_weight_per_sleeve=min(constraints.max_weight_per_sleeve, INDUSTRY_LIMIT),
            )
        declared_factors = {limit.factor for limit in constraints.risk_factor_limits}
        max_positions = manifest.max_positions
        observations = _features_by_source(item.features) if declared_factors else {}
        factor_exposures = {
            factor: values for factor, values in observations.items() if factor in declared_factors
        }
        covariance_policy = manifest.parameters.get("covariance_policy_version")
        covariance = _covariance_with_target_coverage(
            item, current_weights=current_weights,
            use_trace_error_bound=covariance_policy == MATRIX_DIGEST_COVARIANCE_POLICY_VERSION,
        )
        build_input = PortfolioBuildInput(
                signals=signals,
                method=allocation_method,
                constraints=constraints,
                covariance=covariance,
                sleeve_map=item.sleeve_map,
                disabled_symbols=item.disabled_symbols,
                current_weights=current_weights,
                target_gross_exposure=target_gross,
                betas=item.betas,
                max_drawdown=portfolio_drawdown,
                conflict_policy=conflict_policy,
                factor_exposures=factor_exposures,
                max_positions=max_positions,
                position_scores=item.position_scores,
        )
        build_started, build_cpu_started = perf_counter(), thread_time()
        built = build_portfolio(build_input)
        record_stage_timing("decision_portfolio_build", build_started, cpu_started=build_cpu_started)
        target_after_constraints = built.target_after_constraints
        turnover_limit = _turnover_limit(manifest)
        turnover_outcomes: tuple[ConstraintOutcome, ...] = ()
        retained_weights: dict[str, float] = {}
        if turnover_limit is not None:
            requested_turnover = _target_turnover(current_weights, target_after_constraints.weights)
            if index > 0 and requested_turnover > turnover_limit + MAX_WEIGHT_EPSILON:
                projection_version = manifest.parameters.get("turnover_projection_policy_version")
                records_retention = projection_version == (
                    TURNOVER_PROJECTION_POLICY_VERSION
                )
                signal_symbols = {signal.symbol for signal in signals}
                with measure_stage("decision_turnover_projection"):
                    built_with_turnover = _build_turnover_target(
                        build_input, target_after_constraints.weights, turnover_limit,
                        reserve_budget=projection_version is not None,
                        no_signal_weight_caps={
                            symbol: current_weights[symbol]
                            for symbol in current_weights.keys() - signal_symbols
                        } if records_retention else None,
                    )
                target_after_constraints = built_with_turnover.target_after_constraints
                built = replace(built, adjustments=built_with_turnover.adjustments)
                if records_retention:
                    retained_weights = {
                        symbol: weight for symbol, weight in target_after_constraints.weights.items()
                        if symbol not in signal_symbols
                    }
            turnover_outcomes = (ConstraintOutcome(
                constraint="turnover", passed=True, before_value=requested_turnover,
                after_value=_target_turnover(current_weights, target_after_constraints.weights),
                limit=turnover_limit, hard=index > 0,
                reason=("首期建仓豁免" if index == 0 else "按决策前权益计算半双边目标换手"),
            ),)
            turnover_outcomes += tuple(
                ConstraintOutcome(
                    constraint="turnover_retained_position", symbol=symbol,
                    before_value=current_weights[symbol], after_value=weight,
                    limit=current_weights[symbol], passed=True, hard=True,
                    reason="本期无信号的已有持仓受换手限制保留,仅可减仓",
                )
                for symbol, weight in sorted(retained_weights.items())
            )
        constraint_outcomes = to_research_constraint_outcomes(built)
        if item.gross_target is not None and any(
            code not in item.sleeve_map and weight > MAX_WEIGHT_EPSILON
            for code, weight in target_after_constraints.weights.items()
        ):
            raise ResearchConstraintViolationError("industry_rotation_retained_target_membership_unverified")
        failed_hard = [
            outcome.constraint
            for outcome in constraint_outcomes
            if outcome.hard and not outcome.passed
        ]
        if failed_hard:
            raise ResearchConstraintViolationError(
                f"组合硬约束执行后仍未通过: {failed_hard}"
            )

        exit_positions = tuple(
            ExitPositionSnapshot(
                symbol=symbol,
                filled_quantity=float(book.quantity),
                average_price=float(book.average_price),
                current_price=item.prices[symbol],
                opened_on=book.opened_on,
                high_water_price=float(book.high_water_price),
                realized_volatility=item.realized_volatility.get(symbol),
                atr=item.atr.get(symbol),
            )
            for symbol, book in sorted(state.positions.items())
            if book.quantity > 0 and book.opened_on is not None
        )
        # issue #303:生效风险退出策略在 decisions() 一次性解析
        # (risk_config.overrides 已按 rule_type 合并),传入而非逐决策重放。
        exit_result = execute_risk_exit_policy(
            policy=risk_exit_policy,
            target=target_after_constraints,
            positions=exit_positions,
            as_of=item.business_date,
            portfolio_drawdown=portfolio_drawdown,
            cooldown_until=state.cooldown_until,
        )
        state.cooldown_until = dict(exit_result.cooldown_until)
        state.portfolio_paused = exit_result.portfolio_paused
        target_after_risk = exit_result.target
        forced_sales = frozenset(
            outcome.symbol for outcome in exit_result.decisions
            if outcome.triggered and outcome.after_weight < outcome.before_weight
        )
        execution_turnover_cap = (
            Decimal(str(2 * turnover_limit)) * equity
            if turnover_limit is not None and index > 0 else None
        )

        feasibility_input: dict[str, object] = {
                "target": target_after_risk,
                "lot_info": item.lot_info,
                "prices": item.prices,
                "constraints": constraints,
                "input_artifact_ids": item.input_artifact_ids,
                "covariance_version": target_after_risk.covariance_version,
        }
        if order_minimums:
            feasibility_input["minimum_order_quantities"] = order_minimums
        feasibility_checksum = stable_checksum(feasibility_input)
        feasibility = evaluate_capital_tiers(
            CapitalFeasibilityInput(
                target=target_after_risk,
                lot_info=item.lot_info,
                prices=item.prices,
                constraints=constraints,
                minimum_order_quantities=order_minimums,
            )
        )
        tier_outcomes = tuple(
            CapitalTierOutcome(
                tier=result.tier,
                capital=Decimal(str(result.capital)),
                feasible=result.feasible,
                cash_utilization=result.cash_utilization,
                tracking_error=result.tracking_error,
                unfillable_symbols=result.unfillable_symbols,
                capacity_pressure=result.capacity_pressure,
                margin_required=Decimal(str(result.margin_required)),
                estimated_costs=Decimal(str(result.estimated_costs)),
                reasons=result.reasons,
                input_checksum=feasibility_checksum,
            )
            for result in feasibility
        )

        sizing_lots = item.lot_info
        if open_policy is not None:
            # Keep the target quantities in the plan so a capacity shortfall
            # can be retried. Feasibility above retains its prior-volume limit.
            sizing_lots = {code: replace(info, max_participation=None) for code, info in sizing_lots.items()}
        plan = solve_sizing(
            SizingInput(
                target=target_after_risk,
                capital=float(equity),
                lot_info=sizing_lots,
                prices=item.prices,
                current_positions=current_positions,
                # issue #482:费用参数读生效执行模型(fee_config.overrides
                # 已并入),不再直读规格原值。
                commission_rate=execution_model.commission_rate,
                commission_min=execution_model.minimum_commission,
                stamp_tax_rate=execution_model.sell_tax_rate,
                minimum_order_quantities=order_minimums,
            ),
            constraints=constraints,
        )
        instructions = to_research_rebalance_instructions(
            plan,
            run_id=_pipeline_namespace(manifest),
            decision_index=index,
            lot_sizes={
                symbol: info.lot_size for symbol, info in item.lot_info.items()
            },
        )
        if any(
            instruction.symbol in retained_weights
            and instruction.action is ResearchFillAction.OPEN_LONG for instruction in instructions
        ):
            raise ResearchConstraintViolationError("换手保留的无信号标的不能增持")
        marks: dict[str, float] | None
        if open_policy is not None:
            assert self._raw is not None
            with measure_stage("decision_raw_open_plan"):
                orders, fills, marks = _execute_raw_open_plan(
                    manifest, item, index, plan, instructions, state, execution_model,
                    timeline=self._raw, policy=open_policy, turnover_notional_cap=execution_turnover_cap,
                    forced_sales=forced_sales, historical_stamp_duty=historical_stamp_duty,
                )
        else:
            corporate_events = self._raw.open_day(state, item.execution_at.date()) if self._raw else []
            orders, fills = _execute_research_plan(
                manifest=manifest,
                item=item,
                index=index,
                plan=plan,
                instructions=instructions,
                state=state,
                execution_model=execution_model,
                turnover_notional_cap=execution_turnover_cap,
                forced_sales=forced_sales,
                verified_market=self._raw.market if self._raw is not None else None,
            )
            marks = self._raw.close_day(state, item.execution_at.date(), corporate_events) if self._raw else None
        if execution_turnover_cap is not None:
            traded = sum((_notional(fill.quantity, fill.price, item.lot_info[fill.symbol])
                          for fill in fills if not _forced_sale(fill.action, fill.symbol, forced_sales)),
                         Decimal())
            actual = float(traded / (2 * equity))
            turnover_outcomes += (ConstraintOutcome(
                constraint="turnover_execution", passed=traded <= execution_turnover_cap,
                before_value=None, after_value=actual, limit=turnover_limit, hard=True,
                reason="实际成交金额按决策前权益计算半双边换手,强制风控卖出单列豁免",
            ),)
        positions, ledger = _mark_after_execution(
            state, item, mark_from_decision=manifest.requires_execution_session_bar, marks=marks,
        )
        if self._raw is not None and self._raw.share_credits:
            ledger = replace(ledger, corporate_action_share_credits=self._raw.share_credits)
            self._raw.share_credits = {}
        risk_state = _risk_state(state, ledger)
        exit_outcomes = tuple(
            RiskExitOutcome(
                rule_type=decision.rule_type.value,
                symbol=decision.symbol,
                triggered=decision.triggered,
                metric=decision.metric,
                threshold=decision.threshold,
                before_weight=decision.before_weight,
                after_weight=decision.after_weight,
                reason=decision.reason,
            )
            for decision in exit_result.decisions
        )
        decision = DecisionBundle(
            business_date=item.business_date,
            decision_at=item.decision_at,
            candidates=item.candidates,
            features=item.features,
            signals=item.signals,
            targets_before_constraints=to_research_targets(
                built.target_before_constraints
            ),
            constraints=(*constraint_outcomes, *turnover_outcomes),
            targets_after_constraints=to_research_targets(
                target_after_constraints
            ),
            risk_exits=exit_outcomes,
            targets_after_risk=to_research_targets(target_after_risk),
            risk_state=risk_state,
            capital_feasibility=tier_outcomes,
            rebalance_plan=instructions,
            orders=orders,
            fills=fills,
            positions=positions,
            ledger=ledger,
        )
        # issue #472:输入 checksum 的 canonical 编码在此发生一次,顺带捕获
        # features/candidates 截面的 canonical 文本片段 —— 随 bundle 交给
        # persist 阶段直接拼接,artifact 落库不再对同一截面二次编码
        # (checksum 值不变:同一份文本的 sha256,回归测试逐字节钉死)。
        encode_started, encode_cpu_started = perf_counter(), thread_time()
        input_fragments: dict[str, str] = {}
        checksum_payload = item._checksum_payload(None)
        checksum_covariance = item.covariance
        if manifest.uses_lazy_effective_covariance:
            checksum_covariance = covariance
            checksum_payload["covariance_policy_version"] = covariance_policy
        covariance_fragments = None
        if checksum_covariance is not None:
            covariance_fragments = {"covariance": _covariance_json_parts(
                checksum_covariance,
                use_matrix_digest=covariance_policy == MATRIX_DIGEST_COVARIANCE_POLICY_VERSION,
            )}
        input_checksum = canonical_json_digest(
            checksum_payload, fragments=covariance_fragments, capture=input_fragments,
        )
        record_stage_timing("decision_input_checksum", encode_started, cpu_started=encode_cpu_started)
        evidence = ResearchPipelineEvidence(
            manifest_input_checksum=manifest.input_checksum,
            input_checksum=input_checksum,
            output_checksum=pipeline_output_checksum(decision),
            hard_constraints_passed=True,
        )
        return replace(
            decision,
            pipeline_evidence=evidence,
            canonical_fragments=input_fragments or None,
        )


def _covariance_json_parts(
    covariance: CovarianceEstimate, *, use_matrix_digest: bool = False,
) -> Iterator[str]:
    def matrix_rows() -> Iterator[str]:
        yield "["
        for index, row in enumerate(covariance.matrix):
            if index:
                yield ","
            yield canonical_json_normalized(row.tolist())
        yield "]"

    return iter_canonical_json_parts({
        "tickers": covariance.tickers,
        "matrix": _covariance_matrix_digest(covariance) if use_matrix_digest else None,
        "shrinkage": covariance.shrinkage,
        "n_observations": covariance.n_observations,
        "method": covariance.method,
    }, fragments=None if use_matrix_digest else {"matrix": matrix_rows()})


def _covariance_matrix_digest(covariance: CovarianceEstimate) -> dict[str, object]:
    matrix = covariance.matrix
    digest = sha256()
    for start in range(0, matrix.shape[0], 128):
        # Canonical v3 bytes use little-endian float64 in row order. Copy at
        # most one block for a strided matrix or on a big-endian host.
        rows = np.asarray(matrix[start : start + 128], dtype="<f8", order="C")
        if not np.isfinite(rows).all():
            raise ValueError("协方差矩阵必须由有限值组成")
        digest.update(memoryview(rows).cast("B"))
    return {
        "encoding": "float64_le_row_major",
        "shape": list(matrix.shape),
        "sha256": digest.hexdigest(),
    }


def _rank_buffer_signals(
    item: PortfolioDecisionInput,
    held: frozenset[str],
    buffer: RankBuffer,
    max_positions: int,
) -> tuple[NormalizedSignal, ...]:
    if item.rank_signal_resolver is None:
        raise ValueError("rank_buffer_signal_resolver_missing")
    rank = sorted(item.position_scores, key=lambda symbol: (-item.position_scores[symbol], symbol))
    eligible = {
        symbol: "排名缓冲-实际持仓保留"
        for symbol in rank[:buffer.exit_rank] if symbol in held and symbol not in item.disabled_symbols
    }
    eligible.update({
        symbol: "排名缓冲-新仓入选"
        for symbol in rank[:buffer.entry_rank] if symbol not in held and symbol not in item.disabled_symbols
    })
    resolved = item.rank_signal_resolver(eligible)
    sells = tuple(signal for signal in resolved if signal.action == "sell")
    buys_by_symbol = {signal.symbol: signal for signal in resolved if signal.action == "buy"}
    buys = tuple(buys_by_symbol[symbol] for symbol in eligible if symbol in buys_by_symbol)[:max_positions]
    if buys or sells:
        return (*buys, *sells)
    return (replace(item.signals[0], score=0.0, action="neutral", rationale="排名缓冲-本期空仓目标"),)


def _constraints_from_manifest(
    manifest: ResearchRunManifest,
) -> PortfolioConstraints:
    policy = manifest.strategy_spec.portfolio_policy
    overrides = _section_overrides(manifest.portfolio_config)
    failure_mode = CovarianceFailureMode(
        str(overrides.get("covariance_failure_mode", "fail_closed"))
    )
    target_volatility = _optional_float(overrides.get("target_volatility"))
    max_volatility = _optional_float(overrides.get("max_volatility"))
    return PortfolioConstraints(
        max_weight_per_asset=_required_float(
            overrides, "max_weight_per_asset", policy.max_target_weight
        ),
        max_weight_per_sleeve=_required_float(
            overrides, "max_weight_per_sleeve", 0.40
        ),
        min_cash_buffer=_required_float(
            overrides, "min_cash_buffer", policy.cash_buffer
        ),
        max_leverage=_required_float(
            overrides,
            "max_leverage",
            max(1.0, policy.target_gross_exposure),
        ),
        target_volatility=target_volatility,
        max_volatility=max_volatility,
        rebalance_threshold=_required_float(
            overrides, "rebalance_threshold", policy.rebalance_threshold
        ),
        min_weight_to_trade=_required_float(
            overrides, "min_weight_to_trade", policy.min_target_weight
        ),
        max_risk_contribution=effective_max_risk_contribution(overrides),
        long_only=bool(overrides.get("long_only", True)),
        covariance_failure_mode=failure_mode,
        risk_factor_limits=_risk_factor_limits(overrides),
    )


def _risk_exit_policy_from_manifest(
    manifest: ResearchRunManifest,
) -> RiskExitPolicy:
    """manifest → 生效风险退出策略(issue #303)。

    ``risk_config.overrides`` 按 ``rule_type`` 同名覆盖
    ``strategy_spec.risk_exit_policy``(stop-loss 等风险退出参数的 run 级
    覆盖从此真实生效);未声明 overrides 时原样返回规格策略,零行为变化。
    非法覆盖抛 ``ValueError``,由 ``decisions()`` 转换为
    ``ResearchConstraintViolationError`` 使 run REJECTED。
    """
    overrides = section_overrides(manifest.risk_config)
    if not overrides:
        return manifest.strategy_spec.risk_exit_policy
    return merge_risk_exit_policy(
        manifest.strategy_spec.risk_exit_policy,
        overrides,
    )


def _effective_research_lot_fees(
    info: AssetLotInfo,
    execution: ExecutionModel,
    overrides: Mapping[str, object],
    multiplier: float,
    *,
    historical_tax: float | None = None,
) -> AssetLotInfo:
    """给可行性、手数求解和成交统一提供逐标的费率。"""
    rate = (
        execution.commission_rate
        if "commission_rate" in overrides or info.commission_rate is None
        else info.commission_rate
    )
    minimum = (
        execution.minimum_commission
        if "minimum_commission" in overrides or info.commission_min is None
        else info.commission_min
    )
    tax = info.stamp_tax_rate
    if historical_tax is not None:
        tax = historical_tax
    elif tax is None or ("sell_tax_rate" in overrides and tax != 0):
        tax = execution.sell_tax_rate
    slippage = (
        execution.slippage_bps
        if "slippage_bps" in overrides or info.slippage_bps == 0
        else info.slippage_bps
    )
    return replace(
        info,
        commission_rate=rate * multiplier,
        commission_min=minimum * multiplier,
        stamp_tax_rate=tax * multiplier,
        slippage_bps=slippage,
    )


def _execution_model_from_manifest(
    manifest: ResearchRunManifest,
) -> ExecutionModel:
    """manifest → 生效执行模型,费用四键(issue #482)。

    ``fee_config.overrides`` 按键名覆盖 ``strategy_spec.execution_model``
    (佣金率 / 最低佣金 / 卖出印花税 / 滑点 bps 的 run 级覆盖从此真实生效;
    此前该 manifest 分区自 #127 起只存不用,覆盖被静默丢弃)。timing 等
    非费用字段不参与覆盖,仍读规格原值。未声明 overrides 时原样返回规格
    模型,零行为变化。非法覆盖抛 ``ValueError``,由 ``decisions()`` 转换为
    ``ResearchConstraintViolationError`` 使 run REJECTED。
    """
    return merge_fee_overrides(
        manifest.strategy_spec.execution_model,
        section_overrides(manifest.fee_config),
    )


def _allocation_method(manifest: ResearchRunManifest) -> str:
    overrides = _section_overrides(manifest.portfolio_config)
    configured = overrides.get("allocation_method")
    if configured is not None:
        value = str(configured)
        if value == "equal_risk_contribution":
            return "erc"
        if value == "signal_weight":
            return "equal_weight"
        if value == "volatility_scaled":
            return "inverse_volatility"
        return value
    method = manifest.strategy_spec.portfolio_policy.allocation_method
    mapping = {
        AllocationMethod.EQUAL_WEIGHT: "equal_weight",
        AllocationMethod.SIGNAL_WEIGHT: "equal_weight",
        AllocationMethod.INVERSE_VOLATILITY: "inverse_volatility",
        AllocationMethod.EQUAL_RISK_CONTRIBUTION: "erc",
        AllocationMethod.VOLATILITY_SCALED: "inverse_volatility",
        AllocationMethod.MAX_IR: "max_ir",
    }
    return mapping[method]


def _risk_factor_limits(overrides: Mapping[str, object]) -> tuple[RiskFactorLimit, ...]:
    """解析 ``portfolio_config.overrides.risk_factor_limits``(issue #266)。

    期望形态:``[{"factor": "market_beta", "max_active_exposure": 0.05}]``;
    因子名与冻结特征 ``feature_id`` 同名(行业 one-hot 展开为逐行业列名)。
    声明了上限但决策日特征缺失不是入队错误 —— 执行期按具名 warning 降级
    (``factor_neutralization_inactive:<factor>``),可见但不静默失效。
    """
    raw = overrides.get("risk_factor_limits")
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise ValueError(
            "portfolio_config.overrides.risk_factor_limits 必须是 "
            "[{factor, max_active_exposure}] 列表"
        )
    limits: list[RiskFactorLimit] = []
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise ValueError(
                f"risk_factor_limits[{index}] 必须是含 factor/max_active_exposure 的对象"
            )
        factor = item.get("factor")
        exposure = item.get("max_active_exposure")
        if not isinstance(factor, str) or not factor.strip():
            raise ValueError(f"risk_factor_limits[{index}].factor 必须是非空字符串")
        if isinstance(exposure, bool) or not isinstance(exposure, (int, float)):
            raise ValueError(
                f"risk_factor_limits[{index}].max_active_exposure 必须为正数"
            )
        try:
            limits.append(
                RiskFactorLimit(
                    factor=factor.strip(),
                    max_active_exposure=float(exposure),
                )
            )
        except ValueError as exc:
            raise ValueError(f"risk_factor_limits[{index}]: {exc}") from exc
    return tuple(limits)


def _section_overrides(section: Mapping[str, object]) -> dict[str, object]:
    """配置分区 → overrides 子 dict(共享实现见 ``config_overrides``)。"""
    return section_overrides(section)


def _optional_float(value: object) -> float | None:
    return None if value is None else float(cast(float | int | str, value))


def _required_float(
    overrides: Mapping[str, object],
    key: str,
    default: float,
) -> float:
    return float(cast(float | int | str, overrides.get(key, default)))


def _benchmark_symbol(manifest: ResearchRunManifest) -> str:
    """报告展示用的基准标的:优先 manifest.benchmark_config.symbol,
    兼容旧 manifest 回退到验证计划字段。"""
    configured = manifest.benchmark_config.get("symbol")
    if isinstance(configured, str) and configured:
        return configured
    return manifest.strategy_spec.validation_plan.benchmark_symbol


def _benchmark_return(
    manifest: ResearchRunManifest,
    benchmark_curve: tuple[tuple[date, Decimal], ...],
) -> float | None:
    """按 benchmark_config.symbol 取冻结行情计算基准收益(issue #184)。

    优先级:冻结基准曲线点对点收益(真实计算)> 显式 ``overrides.return``
    (发布无该标的行情时的手动兜底);两者都缺失时返回 ``None`` 并由调用方
    记录具名 warning —— 禁止静默 0.0。
    """
    if len(benchmark_curve) >= 2:
        return total_return(benchmark_curve)
    overrides = _section_overrides(manifest.benchmark_config)
    manual = overrides.get("return")
    if manual is not None:
        return float(cast(float | int | str, manual))
    logger.warning(
        "research_run.benchmark_missing",
        symbol=_benchmark_symbol(manifest),
        reason="no_bars_or_manual_override",
    )
    return None


def _curve_metrics(
    equity_curve: tuple[EquityPoint, ...],
    initial_capital: Decimal,
) -> tuple[float, float, float, float]:
    """按每日权益曲线计算 总收益 / 年化 / 夏普 / 最大回撤。

    年化用交易日历 252 折算(与夏普同尺度);单点曲线不产出正收益区间,
    指标按 0 兜底(不抛错,曲线长度由合约保证 >= 2)。

    Sharpe 口径(issue #262):rf=0、样本标准差(ddof=1)、√252 年化 ——
    委托 ``metrics.sharpe_from_equity_values`` 统一实现,与引擎报告的
    ``sharpe_rf0``、mean_reversion 分析同口径;该口径以
    ``ResearchRunReport.risk_free_annual=0.0`` 随报告序列化。
    """
    values = [float(item.equity) for item in equity_curve]
    initial = float(initial_capital)
    strategy_return = values[-1] / initial - 1
    period_returns = [
        values[index] / values[index - 1] - 1
        for index in range(1, len(values))
        if values[index - 1] > 0
    ]
    annualized = (
        (1.0 + strategy_return) ** (252.0 / len(period_returns)) - 1.0
        if period_returns
        else 0.0
    )
    sharpe = sharpe_from_equity_values(values)
    peak = values[0]
    drawdown = 0.0
    for equity in values:
        peak = max(peak, equity)
        if peak > 0:
            drawdown = max(drawdown, (peak - equity) / peak)
    return strategy_return, annualized, sharpe, drawdown


def _covariance_with_target_coverage(
    item: PortfolioDecisionInput,
    *,
    current_weights: Mapping[str, float],
    use_trace_error_bound: bool = False,
) -> CovarianceEstimate | None:
    """按「信号标的与当前持仓」补齐协方差覆盖(2026-09-13 事故修复)。

    ``item.covariance`` 由加载期在**选股池**(universe 过滤后 included 标的)
    上估计,而组合阶段的目标集合是它的超集:再平衡带保留的持仓可能已掉出当期
    选股池(市值排名 / 选股上限轮换)、执行日停牌或历史不足。builder 的两处
    覆盖校验(``_covariance_problem`` 对信号标的、``enforce_risk_contribution_cap``
    对目标标的)对缺覆盖一律 fail-closed —— 全历史 run 在 2015-02-27
    (RR-bff0 决策 3)因一只掉出选股池的持仓报「协方差缺少目标标的」被拒整条
    run;同族的窗口塌缩(RR-0c2aa 决策 6)让池内估计为 None 同样拒绝。

    回退策略:仅当覆盖不全(或池内估计为 None)且 ``close_series_provider``
    能提供**全部**目标标的的决策日序列时,用同一估计器
    (:func:`_estimate_covariance`,Ledoit-Wolf + PD 修复)在目标集合上重建,
    并具名 warning;任一标的序列不可得则保持原样(矩阵缺失照旧由 builder
    fail_closed 拒绝,语义零变化)。重建只替换本期组合阶段的协方差输入
    (artifact 审计如实记录替换后的矩阵);触发场景此前必然拒绝整条 run,
    故不触发场景的行为逐位不变。
    """
    deferred = item.deferred_covariance
    covariance = item.covariance
    covered = deferred.tickers if deferred is not None else (
        frozenset(covariance.tickers) if covariance is not None else frozenset()
    )
    needed = {signal.symbol for signal in item.signals} | set(current_weights)
    missing = needed - covered
    provider = item.close_series_provider
    if not missing or provider is None:
        return deferred.evaluate() if deferred is not None else covariance
    # signal_engine 反向导入本模块:模块级互相导入会构成环,惰性导入
    # (与 _features_by_source 同处理)。
    from finboard_backtest.research_run.signal_engine import _timed_covariance

    series = provider(sorted(needed))
    if set(series) != needed:
        logger.warning(
            "research_run.covariance_coverage_unavailable",
            missing=sorted(missing)[:10],
            missing_count=len(missing),
            resolved=len(series),
        )
        return deferred.evaluate() if deferred is not None else covariance
    rebuilt = _timed_covariance(
        series, "target_covariance_rebuild", use_trace_error_bound=use_trace_error_bound,
    )
    if rebuilt is None:
        logger.warning(
            "research_run.covariance_coverage_rebuild_failed",
            needed=len(needed),
        )
        return deferred.evaluate() if deferred is not None else covariance
    if deferred is not None and deferred.validate_skipped_input is not None:
        deferred.validate_skipped_input()
    logger.warning(
        "research_run.covariance_coverage_rebuilt",
        missing=sorted(missing)[:10],
        missing_count=len(missing),
        target_symbols=len(needed),
        n_observations=rebuilt.n_observations,
        shrinkage=round(rebuilt.shrinkage, 6),
    )
    return rebuilt


def _mark_current_book(
    state: _PipelineState,
    item: PortfolioDecisionInput,
) -> tuple[dict[str, PositionSnapshot], dict[str, float], Decimal]:
    current: dict[str, PositionSnapshot] = {}
    market_value = Decimal()
    per_symbol_value: dict[str, Decimal] = {}
    for symbol, book in state.positions.items():
        if book.quantity <= 0:
            continue
        if symbol not in item.prices or symbol not in item.lot_info:
            raise ResearchConstraintViolationError(
                f"当前持仓 {symbol} 缺少决策价格或执行元数据"
            )
        multiplier = Decimal(str(item.lot_info[symbol].multiplier))
        value = book.quantity * Decimal(str(item.prices[symbol])) * multiplier
        per_symbol_value[symbol] = value
        market_value += value
        current[symbol] = PositionSnapshot(
            code=symbol,
            shares=int(book.quantity),
            market_value=float(value),
        )
        book.high_water_price = max(
            book.high_water_price,
            Decimal(str(item.prices[symbol])),
        )
    equity = state.cash + market_value + state.action_receivable
    if equity <= 0:
        raise ResearchConstraintViolationError(
            f"研究账户权益非正,禁止继续组合决策: {equity}"
        )
    weights = {
        symbol: float(value / equity)
        for symbol, value in per_symbol_value.items()
    }
    return current, weights, equity


def _current_weights_view(
    state: _PipelineState,
    *,
    prices: Mapping[str, float],
    lot_info: Mapping[str, AssetLotInfo],
) -> dict[str, float]:
    """只读当前权重视图(issue #218 user_code 权重回显)。

    与 :func:`_mark_current_book` 同一数学(持仓市值 / 权益),但不更新
    ``high_water_price``、不构造快照、权益非正时返回空(正式决策路径随后
    由 ``_mark_current_book`` 以 fail-closed 拒绝)。回显发生在沙箱 decide
    之前 —— decide 看到的是上一决策成交后的真实账本状态。
    """
    per_symbol_value: dict[str, Decimal] = {}
    market_value = Decimal()
    for symbol, book in state.positions.items():
        if book.quantity <= 0:
            continue
        if symbol not in prices or symbol not in lot_info:
            continue
        multiplier = Decimal(str(lot_info[symbol].multiplier))
        value = book.quantity * Decimal(str(prices[symbol])) * multiplier
        per_symbol_value[symbol] = value
        market_value += value
    equity = state.cash + market_value
    if equity <= 0:
        return {}
    return {
        symbol: float(value / equity)
        for symbol, value in per_symbol_value.items()
    }


def _research_order_minimums(
    manifest: ResearchRunManifest, item: PortfolioDecisionInput,
) -> dict[str, int]:
    if not manifest.uses_market_session_policy or item.execution_at.date() < date(2019, 7, 22):
        return {}
    return {symbol: 200 for symbol in item.lot_info
            if len(symbol) == 9 and symbol.endswith(".SH") and symbol.startswith(("688", "689"))}


def _turnover_limit(manifest: ResearchRunManifest) -> float | None:
    if not manifest.uses_market_session_policy:
        return None
    return next((ref.limit for ref in manifest.strategy_spec.portfolio_policy.constraint_refs
                 if ref.name is ConstraintName.TURNOVER), None)


def _target_turnover(current: Mapping[str, float], target: Mapping[str, float]) -> float:
    return 0.5 * math.fsum(abs(current.get(code, 0.0) - target.get(code, 0.0))
                           for code in current.keys() | target.keys())


def _build_turnover_target(
    build_input: PortfolioBuildInput,
    proposed: dict[str, float],
    limit: float,
    *,
    reserve_budget: bool,
    no_signal_weight_caps: Mapping[str, float] | None = None,
) -> PortfolioBuildResult:
    # 约束投影可能额外产生卖出。逐步给投影预留预算并验证最终权重。
    # 持仓数量和风险贡献约束使投影后的换手不一定单调。
    budgets = (limit, limit * 0.875, limit * 0.75, limit * 0.5, limit * 0.25, 0.0)
    original_error: AllocationError | None = None
    for budget in dict.fromkeys(budgets if reserve_budget else (limit,)):
        bounded = _turnover_bounded_weights(
            build_input.current_weights, proposed, budget, build_input.max_positions,
        )
        template = build_input.signals[0]
        signals = tuple(replace(template, symbol=symbol, score=weight)
                        for symbol, weight in bounded.items()) or (replace(template, score=0.0),)
        try:
            candidate = build_portfolio(replace(
                build_input, method="direct_weights", signals=signals, current_weights={},
            ))
        except AllocationError as exc:
            if not reserve_budget:
                raise
            if original_error is None:
                original_error = exc
            continue
        actual = _target_turnover(build_input.current_weights, candidate.target_after_constraints.weights)
        if actual > limit + MAX_WEIGHT_EPSILON:
            continue
        if no_signal_weight_caps and any(
            candidate.target_after_constraints.weights.get(symbol, 0.0) > weight + MAX_WEIGHT_EPSILON
            for symbol, weight in no_signal_weight_caps.items()
        ):
            continue
        if reserve_budget and any(
            outcome.hard and not outcome.passed for outcome in to_research_constraint_outcomes(candidate)
        ):
            continue
        return candidate

    detail = "换手上限与组合硬约束冲突(turnover_hard_constraints_conflict)"
    if reserve_budget:
        detail += "。预留约束调整预算后仍未找到满足两者的目标"
    if original_error is not None:
        detail += f"。首个约束投影错误: {original_error}"
    raise ResearchConstraintViolationError(detail)


def _turnover_bounded_weights(
    current: dict[str, float], proposed: dict[str, float], limit: float, max_positions: int | None,
) -> dict[str, float]:
    remaining = 2 * limit
    weights = dict(current)
    purchases = {code: target - current.get(code, 0.0) for code, target in proposed.items()
                 if target > current.get(code, 0.0)}
    sale_budget = min(remaining, max(limit, remaining - sum(purchases.values())))
    for code in sorted(current, key=lambda code: (proposed.get(code, 0.0) > 0, current[code], code)):
        wanted = max(0.0, current[code] - proposed.get(code, 0.0))
        sold = min(sale_budget, wanted)
        weights[code] -= sold
        if weights[code] <= MAX_WEIGHT_EPSILON:
            weights.pop(code)
        sale_budget -= sold
        remaining -= sold
    for code in sorted(purchases, key=lambda code: (-proposed[code], code)):
        if code not in weights and max_positions is not None and len(weights) >= max_positions:
            continue
        added = min(remaining, purchases[code])
        if added > MAX_WEIGHT_EPSILON:
            weights[code] = weights.get(code, 0.0) + added
            remaining -= added
    return weights


def _forced_sale(action: ResearchFillAction, symbol: str, forced_sales: frozenset[str | None]) -> bool:
    return action is ResearchFillAction.CLOSE_LONG and (None in forced_sales or symbol in forced_sales)


def _execute_raw_open_plan(
    manifest: ResearchRunManifest,
    item: PortfolioDecisionInput,
    index: int,
    plan: RebalancePlan,
    instructions: tuple[RebalanceInstruction, ...],
    state: _PipelineState,
    execution_model: ExecutionModel,
    *,
    timeline: _RawTimeline,
    policy: RawOpenPolicy,
    turnover_notional_cap: Decimal | None,
    forced_sales: frozenset[str | None],
    historical_stamp_duty: bool,
) -> tuple[tuple[ResearchOrder, ...], tuple[ResearchFill, ...], dict[str, float]]:
    first, retry = policy.sessions(timeline.market.calendar, item.business_date)
    timeline.advance(state, first - timedelta(days=1))
    opening_shortfall = state.fill_shortfall
    order_minimums = _research_order_minimums(manifest, item)
    ordered = sorted(instructions, key=lambda instruction: (
        instruction.action is not ResearchFillAction.CLOSE_LONG,
        -item.position_scores.get(instruction.symbol, 0.0), instruction.symbol,
    ))
    events = timeline.open_day(state, first)
    orders, fills = _execute_raw_open_attempt(
        manifest, item, index, plan, ordered, state, execution_model,
        market=timeline.market, turnover_cap=turnover_notional_cap, forced_sales=forced_sales,
    )
    marks = timeline.close_day(state, first, events)
    filled_by_order = {fill.research_order_id: fill.quantity for fill in fills}
    first_orders = {order.instruction_id: order for order in orders}
    retries: list[RebalanceInstruction] = []
    expired: dict[str, Decimal] = {}
    for instruction in ordered:
        primary = first_orders[instruction.instruction_id]
        remaining = abs(instruction.delta_quantity) - filled_by_order.get(primary.research_order_id, Decimal())
        if not remaining:
            continue
        symbol = instruction.symbol
        held = state.positions[symbol].quantity if symbol in state.positions else Decimal()
        minimum = order_minimums.get(symbol, item.lot_info[symbol].lot_size)
        buy = instruction.action is ResearchFillAction.OPEN_LONG
        full_exit = not buy and instruction.target_quantity == 0 and remaining == held
        if symbol in item.rejected_symbols or (remaining < minimum and not full_exit):
            expired[primary.research_order_id] = remaining
            continue
        retries.append(replace(
            instruction, current_quantity=held, delta_quantity=remaining if buy else -remaining,
        ))
    if retries:
        if turnover_notional_cap is not None:
            turnover_notional_cap -= sum((
                _notional(fill.quantity, fill.price, item.lot_info[fill.symbol])
                for fill in fills if not _forced_sale(fill.action, fill.symbol, forced_sales)
            ), Decimal())
        retry_lot_info = item.lot_info
        if historical_stamp_duty:
            multiplier = research_fee_multiplier(manifest.fee_config.get("cost_multiplier", 1))
            retry_lot_info = {
                code: replace(info, stamp_tax_rate=multiplier * tax)
                if (tax := historical_stamp_duty_rate(retry, *item.fee_instruments[code])) is not None
                else info
                for code, info in item.lot_info.items()
            }
        retry_item = replace(
            item, execution_at=datetime.combine(retry, time(1, 30), UTC),
            execution_prices={
                code: float(price) for code in {instruction.symbol for instruction in retries}
                if (price := timeline.market.bar_price(code, retry, "open")) is not None
            },
            lot_info=retry_lot_info,
        )
        events = timeline.open_day(state, retry)
        retry_orders, retry_fills = _execute_raw_open_attempt(
            manifest, retry_item, index, plan, retries, state, execution_model,
            market=timeline.market, turnover_cap=turnover_notional_cap, forced_sales=forced_sales,
            first_orders=first_orders,
        )
        marks = timeline.close_day(state, retry, events)
        orders += retry_orders
        fills += retry_fills
        retry_quantities = {fill.research_order_id: fill.quantity for fill in retry_fills}
        for order in retry_orders:
            assert order.raw_open is not None
            expired[order.research_order_id] = (
                order.raw_open.requested_quantity - retry_quantities.get(order.research_order_id, Decimal())
            )

    final_orders = []
    state.fill_shortfall = opening_shortfall + sum((
        _notional(Decimal(str(trade.unfilled_shares)), item.prices[trade.symbol], item.lot_info[trade.symbol])
        for trade in plan.trades if trade.unfilled_shares > 0
    ), Decimal())
    for order in orders:
        if quantity := expired.get(order.research_order_id, Decimal()):
            assert order.raw_open is not None
            state.fill_shortfall += _notional(quantity, item.prices[order.symbol], item.lot_info[order.symbol])
            order = replace(order, raw_open=replace(order.raw_open, expired_quantity=quantity))
        final_orders.append(order)
    return tuple(final_orders), fills, marks


def _execute_raw_open_attempt(
    manifest: ResearchRunManifest,
    item: PortfolioDecisionInput,
    index: int,
    plan: RebalancePlan,
    instructions: Sequence[RebalanceInstruction],
    state: _PipelineState,
    execution_model: ExecutionModel,
    *,
    market: VerifiedExecutionMarket,
    turnover_cap: Decimal | None,
    forced_sales: frozenset[str | None],
    first_orders: Mapping[str, ResearchOrder] | None = None,
) -> tuple[tuple[ResearchOrder, ...], tuple[ResearchFill, ...]]:
    day = item.execution_at.date()
    namespace = _pipeline_namespace(manifest)
    minimums = _research_order_minimums(manifest, item)
    suffix = ":R" if first_orders is not None else ""
    submitted_at = datetime.combine(day, time(1, 15), UTC)
    available = state.cash
    submitted = []
    declined = []
    by_instruction = {}
    for offset, instruction in enumerate(instructions):
        symbol = instruction.symbol
        requested = abs(instruction.delta_quantity)
        reference = market.prior_close(symbol, day)
        buy = instruction.action is ResearchFillAction.OPEN_LONG
        evidence = RawOrderEvidence(
            attempted_at=item.execution_at, requested_quantity=requested,
            cash_at_submission=available, reference_price=reference,
            parent_order_id=first_orders[instruction.instruction_id].research_order_id
            if first_orders is not None else None,
        )
        quantity = requested
        reject_reason = None
        if reference is None:
            reject_reason = "raw_open_reference_unavailable"
        elif buy:
            info = item.lot_info[symbol]
            rate, minimum, slippage = _order_fee_terms(info, execution_model)
            quantity -= Decimal(_clip_buy_quantity_to_cash(
                fill_quantity=int(requested), price=reference, info=info, available_cash=available,
                commission_rate=rate, commission_min=minimum, slippage_bps=slippage,
            ))
            if quantity < minimums.get(symbol, info.lot_size):
                reject_reason = "raw_open_cash_below_minimum"
            else:
                notional = _notional(quantity, reference, info)
                available -= (
                    notional + max(notional * Decimal(str(rate)), Decimal(str(minimum)))
                    + notional * Decimal(str(slippage)) / Decimal("10000")
                )
        elif requested < minimums.get(symbol, 0):
            book = state.positions.get(symbol)
            if book is None or instruction.target_quantity or requested != book.quantity:
                reject_reason = "申报数量低于板块最低限制(minimum_order_quantity)"
            else:
                instruction = replace(instruction, current_quantity=book.quantity)
        if reject_reason is not None:
            declined.append(ResearchOrder(
                research_order_id=f"{namespace}:O:{index:08d}:D{offset:04d}{suffix}",
                instruction_id=instruction.instruction_id, symbol=symbol, action=instruction.action,
                quantity=requested,
                status=ResearchOrderStatus.EXPIRED if first_orders is not None else ResearchOrderStatus.REJECTED,
                reject_reason=reject_reason,
                raw_open=evidence,
            ))
            continue
        submitted.append(replace(instruction, delta_quantity=quantity if buy else -quantity))
        by_instruction[instruction.instruction_id] = replace(evidence, submitted_at=submitted_at)
    orders, fills = _execute_research_plan(
        manifest=manifest, item=item, index=index, plan=plan, instructions=tuple(submitted),
        state=state, execution_model=execution_model, turnover_notional_cap=turnover_cap,
        forced_sales=forced_sales, verified_market=market, opening_cash=state.cash,
        order_suffix=suffix,
    )
    sales = {fill.research_order_id for fill in fills if fill.action is ResearchFillAction.CLOSE_LONG}
    recorded = []
    for order in orders:
        evidence = by_instruction[order.instruction_id]
        if order.research_order_id in sales:
            evidence = replace(evidence, proceeds_available_at=datetime.combine(day, time(7), UTC))
        status = order.status
        if first_orders is not None and status is ResearchOrderStatus.REJECTED:
            status = ResearchOrderStatus.EXPIRED
        recorded.append(replace(order, status=status, raw_open=evidence))
    return (*recorded, *declined), fills


def _order_fee_terms(info: AssetLotInfo, execution_model: ExecutionModel) -> tuple[float, float, float]:
    return (
        info.commission_rate if info.commission_rate is not None else execution_model.commission_rate,
        info.commission_min if info.commission_min is not None else execution_model.minimum_commission,
        float(info.slippage_bps if info.slippage_bps > 0 else execution_model.slippage_bps),
    )


def _execute_research_plan(
    *,
    manifest: ResearchRunManifest,
    item: PortfolioDecisionInput,
    index: int,
    plan: object,
    instructions: tuple[object, ...],
    state: _PipelineState,
    execution_model: ExecutionModel,
    turnover_notional_cap: Decimal | None = None,
    forced_sales: frozenset[str | None] = frozenset(),
    verified_market: VerifiedExecutionMarket | None = None,
    opening_cash: Decimal | None = None,
    order_suffix: str = "",
) -> tuple[tuple[ResearchOrder, ...], tuple[ResearchFill, ...]]:
    assert isinstance(plan, RebalancePlan)
    typed_instructions = cast(tuple[RebalanceInstruction, ...], instructions)
    namespace = _pipeline_namespace(manifest)
    orders: list[ResearchOrder] = []
    fills: list[ResearchFill] = []
    order_minimums = _research_order_minimums(manifest, item)
    for trade in plan.trades:
        if trade.unfilled_shares > 0:
            price = item.execution_prices.get(
                trade.symbol, item.prices[trade.symbol]
            )
            multiplier = item.lot_info[trade.symbol].multiplier
            state.fill_shortfall += Decimal(
                str(trade.unfilled_shares * price * multiplier)
            )

    max_positions = manifest.max_positions
    held = {symbol for symbol, book in state.positions.items() if book.quantity > 0}
    if max_positions is not None or verified_market is not None:
        typed_instructions = tuple(sorted(
            typed_instructions, key=lambda instruction: instruction.action != ResearchFillAction.CLOSE_LONG
        ))
    for offset, instruction in enumerate(typed_instructions):
        info = item.lot_info[instruction.symbol]
        execution_price = item.execution_prices.get(instruction.symbol)
        order_quantity = abs(instruction.delta_quantity)
        buy = instruction.action is ResearchFillAction.OPEN_LONG
        order_minimum = order_minimums.get(instruction.symbol)
        if order_minimum is not None:
            info = replace(info, lot_size=1)
        order_id = f"{namespace}:O:{index:08d}:{offset:04d}{order_suffix}"
        reject_reason: str | None = None
        ratio = item.fill_ratio_by_symbol.get(instruction.symbol, 1.0)
        raw_fill_quantity = int(order_quantity * Decimal(str(ratio)))
        increment = 1 if order_minimum is not None else info.lot_size
        market_rejection = None
        if verified_market is not None:
            day = item.execution_at.date()
            market_rejection = verified_market.reject_reason(
                instruction.symbol, day,
                Decimal(str(execution_price)) if execution_price is not None else None, buy=buy,
            )
            if market_rejection is None:
                raw_fill_quantity = min(raw_fill_quantity, verified_market.size_cap(
                    instruction.symbol, day, execution_model.max_volume_participation,
                ))
        fill_quantity = raw_fill_quantity // increment * increment
        if verified_market is not None and not buy and raw_fill_quantity == order_quantity:
            book = state.positions[instruction.symbol]
            if order_quantity == book.quantity:
                fill_quantity = raw_fill_quantity
        # issue #396:执行日全天停牌 → 拒单(fail-visible),持仓保留至复牌,
        # 不再按停牌前最后一个可见 close 静默成交。优先级在显式拒单清单之后
        # (冻结输入指定拒单的语义不变);shortfall 与其他拒单分支同口径。
        if instruction.symbol in item.rejected_symbols:
            reject_reason = "冻结研究输入指定拒单"
            fill_quantity = 0
        elif market_rejection is not None:
            reject_reason = market_rejection
            fill_quantity = 0
        elif instruction.symbol in item.suspended_symbols:
            reject_reason = "停牌日拒绝成交(execution_suspended)"
            fill_quantity = 0
        elif execution_price is None:
            reject_reason = "执行日缺少行情(execution_bar_missing)"
            fill_quantity = 0
        elif order_minimum is not None and order_quantity < order_minimum and not (
            instruction.action is ResearchFillAction.CLOSE_LONG
            and instruction.target_quantity == 0
            and instruction.current_quantity == order_quantity
        ):
            reject_reason = "申报数量低于板块最低限制(minimum_order_quantity)"
            fill_quantity = 0
        elif (
            max_positions is not None
            and instruction.action is ResearchFillAction.OPEN_LONG
            and instruction.symbol not in held
            and len(held) >= max_positions
        ):
            reject_reason = "已成交持仓达到数量上限(max_positions)"
            fill_quantity = 0
        elif fill_quantity <= 0:
            reject_reason = "成交比例不足一个合法交易单位"
        count_turnover = (turnover_notional_cap is not None
                          and not _forced_sale(instruction.action, instruction.symbol, forced_sales))
        if turnover_notional_cap is not None and count_turnover and fill_quantity and execution_price is not None:
            unit_value = _notional(Decimal(increment), execution_price, info)
            affordable = int(turnover_notional_cap // unit_value) * increment
            fill_quantity = min(fill_quantity, affordable)
            if fill_quantity == 0 or (
                order_minimum is not None and fill_quantity < order_minimum
                and fill_quantity != order_quantity
            ):
                fill_quantity = 0
                reject_reason = "成交金额超过剩余换手额度(turnover_execution_limit)"
        if fill_quantity <= 0:
            orders.append(
                ResearchOrder(
                    research_order_id=order_id,
                    instruction_id=instruction.instruction_id,
                    symbol=instruction.symbol,
                    action=instruction.action,
                    quantity=order_quantity,
                    status=ResearchOrderStatus.REJECTED,
                    reject_reason=reject_reason,
                )
            )
            state.fill_shortfall += _notional(
                order_quantity,
                execution_price if execution_price is not None else item.prices[instruction.symbol],
                info,
            )
            continue

        assert execution_price is not None
        fill_price = Decimal(str(execution_price))
        # issue #482:费用回退值读生效执行模型(fee_config.overrides 已并入)。
        commission_rate, commission_min, slippage_bps = _order_fee_terms(info, execution_model)
        # issue #337:末端买入按可用现金裁剪 —— sizing 按决策价预算、成交按
        # 执行价结算,价差漂移逐笔累积会把现金缓冲吃穿;削减不足一手的末端
        # 买入并记入 fill_shortfall,而不是让整条 run 被「现金为负」拒绝。
        filled = Decimal(fill_quantity)
        if instruction.action is ResearchFillAction.OPEN_LONG:
            clipped_quantity = _clip_buy_quantity_to_cash(
                fill_quantity=fill_quantity,
                price=fill_price,
                info=info,
                available_cash=state.cash if opening_cash is None else min(opening_cash, state.cash),
                commission_rate=commission_rate,
                commission_min=commission_min,
                slippage_bps=float(slippage_bps),
            )
            if clipped_quantity > 0:
                logger.warning(
                    "research_run.fill_clipped_by_cash",
                    symbol=instruction.symbol,
                    decision_index=index,
                    business_date=item.business_date.isoformat(),
                    ordered_shares=fill_quantity,
                    clipped_shares=clipped_quantity,
                    available_cash=str(state.cash),
                    message="末端买入按可用现金裁剪,削减部分计入 fill_shortfall",
                )
                filled -= Decimal(clipped_quantity)
                if order_minimum is not None and filled < order_minimum:
                    filled = Decimal(0)
        if filled <= 0:
            # 裁剪后不足一手:整单拒单(现金不足),记全额 shortfall。
            orders.append(
                ResearchOrder(
                    research_order_id=order_id,
                    instruction_id=instruction.instruction_id,
                    symbol=instruction.symbol,
                    action=instruction.action,
                    quantity=order_quantity,
                    status=ResearchOrderStatus.REJECTED,
                    reject_reason="可用现金不足一手,末端买入按现金裁剪拒单",
                )
            )
            state.fill_shortfall += _notional(
                order_quantity,
                execution_price,
                info,
            )
            continue
        status = (
            ResearchOrderStatus.FILLED
            if filled == order_quantity
            else ResearchOrderStatus.PARTIALLY_FILLED
        )
        if turnover_notional_cap is not None and count_turnover:
            turnover_notional_cap -= _notional(filled, fill_price, info)
        orders.append(
            ResearchOrder(
                research_order_id=order_id,
                instruction_id=instruction.instruction_id,
                symbol=instruction.symbol,
                action=instruction.action,
                quantity=order_quantity,
                status=status,
            )
        )
        if filled < order_quantity:
            state.fill_shortfall += _notional(
                order_quantity - filled,
                float(fill_price),
                info,
            )
        notional = _notional(filled, float(fill_price), info)
        commission = max(
            notional * Decimal(str(commission_rate)),
            Decimal(str(commission_min)),
        )
        # Pydantic JSON 重载可能把 ``5`` 还原为 ``5.0``;先归一为 float,
        # 避免 Decimal 指数差异让等值金额产生不同的重放 checksum。
        slippage = (
            notional
            * Decimal(str(float(slippage_bps)))
            / Decimal("10000")
        )
        tax = Decimal()
        if instruction.action is ResearchFillAction.CLOSE_LONG:
            tax_rate = (
                info.stamp_tax_rate
                if info.stamp_tax_rate is not None
                else execution_model.sell_tax_rate
            )
            tax = notional * Decimal(str(tax_rate))
        fill = ResearchFill(
            research_fill_id=f"{namespace}:F:{index:08d}:{offset:04d}{order_suffix}",
            research_order_id=order_id,
            symbol=instruction.symbol,
            action=instruction.action,
            quantity=filled,
            price=fill_price,
            commission=commission,
            tax=tax,
            slippage=slippage,
            filled_at=item.execution_at,
        )
        _apply_research_fill(
            state, fill, info, item.business_date if opening_cash is None else fill.filled_at.date()
        )
        if opening_cash is not None and buy:
            opening_cash -= notional + commission + slippage
        if max_positions is not None:
            if state.positions[fill.symbol].quantity > 0:
                held.add(fill.symbol)
            else:
                held.discard(fill.symbol)
        fills.append(fill)
    return tuple(orders), tuple(fills)


def _pipeline_namespace(manifest: ResearchRunManifest) -> str:
    """同一冻结输入跨重放保持稳定的研究身份命名空间。"""
    return f"RR-PIPE-{manifest.input_checksum[:20]}"


def _notional(
    quantity: Decimal,
    price: float | Decimal,
    info: AssetLotInfo,
) -> Decimal:
    return (
        quantity
        * Decimal(str(price))
        * Decimal(str(info.multiplier))
    )


def _clip_buy_quantity_to_cash(
    *,
    fill_quantity: int,
    price: Decimal,
    info: AssetLotInfo,
    available_cash: Decimal,
    commission_rate: float,
    commission_min: float,
    slippage_bps: float,
) -> int:
    """末端买入按可用现金裁剪,返回应削减的股数(issue #337;0 = 零削减)。

    买入总成本上界 = notional x (1 + commission_rate + slippage_frac)
    + commission_min(佣金取 max(比例, 最低佣金) 的保守放缩)。按可用现金
    反解可负担 notional,向下取整到手数 —— 手数粒度天然构成现金的漂移
    余量,保证成交后 ``cash >= 0``:账本的「现金为负」fail-closed 检查
    保留作账本 bug 兜底,不再被正常的决策价/执行价漂移触发。现金充裕时
    零削减,正常路径行为不变。
    """

    def _cost_upper_bound(notional: Decimal) -> Decimal:
        return notional * (
            Decimal("1")
            + Decimal(str(commission_rate))
            + Decimal(str(slippage_bps)) / Decimal("10000")
        ) + Decimal(str(commission_min))

    notional = _notional(Decimal(fill_quantity), float(price), info)
    if available_cash >= _cost_upper_bound(notional):
        return 0
    unit = price * Decimal(str(info.multiplier))
    if unit <= 0:
        return 0
    affordable_notional = (
        available_cash - Decimal(str(commission_min))
    ) / (
        Decimal("1")
        + Decimal(str(commission_rate))
        + Decimal(str(slippage_bps)) / Decimal("10000")
    )
    if affordable_notional <= 0:
        return fill_quantity
    affordable_shares = (
        int(affordable_notional / unit) // info.lot_size * info.lot_size
    )
    if affordable_shares >= fill_quantity:
        return 0
    return fill_quantity - affordable_shares


def _apply_research_fill(
    state: _PipelineState,
    fill: ResearchFill,
    info: AssetLotInfo,
    business_date: date,
) -> None:
    book = state.positions.setdefault(fill.symbol, _BookPosition())
    multiplier = Decimal(str(info.multiplier))
    notional = fill.quantity * fill.price * multiplier
    if fill.action is ResearchFillAction.OPEN_LONG:
        total_quantity = book.quantity + fill.quantity
        book.average_price = (
            (
                book.average_price * book.quantity
                + fill.price * fill.quantity
            )
            / total_quantity
        )
        if book.quantity == 0:
            book.opened_on = business_date
            book.high_water_price = fill.price
        book.quantity = total_quantity
        book.high_water_price = max(book.high_water_price, fill.price)
        state.cash -= notional + fill.commission + fill.slippage
    elif fill.action is ResearchFillAction.CLOSE_LONG:
        if fill.quantity > book.quantity:
            raise ResearchConstraintViolationError(
                f"{fill.symbol} 研究成交导致超卖"
            )
        book.realized_pnl += (
            fill.price - book.average_price
        ) * fill.quantity * multiplier
        book.quantity -= fill.quantity
        state.cash += notional - fill.commission - fill.tax - fill.slippage
        if book.quantity == 0:
            book.average_price = Decimal()
            book.opened_on = None
            book.high_water_price = Decimal()
    else:
        raise ResearchConstraintViolationError(
            "通用组合流水线仅支持 long-only 研究成交"
        )
    state.fees_paid += fill.commission
    state.tax_paid += fill.tax
    state.slippage_paid += fill.slippage
    if state.cash < Decimal("-0.01"):
        raise ResearchConstraintViolationError(
            f"研究成交后现金为负: {state.cash}"
        )


def _post_execution_mark(
    symbol: str,
    prices: Mapping[str, float],
    execution_prices: Mapping[str, float],
    *,
    mark_from_decision: bool,
) -> Decimal:
    # 执行日缺行情时,持仓沿用最新已知估值,撮合入口仍会拒单。
    fallback = prices.get(symbol, 0.0) if mark_from_decision else 0.0
    return Decimal(str(execution_prices.get(symbol, fallback)))


def _mark_after_execution(
    state: _PipelineState,
    item: PortfolioDecisionInput,
    *,
    mark_from_decision: bool = False,
    marks: Mapping[str, float] | None = None,
) -> tuple[tuple[ResearchPosition, ...], LedgerSnapshot]:
    positions: list[ResearchPosition] = []
    market_value = Decimal()
    realized = Decimal()
    unrealized = Decimal()
    for symbol, book in sorted(state.positions.items()):
        price = Decimal(str(marks.get(symbol, 0))) if marks is not None else _post_execution_mark(
            symbol, item.prices, item.execution_prices, mark_from_decision=mark_from_decision
        )
        info = item.lot_info.get(symbol)
        if info is None and (book.quantity > 0 or book.realized_pnl != 0):
            raise ResearchConstraintViolationError(
                f"持仓 {symbol} 缺少执行元数据"
            )
        multiplier = Decimal(str(info.multiplier if info is not None else 1.0))
        value = book.quantity * price * multiplier
        symbol_unrealized = (
            (price - book.average_price) * book.quantity * multiplier
            if book.quantity > 0
            else Decimal()
        )
        market_value += value
        realized += book.realized_pnl
        unrealized += symbol_unrealized
        if book.quantity > 0:
            book.high_water_price = max(book.high_water_price, price)
        if book.quantity > 0 or book.realized_pnl != 0:
            positions.append(
                ResearchPosition(
                    symbol=symbol,
                    position_side=ResearchPositionSide.LONG,
                    quantity=book.quantity,
                    average_price=book.average_price,
                    market_price=price,
                    market_value=value,
                    realized_pnl=book.realized_pnl,
                    unrealized_pnl=symbol_unrealized,
                )
            )
    equity = state.cash + market_value + state.action_receivable
    state.equity_high_water = max(state.equity_high_water, equity)
    ledger = LedgerSnapshot(
        cash=state.cash,
        market_value=market_value,
        margin_used=Decimal(),
        realized_pnl=realized,
        unrealized_pnl=unrealized,
        equity=equity,
        fees_paid=state.fees_paid,
        tax_paid=state.tax_paid,
        slippage_paid=state.slippage_paid,
        fill_shortfall=state.fill_shortfall,
        corporate_action_receivable=state.action_receivable,
    )
    return tuple(positions), ledger


class _ResumeReplayStub(NamedTuple):
    """resume 校验 / 账本重放所需的逐期瘦记录(#470 前半场)。

    :func:`_pipeline_state_from_resume` 与 ``resume_from`` 的时序校验只消费
    这五个字段;完整 ``PortfolioDecisionInput`` 的重对象(features /
    candidates / signals / covariance,全市场期均数万 FeatureValue)由
    :meth:`aprefetch_inputs` 在抽取 stub 后即时释放。

    #470 后半场:流式续跑的前缀记录改由 stub-only 装载流提供
    (:meth:`FrozenInputLoader.load_resume_stub`,装载域收窄到种子成交 /
    持仓涉及的标的)—— 前缀期连完整输入都不再构建,五字段直接由 close
    矩阵 + 发布 instruments 元数据构造。
    """

    business_date: date
    decision_at: datetime
    lot_info: Mapping[str, AssetLotInfo]
    prices: Mapping[str, float]
    execution_prices: Mapping[str, float]


def _resume_stub_of(item: Any) -> _ResumeReplayStub:
    """resume 装载流的当期记录归一化为瘦记录(#470)。

    两个来源结构兼容(五个字段,消费面见 :func:`_pipeline_state_from_resume`):

    * stub-only 装载流 —— 已是 :class:`_ResumeReplayStub`,原样返回;
    * 主线完整输入 ``PortfolioDecisionInput``(无 stub 流的调用方 / 测试)
      —— 抽取五字段即时释放重对象(#470 前半场语义)。
    """

    if isinstance(item, _ResumeReplayStub):
        return item
    return _ResumeReplayStub(
        business_date=item.business_date,
        decision_at=item.decision_at,
        lot_info=item.lot_info,
        prices=item.prices,
        execution_prices=item.execution_prices,
    )


def _pipeline_state_from_resume(
    completed: Sequence[DecisionBundle | ResumeLedgerSeed],
    inputs: Sequence[Any],
    *,
    mark_from_decision: bool = False,
) -> _PipelineState:
    """从已完成决策前缀精确重建组合管线账本状态(issue #314)。

    输入序列可以是完整 ``PortfolioDecisionInput``(Sequence 模式 / 测试)
    或 :class:`_ResumeReplayStub` 瘦记录(流式模式,#470)—— 两者只消费
    ``lot_info`` / ``business_date`` / ``prices`` / ``execution_prices``。

    数值面三条线,全部与全新执行**逐位等值**(Decimal 的 str 表示参与
    checksum,数值相等但刻度不同也会漂移,不能只做数值恢复):

    * 现金 / cumulative 费用 / fill_shortfall / 组合权益高水位 —— 直接取
      最后一个已完成决策的 ledger 与 risk_state(落库即原始 Decimal 文本,
      刻度无损);
    * cooldown / paused —— 取 risk_state;
    * 逐标的账本(数量/均价/已实现盈亏/opened_on/价格高水位)—— **按前缀
      全部成交重放** :meth:`_apply_research_fill` 的账本字段算术(同一
      运算序列作用在同一 fill/lot_info 值上,含 realized_pnl 的刻度残留),
      最后逐项对照最后一个决策的 positions / risk_state 记录,不一致抛错
      (拒绝种子 → 全量重算,防实现漂移静默穿透)。

    持仓字典按成交首次出现顺序重建,与全新执行 ``setdefault`` 的插入序
    一致(dict 序影响逐项求和顺序)。quantity=0 且已实现盈亏=0 的账本不在
    positions 记录中,由重放自然还原。
    """

    last = completed[-1]
    state = _PipelineState(
        cash=last.ledger.cash,
        fees_paid=last.ledger.fees_paid,
        tax_paid=last.ledger.tax_paid,
        slippage_paid=last.ledger.slippage_paid,
        fill_shortfall=last.ledger.fill_shortfall,
        cooldown_until=dict(last.risk_state.cooldown_until),
        equity_high_water=last.risk_state.portfolio_equity_high_water,
        portfolio_paused=last.risk_state.portfolio_paused,
    )
    for index, bundle in enumerate(completed):
        item = inputs[index]
        lot_info = item.lot_info
        business_date = item.business_date
        # 决策前盯市(_mark_current_book):quantity>0 的账本按决策价更新
        # 价格高水位(max 与顺序无关,取值即参与比较的某个操作数,刻度一致)。
        # 原路径要求 quantity>0 账本必须有决策价与执行元数据,缺失即失败 ——
        # 重放保持同一条件(异常 → 拒绝种子 → 全量重算)。
        for symbol, book in state.positions.items():
            if book.quantity <= 0:
                continue
            if symbol not in item.prices or symbol not in lot_info:
                raise ValueError(f"{symbol} 当前持仓缺少决策价格或执行元数据")
            book.high_water_price = max(
                book.high_water_price, Decimal(str(item.prices[symbol]))
            )
        for fill in bundle.fills:
            info = lot_info[fill.symbol]
            multiplier = Decimal(str(info.multiplier))
            book = state.positions.setdefault(fill.symbol, _BookPosition())
            # 与 _apply_research_fill 的账本字段算术逐行一致(不动现金/费用,
            # 两者由 ledger 直接恢复;负现金检查在原始路径已保证)。
            if fill.action is ResearchFillAction.OPEN_LONG:
                total_quantity = book.quantity + fill.quantity
                book.average_price = (
                    book.average_price * book.quantity + fill.price * fill.quantity
                ) / total_quantity
                if book.quantity == 0:
                    book.opened_on = business_date
                    book.high_water_price = fill.price
                book.quantity = total_quantity
                book.high_water_price = max(book.high_water_price, fill.price)
            elif fill.action is ResearchFillAction.CLOSE_LONG:
                if fill.quantity > book.quantity:
                    raise ValueError(f"{fill.symbol} 种子重放出现超卖成交")
                book.realized_pnl += (
                    fill.price - book.average_price
                ) * fill.quantity * multiplier
                book.quantity -= fill.quantity
                if book.quantity == 0:
                    book.average_price = Decimal()
                    book.opened_on = None
                    book.high_water_price = Decimal()
            else:
                raise ValueError(f"{fill.symbol} 种子重放遇到非 long-only 成交")
        # 成交后盯市(_mark_after_execution):quantity>0 的账本按成交价更新
        # 价格高水位。
        for symbol, book in state.positions.items():
            if book.quantity > 0:
                book.high_water_price = max(
                    book.high_water_price,
                    _post_execution_mark(
                        symbol, item.prices, item.execution_prices,
                        mark_from_decision=mark_from_decision,
                    ),
                )
    _verify_resume_state(state, last)
    return state


def _verify_resume_state(
    state: _PipelineState, last: DecisionBundle | ResumeLedgerSeed,
) -> None:
    """重放账本 vs 最后决策记录逐项对照(不一致即拒绝种子,fail-closed)。"""

    recorded = {item.symbol: item for item in last.positions}
    for symbol, book in state.positions.items():
        position = recorded.get(symbol)
        if position is None:
            if book.quantity != 0 or book.realized_pnl != 0:
                raise ValueError(f"{symbol} 重放账本未出现在决策记录中")
            continue
        if (
            book.quantity != position.quantity
            or book.average_price != position.average_price
            or book.realized_pnl != position.realized_pnl
        ):
            raise ValueError(f"{symbol} 重放账本与决策记录不一致")
        if book.opened_on != last.risk_state.opened_on.get(symbol):
            raise ValueError(f"{symbol} 重放 opened_on 与风险状态不一致")
        if book.quantity <= 0:
            # #314 种子校验修正(2026-09-13):``_risk_state`` 的价格高水位
            # 只记录 ``quantity > 0`` 的标的,而**已平仓账面**(quantity=0 且
            # realized_pnl != 0,故仍出现在 ``positions`` 记录中)没有对应
            # 记录值 —— 拿 None 比较必然误判「重放价格高水位与风险状态不
            # 一致」,种子被拒 → 每次重试从零重算(生产形态:最后一个已
            # 完成决策恰好平仓且平仓价 != 建仓价;单测价格恒定
            # realized_pnl=0 时记账不入 positions,故未暴露)。平仓账面的
            # quantity / average_price / realized_pnl / opened_on 已在上方
            # 逐项校验;高水位在 quantity=0 时无风险语义(平仓分支已重置),
            # 跳过该项比较。
            continue
        recorded_high_water = last.risk_state.high_water_prices.get(symbol)
        if (
            recorded_high_water is None
            or float(book.high_water_price) != recorded_high_water
        ):
            raise ValueError(f"{symbol} 重放价格高水位与风险状态不一致")
    if set(recorded) - set(state.positions):
        missing = sorted(set(recorded) - set(state.positions))
        raise ValueError(f"重放账本缺少持仓记录: {missing}")


def _risk_state(
    state: _PipelineState,
    ledger: LedgerSnapshot,
) -> ResearchRiskState:
    drawdown = (
        float(
            (state.equity_high_water - ledger.equity)
            / state.equity_high_water
        )
        if state.equity_high_water > 0
        else 0.0
    )
    return ResearchRiskState(
        cooldown_until=dict(sorted(state.cooldown_until.items())),
        opened_on={
            symbol: book.opened_on
            for symbol, book in sorted(state.positions.items())
            if book.quantity > 0 and book.opened_on is not None
        },
        high_water_prices={
            symbol: float(book.high_water_price)
            for symbol, book in sorted(state.positions.items())
            if book.quantity > 0
        },
        portfolio_equity_high_water=state.equity_high_water,
        portfolio_drawdown=drawdown,
        portfolio_paused=state.portfolio_paused,
    )


__all__ = [
    "PortfolioDecisionInput",
    "PortfolioPipelineAdapter",
]
