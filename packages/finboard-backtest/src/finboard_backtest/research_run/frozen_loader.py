"""冻结产物 → 组合流水线机械输入加载器(issue #143)。

把 ``ResearchRunManifest`` 冻结的 dataset_releases / factor_snapshots 引用加载成
``PortfolioDecisionInput`` 的**机械字段**(价格 / 执行元数据 / 候选池 / 特征 /
artifact 绑定),供 ``PortfolioPipelineAdapter`` 使用。

issue #187:多数据集联合消费。=== dataset_releases 按 kind 融合 ===
* ``bars`` release —— 行情 / 候选池 / 执行元数据(主发布,仍要求恰好一个);
* ``daily_metrics`` / ``financial_indicators`` release —— 研究数据观测
  (pb / 市值 / 换手 / ROE 等),按 ``available_at <= decision_at`` PIT 门控
  读取并映射为 ``FeatureValue``,与 ``factor_snapshots`` 的观测合并。
manifest 冻结多个 release 时,一个 bars 主发布 + 若干研究数据发布联合消费。

边界:**信号(``NormalizedSignal``)不在本加载器生成**。现有策略实现是事件驱动实盘
``Strategy``(消费 ``MarketDataEvent`` → ``ctx.submit_order``),没有「OHLCV → 批量
信号」的离线函数;每个策略的信号逻辑需要独立设计(属于策略实现工作,非队列迁移)。
因此本加载器产出 :class:`LoadedDecisionContext`(机械字段),由调用方(真实适配器
工厂)补充信号后再构造完整的 ``PortfolioDecisionInput``。本期 worker 端到端测试用
固定样本 :class:`~finboard_backtest.research_run.adapters.DecisionSequenceAdapter`,
不走本加载器。

复用的现成服务(无需新写 Parquet/DB 读取):
* ``FrozenReleaseProvider.fetch_point_in_time_bars`` —— PIT 门控行情读取
* ``FrozenReleaseProvider.fetch_daily_metrics`` / ``fetch_financial_indicators``
  —— 研究数据发布观测读取(issue #187)
* ``FeatureSnapshotRepository.get`` —— 因子快照反序列化(JSON-in-DB)
* ``ResearchDatasetRelease.instruments`` —— 候选元数据 / 执行规则

不连 broker / 不下实盘单 / 不修改持仓。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from functools import lru_cache
from typing import TYPE_CHECKING, NamedTuple, Protocol

import numpy as np
import structlog

from finboard_backtest.portfolio.contracts import AssetLotInfo
from finboard_backtest.research_run.contracts import (
    FeatureValue,
    FrozenArtifactRef,
    ResearchRunInterruptedError,
    ResearchRunManifest,
    UniverseCandidate,
)

if TYPE_CHECKING:
    import pyarrow as pa

    from finboard_backtest.factor_lab import PriceFeatureProcessPool
    from finboard_data.factor_lab import FeatureObservation, FeatureSnapshot
    from finboard_data.factors import FactorInputBatch, FactorInputRecord
    from finboard_data.releases import (
        FrozenReleaseProvider,
        PointInTimeBar,
        ReleaseCapabilityError,
        ReleasedInstrument,
    )
    from finboard_data.research import DailySecurityMetrics, FinancialIndicator
    from finboard_shared.types import InstrumentType, Market

logger = structlog.get_logger(__name__)


class ReleaseProviderFactory(Protocol):
    """按 release_id 构造 ``FrozenReleaseProvider`` 的工厂(注入点)。"""

    def __call__(self, release_id: str) -> FrozenReleaseProvider: ...


class FeatureSnapshotProvider(Protocol):
    """按 snapshot_id 读取 ``FeatureSnapshot`` 的回调(注入点)。"""

    async def __call__(self, snapshot_id: str) -> FeatureSnapshot | None: ...


class FactorSeriesRecordLike(Protocol):
    """加载器消费的因子序列视图(issue #360)。

    ``finboard_persistence.FactorSeriesRecord`` 结构性满足本协议(loader
    不直接依赖 persistence);``dates`` 为升序决策日,``values`` 为
    ``{date(ISO): {symbol: float|null}}`` 逐日截面。只读成员用 property
    声明(可变容器型别的协议匹配要求只读访问器)。
    """

    @property
    def series_id(self) -> str: ...

    @property
    def code_artifact(self) -> str: ...

    @property
    def release_id(self) -> str: ...

    @property
    def dates(self) -> tuple[date, ...]: ...

    @property
    def values(self) -> Mapping[str, Mapping[str, float | None]]: ...


class FactorSeriesProvider(Protocol):
    """按 series_id 读取因子序列工件的回调(注入点,issue #360)。"""

    async def __call__(self, series_id: str) -> FactorSeriesRecordLike | None: ...


#: 预计算段进度回调(issue #450):phase 文本 → None。实现方(适配器工厂,
#: 见 ``build_run_phase_reporter``)尽力而为写 job 的 phase 字段,失败不阻断
#: 加载;本模块只在预建循环内按节流调用,done/total 数值列不动(#308 口径)。
PrecomputeProgressReporter = Callable[[str], Awaitable[None]]
#: 预计算段的取消探针(#450 追续):每次进度打点时轮询 run status /
#: job cancel_requested,被取消即抛 ResearchRunInterruptedError(实现方
#: :func:`build_run_cancel_probe`,毫秒级只读查询)。
PrecomputeCancelProbe = Callable[[], Awaitable[None]]

#: 预计算进度帧节流(issue #450):逐标的完成计数每达到该步长上报一帧
#: (首帧与末帧强制)。全市场 5534 标的 x close/daily 两段 ≈ 每段 ~22 帧,
#: DB 写入量可忽略;不节流的逐标的写入既无必要也不可读。
_PRECOMPUTE_PROGRESS_STEP = 256


def _make_precompute_ticker(
    progress: PrecomputeProgressReporter | None,
    label: str,
    total: int,
    cancel_probe: PrecomputeCancelProbe | None = None,
) -> Callable[[], Awaitable[None]]:
    """构造逐标的完成打点器(issue #450):按节流上报预计算进度帧。

    每个标的构建完成后调用返回的打点器一次;``done`` 为 1、达到步长或等于
    ``total`` 时上报 ``research_run:decision_load precompute <label>
    <done>/<total>``(其余静默返回)。``progress`` 为 None 且无
    ``cancel_probe`` 或 total 为 0 时返回 no-op,零开销。上报异常一律吞掉
    —— 进度是纯可观测性,不改变预建结果与失败语义。

    issue #450 追续:``cancel_probe`` 非空时在每次上报点(步长节流,全市场
    ≈ 每 200ms 一次)先轮询取消/run 状态,被取消即抛
    :class:`ResearchRunInterruptedError` 中止预建——预计算段此前是取消
    检查的空白区(整段 3-5 分钟只报进度不查取消),取消信号要等首个分块
    边界才被看见。探针异常**不吞**(与进度上报相反)。
    """
    if (progress is None and cancel_probe is None) or total <= 0:

        async def _noop() -> None:
            return None

        return _noop

    done = 0

    async def _tick() -> None:
        nonlocal done
        done += 1
        if done != 1 and done != total and done % _PRECOMPUTE_PROGRESS_STEP != 0:
            return
        if cancel_probe is not None:
            await cancel_probe()
        if progress is not None:
            with contextlib.suppress(Exception):
                await progress(
                    f"research_run:decision_load precompute {label} {done}/{total}"
                )

    return _tick


#: 逐标的并发加载的信号量上限(实际磁盘读仍受 provider 内 ParquetCache
#: 信号量约束;这里限制的是同时在途的任务数与结果占用的峰值内存)。
_LOAD_CONCURRENCY = 8

#: close 矩阵池分发的有界在途窗口(2026-09-14 内存):列式肥结果每标的
#: ≈0.7MB Python 对象,在途数 x 窗口即合并段的瞬时驻留上界;64 ≈ 45MB,
#: 远大于 8 个池 worker 的消费速度,不构成吞吐瓶颈。
_CLOSE_POOL_MAX_INFLIGHT = 64


def _declared_domain_instruments(
    manifest: ResearchRunManifest,
    instruments: Sequence[ReleasedInstrument],
) -> list[ReleasedInstrument]:
    """声明 ``explicit_symbols`` 时把评估域收窄为 explicit ∩ 发布标的(#254/#299)。

    close 矩阵预建与逐期机械字段加载共用本收窄:声明域之外的价格 /
    执行元数据 / 研究观测不会被任何下游消费(universe 过滤与信号求值都
    在声明域内,#254)。声明但发布中缺失的标的由 ``_apply_universe_filter``
    发具名 warning,此处不重复告警。
    """
    from finboard_backtest.strategy_spec.universe_precheck import explicit_symbol_domain

    narrowed, _missing = explicit_symbol_domain(
        manifest.strategy_spec.universe, instruments
    )
    scope = manifest.scoped_execution_symbols
    if scope is not None:
        narrowed = [item for item in narrowed if item.code in scope]
    if len(narrowed) != len(instruments):
        logger.debug(
            "frozen_loader.close_matrix_domain_narrowed",
            declared=len(manifest.strategy_spec.universe.explicit_symbols),
            domain_size=len(narrowed),
            release_size=len(instruments),
            message="close 矩阵与机械字段加载按 explicit_symbols 声明域收窄",
        )
    return narrowed

#: close 矩阵全区间读取使用的 decision_at 上界(发布区间内的 bar 全部可见;
#: available_at 由各市场收盘规则派生,不会超过发布末日)。
_PIT_UNBOUNDED = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)


def _wants_execution_open(manifest: ResearchRunManifest) -> bool:
    """执行价基是否为 open(issue #336):timing=next_open 时 True。

    next_open 语义 = 下一交易日开盘成交;next_close = 下一交易日收盘。
    """
    from finboard_backtest.strategy_spec.contracts import ExecutionTiming

    return (
        manifest.strategy_spec.execution_model.timing is ExecutionTiming.NEXT_OPEN
    )


def _end_of_day(at: datetime) -> datetime:
    """执行日的日终时点(同一时区):执行日 bar 在此刻必然可见(#336)。

    D1 bar 的 available_at 为本市场收盘规则时点(A 股 15:30),恒早于当日
    23:59;执行价读取用日终门控即可看到执行日 bar,同时不越过执行日
    (执行日次日及其后的 bar 仍不可见,不引入执行日之后的任何数据)。
    """
    return datetime.combine(at.date(), time(23, 59), tzinfo=at.tzinfo)


def _datetime_epoch_micros(value: datetime) -> int:
    """aware/naive datetime → epoch 微秒(整数精确,不经 float timestamp)。

    aware 即 UTC 瞬时(naive/aware 互比由查询方按构建期记忆的时区属性
    前置拒绝,保持旧「直接比较」的 TypeError 语义,#439)。
    """
    epoch = datetime(1970, 1, 1, tzinfo=UTC) if value.tzinfo else datetime(1970, 1, 1)
    delta = value - epoch
    return delta.days * 86_400_000_000 + delta.seconds * 1_000_000 + delta.microseconds


@lru_cache(maxsize=8)
def _d1_available_calendar(market: Market, start: date, end: date) -> np.ndarray:
    """用冻结发布日线口径派生 UTC 可见时点,按市场和日期范围复用。"""
    from finboard_data.releases import d1_available_at

    count = (end - start).days + 1
    first = start.toordinal()
    calendar = np.fromiter(
        (_datetime_epoch_micros(d1_available_at(market, date.fromordinal(first + i))) for i in range(count)),
        dtype=np.int64,
        count=count,
    )
    calendar.flags.writeable = False
    return calendar


@dataclass(frozen=True, slots=True)
class SymbolCloseHistory:
    """单标的冻结全区间 close 历史(close 矩阵切片底座,issue #287)。

    三个序列都按 bar 时间升序且构建时校验非递减。内部表示为原生数组
    (#439,替代 Python 对象元组:每 (天, 标的) 的 datetime/date/装箱 float
    ≈150B 降到 int64/float64 ≈24B,全市场 5534 标的 x ~2800 天从 ~2.5GB
    降到 ~400MB):``available_at_us`` 是 provider 的 PIT 门控键(epoch 微秒,
    aware 即 UTC 瞬时),``date_days`` 是逐期读取原有的日期上界过滤键
    (epoch 天数)。两个键的「可见集合」都是时间升序前缀,``visible_index``
    对两键各做一次 ``searchsorted(side="right")`` 取较小边界,与「逐期
    PIT 过滤后取末根 / 全序列」逐值等价(bisect_right 语义)。

    公开四方法(:meth:`visible_index` / :meth:`close_at` / :meth:`open_at` /
    :meth:`series_until`)签名与返回类型与元组表示时代逐值一致;datetime
    只在查询入参 / 返回值边界按需转换,不在构建期物化整列 Python 对象。
    """

    #: epoch 微秒 int64(单调不减;与 ``date_days`` 同长)
    available_at_us: np.ndarray
    #: epoch 天数 int64
    date_days: np.ndarray
    #: float64
    closes: np.ndarray
    #: available_at 序列的时区属性(取构建期首元素;查询 as_of 的
    #: naive/aware 与之不匹配时保持旧直接比较的 TypeError)
    available_tz_aware: bool = False
    #: available_at 的时区(构建期首元素原样保留;末根观测时点按需重建时
    #: 保证与列式路径同一 instant + 同一 wall-clock 表示,#450 追续)
    available_tz: tzinfo | None = None
    #: 可选携带的 open 平行序列(issue #336):仅 timing=next_open 的 run 在
    #: 矩阵预建时附带,与 close 严格同长;``None`` 表示未携带(close-only
    #: 矩阵),open 查询由调用方回退逐期对象路径读取。
    opens: np.ndarray | None = None

    @classmethod
    def from_sequences(
        cls,
        *,
        available_at: Sequence[datetime],
        dates: Sequence[date],
        closes: Sequence[float] | np.ndarray,
        opens: Sequence[float] | np.ndarray | None = None,
    ) -> SymbolCloseHistory | None:
        """从 Python 序列构建(一次性转原生数组;int64 上校验非递减)。

        ``available_at`` / ``dates`` 任一序列出现回退(异常数据,非递减被
        破坏)时返回 ``None``:前缀切片不再与逐期过滤等价,调用方对该标的
        回退逐期读取(对象路径与列式路径同一防御语义,#439)。空序列合法
        (无可见 bar 语义)。
        """
        available_us = np.fromiter(
            (_datetime_epoch_micros(value) for value in available_at),
            dtype=np.int64,
            count=len(available_at),
        )
        day_numbers = np.fromiter(
            (day.toordinal() - _EPOCH_ORDINAL for day in dates),
            dtype=np.int64,
            count=len(dates),
        )
        if (np.diff(available_us) < 0).any() or (np.diff(day_numbers) < 0).any():
            return None
        tz_aware = bool(available_at[0].tzinfo) if available_at else False
        return cls(
            available_at_us=available_us,
            date_days=day_numbers,
            closes=np.asarray(closes, dtype=np.float64),
            available_tz_aware=tz_aware,
            available_tz=available_at[0].tzinfo if available_at else None,
            opens=None if opens is None else np.asarray(opens, dtype=np.float64),
        )

    @classmethod
    def from_daily_arrays(
        cls,
        *,
        day_numbers: np.ndarray,
        closes: np.ndarray,
        opens: np.ndarray | None,
        market: Market,
        start: date,
        end: date,
        decision_at: datetime,
    ) -> SymbolCloseHistory:
        """从已按日期稳定排序的 D1 列构造 PIT 矩阵。"""
        from finboard_data.releases import d1_available_at

        if day_numbers.size == 0:
            available_us = np.empty(0, dtype=np.int64)
        elif (end - start).days <= 366 * 60:
            start_day = start.toordinal() - _EPOCH_ORDINAL
            available_us = _d1_available_calendar(market, start, end)[day_numbers - start_day]
        else:
            available_us = np.fromiter(
                (
                    _datetime_epoch_micros(d1_available_at(market, date.fromordinal(int(day) + _EPOCH_ORDINAL)))
                    for day in day_numbers
                ),
                dtype=np.int64,
                count=day_numbers.size,
            )
        if available_us.size and decision_at.tzinfo is None:
            raise TypeError("can't compare offset-naive and offset-aware datetimes")
        cut = int(np.searchsorted(available_us, _datetime_epoch_micros(decision_at), side="right"))
        return cls(
            available_at_us=available_us[:cut],
            date_days=day_numbers[:cut],
            closes=np.asarray(closes[:cut], dtype=np.float64),
            available_tz_aware=cut > 0,
            available_tz=UTC if cut else None,
            opens=None if opens is None else np.asarray(opens[:cut], dtype=np.float64),
        )

    def available_at_at(self, index: int) -> datetime:
        """重建 ``index`` 处 bar 的 available_at(与构建期值逐值相等)。

        epoch 微秒整数精确逆变换(``_datetime_epoch_micros`` 的逆):aware
        序列从 UTC 锚点出发再 astimezone 到保留时区(同一 instant + 同一
        wall-clock 表示);naive 序列按其「即 UTC」锚定语义原样还原。
        供矩阵切片路径构造特征观测的观测时点(#450 追续)。
        """
        micros = int(self.available_at_us[index])
        tz = self.available_tz
        if tz is None:
            return datetime(1970, 1, 1) + timedelta(microseconds=micros)
        return (
            datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=micros)
        ).astimezone(tz)

    def visible_index(self, as_of: datetime, *, same_session: bool = False) -> int:
        """返回时点可见的最后一根索引,可限定同一交易日。"""
        if self.available_at_us.size and (
            (as_of.tzinfo is not None) != self.available_tz_aware
        ):
            raise TypeError("can't compare offset-naive and offset-aware datetimes")
        day_number = as_of.date().toordinal() - _EPOCH_ORDINAL
        index = min(
            int(np.searchsorted(self.available_at_us, _datetime_epoch_micros(as_of), side="right")),
            int(
                np.searchsorted(
                    self.date_days,
                    day_number,
                    side="right",
                )
            ),
        ) - 1
        if same_session and index >= 0 and self.date_days[index] != day_number:
            return -1
        return index

    def close_at(self, as_of: datetime) -> float | None:
        """``as_of`` 时点可见的最新 close;无可见 bar 时为 ``None``。"""
        index = self.visible_index(as_of)
        if index < 0:
            return None
        return float(self.closes[index])

    def open_at(self, as_of: datetime) -> float | None:
        """``as_of`` 时点可见最新 bar 的 open(issue #336 执行价基)。

        矩阵未携带 opens 时返回 ``None``,调用方回退逐期对象路径;无可见
        bar 同样返回 ``None``。
        """
        if self.opens is None:
            return None
        index = self.visible_index(as_of)
        if index < 0:
            return None
        return float(self.opens[index])

    def series_until(self, as_of: datetime) -> list[float]:
        """``as_of`` 时点可见的完整 close 序列(时间升序;可能为空)。"""
        index = self.visible_index(as_of)
        if index < 0:
            return []
        return [float(value) for value in self.closes[: index + 1]]


@dataclass(frozen=True, slots=True)
class SymbolDailyMetricsHistory:
    """单标的全部决策期「最新可见 daily_metrics 行」预计算矩阵(#438)。

    每标的对冻结发布做**一次**列式读取,在 numpy 里对 run 冻结的全部
    decision_at 各定位「PIT 最新可见行」(选择语义与逐期
    ``fetch_daily_metrics_columns`` + ``sorted()[-1]`` 逐值等值,见
    :func:`finboard_data.releases._daily_metrics_latest_visible_indices`);
    payload 以紧凑数组常驻(float64 + bool 掩码,int 列独立,预算
    全市场 5534 x 75 期 x 16 列 < 200MB)。``available_at`` / ``source``
    保留选中行的原串/原对象(仅 P 期规模),``record`` 在消费期按需重建
    行 dict 并走 :func:`_daily_metrics_from_release_row`——领域对象的
    Decimal 强转语义与旧路径逐值一致,只是从「每期全历史」降到「每期一行」。
    """

    #: float payload 列名(发布列 ∷ ``_DAILY_METRICS_FLOAT_PAYLOAD_FIELDS`` 序)
    columns: tuple[str, ...]
    #: (n_periods, n_cols) float64;无效格填 0,以 ``valid`` 掩码为准
    values: np.ndarray
    #: (n_periods, n_cols) bool;False → 重建行时该列为 None
    valid: np.ndarray
    #: (n_periods,) int64(int payload 单独存储,避免 float str 化变义)
    limit_status: np.ndarray
    #: (n_periods,) bool
    limit_status_valid: np.ndarray
    #: (n_periods,) int32,选中行 trade_date 的 epoch 天数(无选中行占位 0)
    trade_date_days: np.ndarray
    #: 选中行 available_at 原值(string 列即原 ISO 串);None = 该期无可见行
    available_at: tuple[object, ...]
    #: 选中行 source 原值(string 或 None)
    source: tuple[object, ...]

    @property
    def n_periods(self) -> int:
        return len(self.available_at)

    @property
    def nbytes(self) -> int:
        """数组负载字节数(不含 str/None 元组;规模断言与容量规划用)。"""
        return int(
            self.values.nbytes
            + self.valid.nbytes
            + self.limit_status.nbytes
            + self.limit_status_valid.nbytes
            + self.trade_date_days.nbytes
        )

    def latest_row(self, period: int) -> dict[str, object] | None:
        """重建该期选中行的发布行 dict(与旧 ``to_pylist()[0]`` 逐值等价)。

        string/数值/日期逐列还原为旧对象路径行 dict 的同一形态:float 列
        ``float(arr[i, j])``(与 Arrow double ``to_pylist`` 同值)、null 掩码
        → None、trade_date 由 epoch 天数精确重建 ``date``。无可见行返回 None。
        """
        available = self.available_at[period]
        if available is None:
            return None
        row: dict[str, object] = {
            "available_at": available,
            "trade_date": _EPOCH_DATE + timedelta(days=int(self.trade_date_days[period])),
            "source": self.source[period],
            "limit_status": (
                int(self.limit_status[period]) if self.limit_status_valid[period] else None
            ),
        }
        for j, name in enumerate(self.columns):
            row[name] = float(self.values[period, j]) if self.valid[period, j] else None
        return row

    def record(self, period: int, *, symbol: str) -> DailySecurityMetrics | None:
        """该期选中行 → 领域记录(Decimal 语义与旧路径一致;无可见行为 None)。"""
        from finboard_data.releases import _daily_metrics_from_release_row

        row = self.latest_row(period)
        if row is None:
            return None
        return _daily_metrics_from_release_row(row, symbol=symbol)


@dataclass(frozen=True, slots=True)
class _DailyMetricsPeriodSlot:
    """单个决策期、全体候选标的的「最新可见 daily_metrics 行」槽位。

    逐期槽位是 #438 预计算的存储形态 v2(2026-09-14 内存归因):此前每标的
    一个 (n_periods, n_cols) 矩阵常驻整条 run(全市场 5215 x 556 期 ≈
    0.45GB/发布,驻留是 run 级非期数级);行序转置为「期 → (行=标的, 列)」
    后,单期槽位是独立 numpy 大数组(>512KB 走 VirtualAlloc,释放即归还
    OS),分块消费完成后逐期 :meth:`DailyMetricsPrecompute.release_period`
    真释放,决策段后期驻留衰减到 ~0。行语义与旧矩阵逐值一致。
    """

    #: (n_rows, n_cols) float64;无效格填 0,以 ``valid`` 掩码为准
    values: np.ndarray
    #: (n_rows, n_cols) bool;False → 重建行时该列为 None
    valid: np.ndarray
    #: (n_rows,) int64(int 列独立存储,避免 float str 化变义)
    limit_status: np.ndarray
    #: (n_rows,) bool
    limit_status_valid: np.ndarray
    #: (n_rows,) int32,选中行 trade_date 的 epoch 天数(无选中行占位 0)
    trade_date_days: np.ndarray
    #: 选中行 available_at 原值(构建期经 memo 去重共享;None = 该期无可见行)
    available_at: list[object]
    #: 选中行 source 原值(string 或 None,memo 去重)
    source: list[object]

    def row_payload(self, row: int) -> int:
        return int(
            self.values[row].nbytes
            + self.valid[row].nbytes
            + self.limit_status[row].nbytes
            + self.limit_status_valid[row].nbytes
            + self.trade_date_days[row].nbytes
        )


@dataclass(frozen=True, slots=True)
class DailyMetricsPrecompute:
    """一个 daily_metrics 发布在全部冻结决策期上的预计算(#438)。

    存储形态 v2(2026-09-14):逐期槽位(:class:`_DailyMetricsPeriodSlot`,
    下标 = 期序),分块消费完成后逐期真释放;``symbol_rows`` 值 ``None`` =
    预建时 ``ReleaseCapabilityError``(标的不在该研究发布)→ 消费期按
    #252 missing 语义报告,与逐期路径一致。被释放期复读由
    :meth:`release_period` 的契约承接:槽位置空,消费口回落逐期读取路径
    (值语义不变,多付一次 IO)。
    """

    release_id: str
    #: decision_at → 期序(冻结决策日全集;消费期按 decision_at 查期)
    period_index: dict[datetime, int]
    #: 逐期槽位;``None`` = 该期已释放(消费回落逐期路径)
    slots: list[_DailyMetricsPeriodSlot | None]
    #: symbol → 槽位行序(None = 标的不在该发布,#252 missing)
    symbol_rows: dict[str, int | None]
    #: float payload 列名(与旧矩阵 ``SymbolDailyMetricsHistory.columns`` 同序)
    columns: tuple[str, ...]

    def release_period(self, decision_at: datetime) -> int:
        """释放单个决策期槽位(分块边界调用;重复/未知决策期为 no-op)。"""
        index = self.period_index.get(decision_at)
        if index is None or index >= len(self.slots):
            return 0
        if self.slots[index] is None:
            return 0
        self.slots[index] = None
        return len(self.symbol_rows)


class ResumeInputStub(NamedTuple):
    """resume 前缀的轻量装载结果(#470 后半场)。

    :meth:`FrozenInputLoader.load_resume_stub` 的产物 —— 只含 ``#314``
    种子校验(``resume_from``)与账本重放(组合管线
    ``_pipeline_state_from_resume``)消费的五个字段,不含 features /
    candidates / signals / price_series / covariance 与周期价格特征。
    消费审计(全仓 grep):这五个字段是

    * ``business_date`` / ``decision_at`` —— 种子时序与输入-决策错位校验;

    * ``lot_info`` —— 逐成交重放的乘数(``AssetLotInfo.multiplier``);

    * ``prices`` —— 决策前盯市的价格高水位(只对重放账本中
      ``quantity > 0`` 的标的取值);

    * ``execution_prices`` —— 成交后盯市的价格高水位(``.get(symbol, 0.0)``)。

    装载域可经 ``symbols`` 收窄到前缀成交/持仓涉及的标的(逐标的 PIT 读取
    语义与全量装载一致);域外标的不会被任何消费点读取,缺失即
    fail-closed(重放抛错 → 拒绝种子 → 全量重算),不静默。
    """

    business_date: date
    decision_at: datetime
    lot_info: dict[str, AssetLotInfo]
    prices: dict[str, float]
    execution_prices: dict[str, float]


@dataclass(slots=True)
class LoadedDecisionContext:
    """单个决策时点的机械加载结果(不含信号)。

    调用方需补充 ``signals: tuple[NormalizedSignal, ...]``(信号标的必须是
    ``included_candidates`` 的子集),再构造完整 ``PortfolioDecisionInput``。
    """

    business_date: date
    decision_at: datetime
    execution_at: datetime
    candidates: tuple[UniverseCandidate, ...]
    features: tuple[FeatureValue, ...]
    prices: dict[str, float]
    execution_prices: dict[str, float]
    lot_info: dict[str, AssetLotInfo]
    input_artifact_ids: tuple[str, ...]
    included_symbols: tuple[str, ...] = field(default_factory=tuple)
    # #252:研究数据发布缺标的的容忍语义(对齐 factor_lab #212)——
    # {release_id: 缺失标的代码}(只列本次执行候选中发布不含的标的)。
    # 缺失标的的研究数据因子值为 null(不回退外部数据源),不 fail-closed。
    research_release_missing_symbols: dict[str, tuple[str, ...]] = field(
        default_factory=dict
    )
    # issue #396:决策日 / 执行日全天停牌标的(PIT 门控)。空集 = 无停牌
    # 信息(research_suspensions 未同步或未接线),消费端行为与历史一致。
    decision_suspended: frozenset[str] = field(default_factory=frozenset)
    execution_suspended: frozenset[str] = field(default_factory=frozenset)
    fee_instruments: Mapping[str, tuple[Market, InstrumentType]] = field(default_factory=dict)


type FinancialObservation = FinancialIndicator | ReleaseCapabilityError | None
type FinancialBatch = dict[tuple[str, datetime], dict[str, FinancialObservation]]


class SuspensionView:
    """停复牌记录的进程内查询视图(issue #396)。

    只收录**全天停牌**(``suspend_kind="suspension_day"``)记录:盘中停牌
    当日仍可撮合,不计入不可撮合口径;复牌记录不单独消费。查询按 PIT 门控
    (记录 ``available_at <= visible_at``;PIT=当日,09:30 上海后可见)。
    无停牌数据时传 ``None``(而非空视图),保持「信息缺失行为不变」。
    """

    def __init__(self, records: Sequence[tuple[date, str, datetime]]) -> None:
        by_day: dict[date, dict[str, datetime]] = {}
        for trade_date, symbol, available_at in records:
            by_day.setdefault(trade_date, {})[symbol] = available_at
        self._by_day = by_day

    def suspended(self, day: date, *, visible_at: datetime) -> frozenset[str]:
        """``day`` 全天停牌且在 ``visible_at`` 时点已可见的标的集。"""
        rows = self._by_day.get(day)
        if not rows:
            return frozenset()
        return frozenset(
            symbol for symbol, available_at in rows.items() if available_at <= visible_at
        )


@dataclass(slots=True)
class FrozenInputLoader:
    """从冻结产物加载组合流水线机械输入。

    本类只做「读 + 映射」,不生成信号、不下单、不修改持仓。真实策略信号引擎接入
    后,适配器工厂应:``context = await loader.load_context(manifest, decision_at)``
    → 用策略引擎基于 ``context.features`` / ``context.prices`` 生成信号 → 组装
    ``PortfolioDecisionInput``。

    issue #287:loader 实例(= 单 run 装载)内维护 close 矩阵 —— 首个决策对
    全部候选各做一次发布全区间 PIT 读取,其后逐期切片,消除「读全历史取最后
    一个 close」的 2N 次重复全文件读。矩阵只对真实 ``FrozenReleaseProvider``
    启用;其它实现(测试 stub 等)与切不了片的标的回退逐期读取。
    """

    release_provider_factory: ReleaseProviderFactory
    snapshot_provider: FeatureSnapshotProvider
    # issue #360:因子序列工件读取回调;None 或 manifest 未声明 series 时
    # 加载器走纯快照路径(历史行为不变)。
    series_provider: FactorSeriesProvider | None = None
    # issue #396:停复牌查询视图(research_suspensions,PIT 门控);None =
    # 无停牌信息,加载结果不含停牌标注,消费端行为与历史一致。
    suspension_view: SuspensionView | None = None
    # symbol → close 历史;``None`` 表示该标的不可安全切片(非单调数据),
    # 逐期回退读取。空映射 = 矩阵未启用(非真实 provider)。
    _close_histories: dict[str, SymbolCloseHistory | None] = field(
        default_factory=dict, init=False, repr=False
    )
    # 矩阵构建只尝试一次(候选集逐期不变);失败不缓存,逐期回退。
    _close_histories_built: bool = field(default=False, init=False, repr=False)
    # #438:daily_metrics 发布 → run 级预计算(release_id 键;多研究发布并存)。
    # 空映射 = 未预建(未调用 ensure / 无真实 provider),消费走逐期路径。
    _daily_precompute: dict[str, DailyMetricsPrecompute] = field(
        default_factory=dict, init=False, repr=False
    )
    # 预建只尝试一次(决策日全集冻结,候选域逐期不变)。
    _daily_precompute_built: bool = field(default=False, init=False, repr=False)
    # #450 追续:价格特征 run 级预计算(每标的一次向量化计算覆盖全部决策期)。
    _price_precompute: PriceFeaturePrecompute | None = field(
        default=None, init=False, repr=False
    )
    _price_precompute_built: bool = field(default=False, init=False, repr=False)
    # 发布和显式标的域冻结后,所有期次共用候选与执行元数据值。
    _market_metadata: tuple[
        tuple[FrozenArtifactRef, tuple[str, ...], frozenset[str] | None],
        tuple[UniverseCandidate, ...],
        dict[str, AssetLotInfo],
    ] | None = field(default=None, init=False, repr=False)
    # Run-scoped series record cache.  The projection pass and concurrent
    # decision loads must address the same immutable record even when an
    # injected provider does not memoize its own results.
    _series_records: dict[str, FactorSeriesRecordLike] = field(
        default_factory=dict, init=False, repr=False
    )
    _series_record_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock, init=False, repr=False
    )

    @property
    def close_histories(self) -> Mapping[str, SymbolCloseHistory | None]:
        """已构建的 close 矩阵(供价格序列等复用切片;未启用时为空)。"""
        return self._close_histories

    @property
    def price_feature_precompute(self) -> PriceFeaturePrecompute | None:
        """已构建的价格特征预计算(#450 追续;未启用时为 None)。"""
        return self._price_precompute

    async def _get_series_record(
        self, series_id: str
    ) -> FactorSeriesRecordLike | None:
        """Load each immutable series record at most once per loader run."""
        cached = self._series_records.get(series_id)
        if cached is not None:
            return cached
        if self.series_provider is None:
            return None
        async with self._series_record_lock:
            cached = self._series_records.get(series_id)
            if cached is not None:
                return cached
            record = await self.series_provider(series_id)
            if record is not None:
                self._series_records[series_id] = record
            return record

    def release_daily_precompute_periods(self, decision_ats: Sequence[datetime]) -> int:
        """释放已消费决策期的 daily 预计算槽位(#438 v2,分块边界调用)。

        与价格特征预计算的逐期释放(#463 下半场)同契约:每期槽位是独立
        numpy 大数组,置 ``None`` 即归还 OS;被释放期复读回落逐期读取路径
        (值语义不变)。调用方须保证传入的期次在本分块内**已全部消费完成**
        (分块 gather 返回之后),同块并发消费不会读到置空槽位。
        """
        released = 0
        for precompute in self._daily_precompute.values():
            for decision_at in decision_ats:
                if precompute.release_period(decision_at):
                    released += 1
        return released

    async def project_factor_series_dates(
        self,
        series: Sequence[FrozenArtifactRef],
        decision_dates: Sequence[date],
    ) -> None:
        """Install one run-scoped Parquet date projection, if supported.

        Legacy JSON-backed ``Mapping`` values are intentionally untouched.
        Artifact-backed values expose ``project_dates`` and therefore read
        only the frozen schedule dates before any concurrent decision loads.
        The provider is called once per series here; a provider failure keeps
        the record unprojected so a caller may retry with identical inputs.
        """
        if not series or self.series_provider is None:
            return
        dates = tuple(sorted(set(decision_dates)))
        if not dates:
            return
        for series_ref in series:
            record = await self._get_series_record(series_ref.artifact_id)
            if record is None:
                raise ValueError(f"因子序列缺失: {series_ref.artifact_id}")
            project = getattr(record.values, "project_dates", None)
            if project is not None:
                if str(getattr(record, "content_checksum", "")) != series_ref.checksum:
                    raise ValueError(
                        "因子序列校验和与冻结引用不一致,拒绝运行: "
                        f"{series_ref.artifact_id}"
                    )
                missing = sorted(set(dates).difference(record.dates))
                if missing:
                    raise ValueError(
                        "因子序列缺少冻结决策日期,拒绝运行: "
                        f"{series_ref.artifact_id} "
                        + ",".join(item.isoformat() for item in missing[:20])
                    )
                await asyncio.to_thread(project, dates)

    async def ensure_price_feature_precompute(
        self,
        manifest: ResearchRunManifest,
        decision_ats: Sequence[datetime],
        *,
        progress: PrecomputeProgressReporter | None = None,
        cancel_probe: PrecomputeCancelProbe | None = None,
        process_pool: PriceFeatureProcessPool | None = None,
    ) -> None:
        """一次性预建全部决策期的价格特征(幂等;#450 追续)。

        与 :meth:`ensure_close_histories` 同类:分块前单一顺序点预建,每标的
        一次向量化计算覆盖全部决策期(逐期矩阵切片也要 5000 次 per-symbol
        Python 循环 + 快照 checksum,全市场 ≈ 30s/期)。矩阵未构建时先复用
        :meth:`ensure_close_histories`(预计算以矩阵为底座);评估域与矩阵
        同口径(#299/#380)。非真实 provider / 非 D1 发布不预建(逐期路径
        行为不变)。``cancel_probe`` 语义同 close/daily 预建(#450 追续)。
        issue #464:``process_pool`` 分发主批计算(单线程批处理在全市场 x
        全历史实测 ~17 分钟,池分发 ≈ worker_count 倍);``progress`` 此前
        未接通,该段零进度帧使 job phase 冻结在 daily 段最后一帧。
        """
        if self._price_precompute_built or not decision_ats:
            return
        from finboard_shared.types import BarPeriod

        release_ref = self._bars_release_ref(manifest)
        if (
            self.release_provider_factory(release_ref.artifact_id).release.period
            is not BarPeriod.D1
        ):
            self._price_precompute_built = True
            return
        await self.ensure_close_histories(
            manifest,
            progress=progress,
            cancel_probe=cancel_probe,
        )
        if not self._close_histories:
            self._price_precompute_built = True
            return
        self._price_precompute_built = True
        provider = self.release_provider_factory(release_ref.artifact_id)
        candidates, _ = self._market_inputs(manifest, release_ref, provider)
        symbols = tuple(item.symbol for item in candidates)
        if not symbols:
            self._price_precompute_built = True
            return
        self._price_precompute = await build_price_feature_precompute(
            histories=self._close_histories,
            provider=self.release_provider_factory(release_ref.artifact_id),
            decision_ats=decision_ats,
            symbols=symbols,
            cancel_probe=cancel_probe,
            progress=progress,
            process_pool=process_pool,
        )

    def _market_inputs(
        self,
        manifest: ResearchRunManifest,
        release_ref: FrozenArtifactRef,
        provider: FrozenReleaseProvider,
    ) -> tuple[tuple[UniverseCandidate, ...], dict[str, AssetLotInfo]]:
        key = (release_ref, tuple(manifest.strategy_spec.universe.explicit_symbols),
               manifest.scoped_execution_symbols)
        cached = self._market_metadata
        if cached is None or cached[0] != key:
            candidates, lots = _build_candidates_and_lots(
                _declared_domain_instruments(manifest, provider.release.instruments)
            )
            cached = (key, candidates, lots)
            self._market_metadata = cached
        return cached[1], cached[2]

    async def prepare_financial_batch(
        self,
        manifest: ResearchRunManifest,
        decision_ats: Sequence[datetime],
        progress: PrecomputeProgressReporter | None,
    ) -> FinancialBatch:
        from finboard_data.releases import FrozenReleaseProvider, ReleaseDatasetKind

        result: FinancialBatch = {}
        if len(decision_ats) < 2:
            return result
        bar_ref = self._bars_release_ref(manifest)
        candidates, _ = self._market_inputs(manifest, bar_ref, self.release_provider_factory(bar_ref.artifact_id))
        for ref in manifest.dataset_releases:
            provider = self.release_provider_factory(ref.artifact_id)
            if isinstance(provider, FrozenReleaseProvider) and (
                provider.release.dataset_kind is ReleaseDatasetKind.FINANCIAL_INDICATORS
            ):
                periods = await _prepare_financial_observations(provider, candidates, decision_ats, progress)
                result.update(((ref.artifact_id, at), period)
                              for at, period in zip(decision_ats, periods, strict=True))
        return result

    async def load_context(
        self,
        manifest: ResearchRunManifest,
        *,
        decision_at: datetime,
        execution_at: datetime,
        financial_batch: Mapping[tuple[str, datetime], Mapping[str, FinancialObservation]] | None = None,
    ) -> LoadedDecisionContext:
        """加载单个决策时点的机械字段。

        * 按 kind 融合 manifest.dataset_releases(issue #187):bars 主发布提供
          候选池 / 价格 / 执行元数据;daily_metrics / financial_indicators 发布
          提供研究数据观测(PIT 门控),与 factor_snapshots 观测合并。
        * 按 ``decision_at`` 做 PIT 门控取决策日 close;执行价按执行假设读取
          (issue #336):timing=next_open → 执行日 bar 的 **open**,
          next_close → 执行日 bar 的 close,门控放宽到执行日日终(执行行为
          发生在执行日内,不构成未来函数);``execution_at`` 为成交时间戳
          (next_open = 09:30 / next_close = 15:00,由调用方保证在 decision_at
          之后的下一交易日)。
        * 加载 manifest.factor_snapshots 的特征观测并映射为 ``FeatureValue``。
        """
        if not manifest.dataset_releases:
            raise ValueError("manifest 必须冻结至少一个数据发布")
        if execution_at <= decision_at:
            raise ValueError("execution_at 必须晚于 decision_at")
        release_ref = self._bars_release_ref(manifest)
        provider = self.release_provider_factory(release_ref.artifact_id)
        included_candidates, lot_info_by_symbol = self._market_inputs(manifest, release_ref, provider)
        # issue #454:矩阵未预建时(直接调用 load_context 的路径),首次构建即按
        # 执行价基携带 open 平行序列——此后 close 查询先行触发构建会把 next_open
        # run 的矩阵建成 close-only,执行价只能逐标的回退全历史读取。
        await self._ensure_close_histories(
            provider,
            included_candidates,
            include_open=_wants_execution_open(manifest),
        )
        prices = await self._load_close_prices(
            provider, included_candidates, decision_at
        )
        # issue #336:执行价按执行假设读取(next_open → 执行日 open;
        # next_close → 执行日 close),PIT 门控放宽到执行日日终——此前按
        # 15:00 门控使执行日 bar(available_at = 15:30)不可见,成交价退化
        # 为决策日收盘,与 timing 声明不符。
        execution_prices = await self._load_execution_prices(
            provider,
            included_candidates,
            execution_at=execution_at,
            want_open=_wants_execution_open(manifest),
            require_session=manifest.requires_execution_session_bar,
        )
        # issue #360 双轨:声明 series 时 u_ 因子观测优先从 series.values 取
        # (按决策日索引),同因子的快照观测让位;未声明走纯快照路径。
        series_features: tuple[FeatureValue, ...] = ()
        series_covered: frozenset[str] = frozenset()
        if manifest.factor_series and self.series_provider is not None:
            series_features, series_covered = await self._load_series_features(
                manifest.factor_series, decision_at
            )
        features = await self._load_features(
            manifest.factor_snapshots, decision_at, exclude_features=series_covered
        )
        features = (*series_features, *features)
        research_features, research_missing = await self._load_research_features(
            manifest, included_candidates, decision_at, financial_batch=financial_batch,
        )
        features = (*features, *research_features)
        if research_missing:
            # #252:缺标的具名可见(对齐 factor_lab missing_in_research 语义);
            # bars 主发布缺标的仍由 _load_close_prices / 候选构建 fail-closed。
            for release_id, missing_symbols in research_missing.items():
                logger.warning(
                    "research_release_missing_symbols",
                    release_id=release_id,
                    missing_count=len(missing_symbols),
                    missing_symbols=tuple(missing_symbols[:20]),
                    decision_at=decision_at.isoformat(),
                )
        artifact_ids = _build_artifact_ids(manifest)
        # issue #396:决策日 / 执行日全天停牌标的(PIT 门控;决策日按决策
        # 时点可见,执行日按执行日日终可见——与执行价同一放宽口径)。
        decision_suspended = (
            self.suspension_view.suspended(
                decision_at.date(), visible_at=decision_at
            )
            if self.suspension_view is not None
            else frozenset()
        )
        execution_suspended = (
            self.suspension_view.suspended(
                execution_at.date(), visible_at=execution_at
            )
            if self.suspension_view is not None
            else frozenset()
        )
        from finboard_backtest.research_run.fee_schedule import STAMP_DUTY_SCHEDULE_KEY

        fee_instruments = (
            {item.code: (item.market, item.instrument_type) for item in provider.release.instruments
             if item.code in lot_info_by_symbol}
            if STAMP_DUTY_SCHEDULE_KEY in manifest.fee_config else {}
        )
        return LoadedDecisionContext(
            business_date=decision_at.date(),
            decision_at=decision_at,
            execution_at=execution_at,
            candidates=included_candidates,
            features=features,
            prices=prices,
            execution_prices=execution_prices,
            lot_info=dict(lot_info_by_symbol),
            input_artifact_ids=artifact_ids,
            included_symbols=tuple(item.symbol for item in included_candidates),
            research_release_missing_symbols=research_missing,
            decision_suspended=decision_suspended,
            execution_suspended=execution_suspended,
            fee_instruments=fee_instruments,
        )

    async def load_resume_stub(
        self,
        manifest: ResearchRunManifest,
        *,
        decision_at: datetime,
        execution_at: datetime,
        symbols: frozenset[str] | None = None,
    ) -> ResumeInputStub:
        """stub-only 装载一期 resume 前缀记录(#470 后半场)。

        与 :meth:`load_context` 同源同语义地取机械字段,但只保留 resume
        校验 / 账本重放消费的五个字段(见 :class:`ResumeInputStub`),跳过
        features / 研究观测 / price_series / 周期价格特征 / 协方差 —— 那些
        重对象在前缀期零消费,构建它们纯属把续跑的峰值与耗时抬到全量装载
        水平(实测 256 期前缀峰值 12GB+、重放 ~20 分钟)。

        取数路径(逐项与全量装载一致,逐值等价的构造性保证):

        * ``lot_info`` —— 发布 instruments 的执行元数据映射
          (:func:`_build_candidates_and_lots`,与 ``load_context`` 同函数),
          期次无关(标的时间不变量),``FrozenInputLoader`` 实例内一次构建
          后逐期复用;
        * ``prices`` / ``execution_prices`` —— close 矩阵 PIT 切片,分别按
          ``decision_at`` 与 ``execution_at``(执行假设 next_open → open,
          next_close → close);矩阵条目缺失的标的按既有回退语义走逐期对象
          读取(#287/#454)。

        ``symbols`` 非空时把装载域收窄到该标的集(调用方 = 种子成交/持仓
        涉及标的):close 矩阵因此只读这些标的的全区间历史(秒级、MB 级),
        而不是全市场矩阵;域外标的不被任何消费点读取,缺失即 fail-closed。
        矩阵预建失败 / 非真实 provider 时回退逐期读取的语义不变。
        """

        if execution_at <= decision_at:
            raise ValueError("execution_at 必须晚于 decision_at")
        release_ref = self._bars_release_ref(manifest)
        provider = self.release_provider_factory(release_ref.artifact_id)
        candidates, frozen_lots = self._market_inputs(manifest, release_ref, provider)
        lot_info = dict(frozen_lots)
        if symbols is not None:
            # 收窄只作用于价格装载域:lot_info 是逐成交乘数查询,同样只被
            # ``symbols`` 内的标的消费(fail-closed:缺键 → 重放抛错 →
            # 拒绝种子 → 全量重算,不静默)。
            candidates = tuple(
                item for item in candidates if item.symbol in symbols
            )
            lot_info = {
                symbol: info for symbol, info in lot_info.items() if symbol in symbols
            }
        want_open = _wants_execution_open(manifest)
        await self._ensure_close_histories(
            provider, candidates, include_open=want_open
        )
        prices = await self._load_close_prices(provider, candidates, decision_at)
        execution_prices = await self._load_execution_prices(
            provider, candidates, execution_at=execution_at, want_open=want_open,
            require_session=manifest.requires_execution_session_bar,
        )
        return ResumeInputStub(
            business_date=decision_at.date(),
            decision_at=decision_at,
            lot_info=lot_info,
            prices=prices,
            execution_prices=execution_prices,
        )

    async def ensure_close_histories(
        self,
        manifest: ResearchRunManifest,
        *,
        process_pool: PriceFeatureProcessPool | None = None,
        progress: PrecomputeProgressReporter | None = None,
        cancel_probe: PrecomputeCancelProbe | None = None,
    ) -> None:
        """一次性预建 close 矩阵(幂等;issue #288 分块并行加载的前置步骤)。

        矩阵是 loader 实例上的惰性进程内缓存(#287):``build_decision_load_
        contexts`` 改分块并行后,若仍由首个 ``load_context`` 惰性首建,同分块的
        其它期会看到「已开建但未完成」的空矩阵而全部回退逐期读取(结果仍等值,
        但矩阵收益清零且重复读盘)。加载前显式调用本方法把首建收敛到单一顺序
        点。非真实 provider(矩阵不启用)与已建情形零成本返回。

        issue #299:声明 ``explicit_symbols`` 时预建范围收窄到声明域
        (∩ 发布标的),不再为全发布(可能数千只)付一次性全量读取成本;
        未声明时行为不变(全发布预建)。

        issue #301:``process_pool`` 非空(已 start 的常驻池)时预建读取分发到
        进程池——worker 内完成 parquet 解码 + 列式转换,主进程只收列式数据;
        池未启动 / 启动失败 / 任务损坏一律具名降级为进程内线程路径(结果逐值
        一致),不改变池自身状态(特征路径的降级语义由 #288 自行处理)。

        issue #450:``progress`` 非空时逐标的完成按节流上报预计算进度帧
        (只写 phase 文本,数值列不动);None = 无进度上报(逐期惰性路径)。
        """
        if self._close_histories_built:
            return
        release_ref = self._bars_release_ref(manifest)
        provider = self.release_provider_factory(release_ref.artifact_id)
        included_candidates, _ = self._market_inputs(manifest, release_ref, provider)
        # issue #336:next_open 执行价基需要 open 平行序列,矩阵预建时一并
        # 读取(next_close 不付这份数据成本)。
        include_open = _wants_execution_open(manifest)
        if process_pool is not None and not process_pool.broken:
            built = await _load_close_histories_via_pool(
                process_pool,
                provider,
                included_candidates,
                include_open=include_open,
                progress=progress,
                cancel_probe=cancel_probe,
            )
            if built is not None:
                self._close_histories_built = True
                self._close_histories.update(built)
                return
        await self._ensure_close_histories(
            provider,
            included_candidates,
            include_open=include_open,
            progress=progress,
            cancel_probe=cancel_probe,
        )

    async def _ensure_close_histories(
        self,
        provider: FrozenReleaseProvider,
        candidates: Sequence[UniverseCandidate],
        *,
        include_open: bool = False,
        progress: PrecomputeProgressReporter | None = None,
        cancel_probe: PrecomputeCancelProbe | None = None,
    ) -> None:
        """构建 close 矩阵(只尝试一次;失败不缓存,逐期回退读取)。"""
        if self._close_histories_built:
            return
        self._close_histories_built = True
        self._close_histories.update(
            await _load_close_histories(
                provider,
                candidates,
                include_open=include_open,
                progress=progress,
                cancel_probe=cancel_probe,
            )
        )

    async def ensure_daily_metrics_histories(
        self,
        manifest: ResearchRunManifest,
        decision_ats: Sequence[datetime],
        *,
        progress: PrecomputeProgressReporter | None = None,
        cancel_probe: PrecomputeCancelProbe | None = None,
    ) -> None:
        """一次性预建全部 daily_metrics 发布的研究观测矩阵(幂等,#438)。

        与 :meth:`ensure_close_histories` 同类:加载前单一顺序点预建。决策日
        全集(``build_decision_load_contexts`` 在分块前已冻结)一次传入,每
        标的**一次**列式读取覆盖全部决策期——此前每 (标的 x 决策期) 独立
        ``pq.read_table`` 整文件,同一标的文件被重复读 P 期(全市场 5534 x
        75 期 ≈ 41.5 万次/run),且门控逐行 ``fromisoformat`` 持 GIL。预建后
        逐期消费查逐期槽位(:class:`_DailyMetricsPeriodSlot`,#438 v2),
        零 IO 零逐行解析,分块消费完成后逐期真释放。

        评估域与 close 矩阵同口径(#299/#380):候选池 = 发布可交易域,
        ``explicit_symbols`` 声明时收窄到声明 ∩ 发布。仅对真实列式 provider
        (``fetch_daily_metrics_columns`` getattr 探测,#371 同构)启用;stub
        与对象路径 provider 不预建,逐期路径行为不变。读取失败(除标的不在
        发布的 ``ReleaseCapabilityError`` → #252 missing 外)直接抛出,与
        逐期路径同 fail-closed。

        issue #450:``progress`` 非空时逐标的完成按节流上报预计算进度帧
        (计数跨发布累积,帧内 done/total 覆盖全部 daily_metrics 发布)。
        ``cancel_probe`` 非空时逐打点轮询取消(#450 追续,预计算段取消
        检查空白区补齐)。
        """
        if self._daily_precompute_built or not decision_ats:
            return
        self._daily_precompute_built = True
        from finboard_data.releases import ReleaseDatasetKind

        bars_ref = self._bars_release_ref(manifest)
        bars_provider = self.release_provider_factory(bars_ref.artifact_id)
        candidates, _ = self._market_inputs(manifest, bars_ref, bars_provider)
        ordered = sorted(decision_ats)
        daily_releases = [
            release_ref
            for release_ref in manifest.dataset_releases
            if self.release_provider_factory(
                release_ref.artifact_id
            ).release.dataset_kind
            is ReleaseDatasetKind.DAILY_METRICS
        ]
        # 进度计数跨发布累积(#450):帧内 done/total 覆盖本 ensure 全部
        # 标的 x 发布,不随发布切换回退。
        tick = _make_precompute_ticker(
            progress,
            "daily",
            len(candidates) * len(daily_releases),
            cancel_probe,
        )
        for release_ref in daily_releases:
            provider = self.release_provider_factory(release_ref.artifact_id)
            if getattr(provider, "fetch_daily_metrics_columns", None) is None:
                continue
            self._daily_precompute[release_ref.artifact_id] = (
                await _build_daily_metrics_precompute(
                    provider,
                    candidates,
                    ordered,
                    release_ref.artifact_id,
                    tick=tick,
                )
            )

    async def _load_execution_prices(
        self,
        provider: FrozenReleaseProvider,
        candidates: Sequence[UniverseCandidate],
        *,
        execution_at: datetime,
        want_open: bool,
        require_session: bool = False,
    ) -> dict[str, float]:
        """按执行假设读取各标的的执行价(issue #336)。

        * ``want_open``(timing=next_open)—— 执行日 bar 的 **open**;
        * 否则(timing=next_close)—— 执行日 bar 的 **close**;
        * PIT 门控 as_of 放宽到执行日**日终**:执行行为本身发生在执行日内,
          读取执行日 bar 不构成未来函数(决策输入的 PIT 门控仍在
          ``decision_at``,与本读取无关)。此前实现按 15:00 门控,执行日 bar
          (available_at = 15:30)不可见,成交价退化为**决策日收盘**。

        回退纪律(issue #454):矩阵**无法回答**该标的时才回退逐期对象路径
        读取——(1)矩阵条目缺失 / 不可切片;(2)请求 open 而矩阵未携带
        opens(close-only 矩阵)。矩阵已携带对应序列却返回 ``None`` 是对
        「``read_as_of`` 无可见 bar」(未上市 / 数据缺口)的**权威回答**:
        对象路径在同一门控下必然同样为空(#439 切片等值),不再回退读盘——
        r11 实测全市场发布下未上市标的每期 ~600 只 x 75 期 ≈ 4.65 万次
        全文件回退读 / 2.13GB,即此项纯浪费。``require_session`` 要求执行日
        bar,旧清单在执行日无 bar 时仍取最后可见价格。
        """
        read_as_of = _end_of_day(execution_at)
        await self._ensure_close_histories(provider, candidates, include_open=want_open)
        prices: dict[str, float] = {}
        fallback: list[UniverseCandidate] = []
        for candidate in candidates:
            history = self._close_histories.get(candidate.symbol)
            if history is None:
                fallback.append(candidate)
                continue
            values = history.opens if want_open else history.closes
            if values is None:
                # close-only 矩阵遇到 open 请求 → 该标的回退对象路径读取。
                fallback.append(candidate)
                continue
            index = history.visible_index(read_as_of, same_session=require_session)
            if index >= 0:
                prices[candidate.symbol] = float(values[index])
            # else:矩阵对「无可见 bar」的权威 None,不回退(issue #454)。
        if fallback:
            logger.debug(
                "frozen_loader.execution_price_fallback",
                release_id=provider.release.release_id,
                read_as_of=read_as_of.isoformat(),
                fallback_count=len(fallback),
            )
            prices.update(
                await _load_execution_prices_from_bars(
                    provider, fallback, read_as_of, want_open=want_open,
                    require_session=require_session,
                )
            )
        return prices

    async def _load_close_prices(
        self,
        provider: FrozenReleaseProvider,
        candidates: Sequence[UniverseCandidate],
        as_of: datetime,
    ) -> dict[str, float]:
        """PIT 门控读取各标的在 ``as_of`` 时点可见的最新 close 价(issue #287)。

        close 矩阵可用时直接前缀切片(与逐期 PIT 过滤读取逐值等价,不再读盘);
        矩阵未覆盖 / 不可切片的标的回退 :func:`_load_close_prices` 逐期读取。
        """
        await self._ensure_close_histories(provider, candidates)
        prices: dict[str, float] = {}
        fallback: list[UniverseCandidate] = []
        for candidate in candidates:
            history = self._close_histories.get(candidate.symbol)
            if history is None:
                fallback.append(candidate)
                continue
            value = history.close_at(as_of)
            if value is not None:
                prices[candidate.symbol] = value
        if fallback:
            prices.update(await _load_close_prices(provider, fallback, as_of))
        return prices

    async def decision_history_coverage(
        self,
        provider: FrozenReleaseProvider,
        candidates: Sequence[UniverseCandidate],
        decision_at: datetime,
        sessions: Sequence[date],
    ) -> dict[str, float]:
        """近 60 个已到交易日内,按上市日起算的 PIT 日线覆盖率。"""
        days = tuple(day for day in sessions if day <= decision_at.date())[-60:]
        if not days:
            return {}
        dates = np.asarray([day.toordinal() - _EPOCH_ORDINAL for day in days])
        listed = {item.code: item.list_date for item in provider.release.instruments}
        semaphore = asyncio.Semaphore(_LOAD_CONCURRENCY)

        async def coverage(candidate: UniverseCandidate) -> float:
            first = listed.get(candidate.symbol) or days[0]
            expected = dates[np.searchsorted(dates, first.toordinal() - _EPOCH_ORDINAL):]
            if not expected.size:
                return 0.0
            history = self._close_histories.get(candidate.symbol)
            if history is not None:
                end = history.visible_index(decision_at) + 1
                start = int(np.searchsorted(history.date_days, expected[0]))
                observed = history.date_days[start:end]
            else:
                from finboard_shared.models import Symbol

                async with semaphore:
                    bars = await provider.fetch_point_in_time_bars(
                        Symbol(code=candidate.symbol, market=_market_from_value(candidate.market)),
                        provider.release.period, max(first, days[0]), days[-1],
                        decision_at=decision_at, adjust=provider.release.adjustment,
                    )
                observed = np.asarray([
                    item.bar.timestamp.date().toordinal() - _EPOCH_ORDINAL for item in bars
                ])
            return float(np.intersect1d(expected, observed).size / expected.size)

        results = await asyncio.gather(*(coverage(candidate) for candidate in candidates))
        return dict(zip((candidate.symbol for candidate in candidates), results, strict=True))

    def _bars_release_ref(self, manifest: ResearchRunManifest) -> FrozenArtifactRef:
        """取 bars 主发布引用;缺少或存在多个时 fail-closed。"""
        from finboard_data.releases import ReleaseDatasetKind

        bars_refs = []
        for release_ref in manifest.dataset_releases:
            provider = self.release_provider_factory(release_ref.artifact_id)
            if provider.release.dataset_kind is ReleaseDatasetKind.BARS:
                bars_refs.append(release_ref)
        if len(bars_refs) != 1:
            raise ValueError(
                "联合发布必须恰好包含一个 bars 主发布(行情/候选池来源),"
                "实际: " + ",".join(ref.artifact_id for ref in manifest.dataset_releases)
            )
        return bars_refs[0]

    async def _load_research_features(
        self,
        manifest: ResearchRunManifest,
        candidates: Sequence[UniverseCandidate],
        decision_at: datetime,
        *,
        financial_batch: Mapping[tuple[str, datetime], Mapping[str, FinancialObservation]] | None = None,
    ) -> tuple[tuple[FeatureValue, ...], dict[str, tuple[str, ...]]]:
        """从研究数据发布(daily_metrics / financial_indicators)加载 PIT 观测。

        issue #187:把冻结研究数据映射为因子值(universe 过滤需要的
        ``feature_id`` 与 ``extract_factor_matrix`` 输出一致),与
        factor_snapshots 的观测共同构成决策时点的特征。

        #252:研究发布缺标的按 factor_lab(#212)容忍语义处理——该标的因子
        观测为 null 并计入返回的 missing 映射,不 fail-closed(研究发布只提供
        因子观测,候选池已落在 bars 主发布;一只缺失不应炸整条 run)。
        """
        from finboard_data.releases import ReleaseDatasetKind

        values: list[FeatureValue] = []
        missing_by_release: dict[str, tuple[str, ...]] = {}
        for release_ref in manifest.dataset_releases:
            provider = self.release_provider_factory(release_ref.artifact_id)
            kind = provider.release.dataset_kind
            if kind is ReleaseDatasetKind.DAILY_METRICS:
                metrics, missing = await _load_daily_metrics_features(
                    provider,
                    candidates,
                    decision_at,
                    release_ref.artifact_id,
                    precompute=self._daily_precompute.get(release_ref.artifact_id),
                )
                values.extend(metrics)
            elif kind is ReleaseDatasetKind.FINANCIAL_INDICATORS:
                financials, missing = await _load_financial_features(
                    provider, candidates, decision_at, release_ref.artifact_id,
                    precomputed=(financial_batch or {}).get((release_ref.artifact_id, decision_at)),
                )
                values.extend(financials)
            else:
                continue
            if missing:
                missing_by_release[release_ref.artifact_id] = missing
        return tuple(values), missing_by_release

    async def _load_features(
        self,
        snapshots: Sequence[FrozenArtifactRef],
        decision_at: datetime,
        *,
        exclude_features: Collection[str] = frozenset(),
    ) -> tuple[FeatureValue, ...]:
        """加载所有 factor_snapshot 的观测并按 ``available_at <= decision_at`` 过滤。

        ``exclude_features``(issue #360):被声明因子序列覆盖的因子名集合 ——
        序列路径优先,同因子的快照观测让位(避免两条路径各供一份观测)。
        """
        values: list[FeatureValue] = []
        for snapshot_ref in snapshots:
            snapshot = await self.snapshot_provider(snapshot_ref.artifact_id)
            if snapshot is None:
                continue
            for obs in snapshot.observations:
                if obs.available_at > decision_at:
                    continue
                if obs.feature_name in exclude_features:
                    continue
                values.append(
                    FeatureValue(
                        symbol=obs.symbol,
                        feature_id=obs.feature_name,
                        value=float(obs.value),
                        source_artifact_ids=(snapshot_ref.artifact_id,),
                        available_at=obs.available_at,
                    )
                )
        return tuple(values)

    async def _load_series_features(
        self,
        series: Sequence[FrozenArtifactRef],
        decision_at: datetime,
    ) -> tuple[tuple[FeatureValue, ...], frozenset[str]]:
        """加载因子序列工件在 ``decision_at`` 决策日的截面(issue #360)。

        返回 ``(观测, 覆盖的因子名集合)``;序列未覆盖该决策日时发具名
        warning(``research_run.factor_series_date_missing``)并跳过 —— 因子
        观测缺失沿既有 missing 语义(null / 下游 warning),不 fail-closed。
        逐序列 ``available_at = decision_at``:序列由前缀不变性审计保证
        「决策日观测只用决策日之前的数据」,该时点可见性是审计结论。

        因子名按序列 ``kind`` 派生(issue #398):``predefined_factor`` →
        ``p_<artifact>``,其余(用户因子)→ ``u_<artifact>``(语义零变化)。
        """
        from finboard_data.factor_lab import series_factor_name

        values: list[FeatureValue] = []
        covered: set[str] = set()
        for series_ref in series:
            assert self.series_provider is not None  # 调用点已判空
            record = await self._get_series_record(series_ref.artifact_id)
            if record is None:
                raise ValueError(f"因子序列缺失: {series_ref.artifact_id}")
            factor_name = series_factor_name(
                str(getattr(record, "kind", "factor")), str(record.code_artifact)
            )
            covered.add(factor_name)
            # issue #464:工件行的 values 是惰性映射(首访读盘+验签,单日
            # get 走 numpy 二分切片)——取数挪 to_thread,事件循环线程不再
            # 被同步文件 IO/首访解析阻塞(心跳/并发 job/取消探针全靠循环)。
            day_values = await asyncio.to_thread(
                record.values.get, decision_at.date().isoformat()
            )
            if day_values is None:
                logger.warning(
                    "research_run.factor_series_date_missing",
                    series_id=series_ref.artifact_id,
                    factor=factor_name,
                    decision_at=decision_at.isoformat(),
                    window=f"{record.dates[0]}~{record.dates[-1]}" if record.dates else "empty",
                )
                continue
            values.extend(
                series_feature_values(
                    record,
                    decision_at,
                    factor_name=factor_name,
                    day_values=day_values,
                )
            )
        return tuple(values), frozenset(covered)


_EPOCH_DATE = date(1970, 1, 1)
_EPOCH_ORDINAL = _EPOCH_DATE.toordinal()


def _latest_daily_metrics_row(table: pa.Table) -> dict[str, object] | None:
    """列式表中选 ``available_at`` 最大的行并物化为单个 dict(issue #371 同构)。

    与对象路径 ``sorted(records, key=available_at)[-1]`` 逐值等值:Python 排序
    稳定,available_at 并列时取原读取顺序中最后一条——available_at 整列一次
    cast 成 int64 微秒(#438,aware 即 UTC 瞬时,与旧逐行 ``fromisoformat``
    解析比较同语义)后用 numpy 定位最大值末位下标,slice 1 行物化,零逐行
    Python。后续 ``_daily_metrics_from_release_row`` 的 Decimal 强转成本只付
    选中这一行。
    """
    import pyarrow as pa

    if table.num_rows == 0:
        return None
    from finboard_data.releases import _available_at_timestamp_column

    available = _available_at_timestamp_column(table.column("available_at"))
    values = available.cast(pa.int64()).to_numpy(zero_copy_only=False)
    max_available = int(values.max())
    # sorted()[-1] 的稳定排序等值选择:并列取原读取顺序最后一条。
    index = int(values.size - 1 - np.argmax(values[::-1] == max_available))
    row: dict[str, object] = table.slice(index, 1).to_pylist()[0]
    return row


def _daily_history_from_table(
    table: pa.Table,
    *,
    decision_at_micros: np.ndarray,
    decision_day_ends: np.ndarray,
    range_start_day: int,
    release_id: str,
) -> SymbolDailyMetricsHistory:
    """对单标的已门控表做全部决策期的选行 + 紧凑列抽取(#438)。

    选行语义由 :func:`finboard_data.releases._daily_metrics_latest_visible_indices`
    保证(零逐行 Python);payload 列整列 ``to_numpy`` 后按选中行下标一次性
    聚合成 (n_periods, n_cols) 矩阵——null/无效格以掩码表达,重建行 dict 时
    还原为 None。``available_at``/``source`` 只对选中行 ``take`` 物化(P 期
    规模),原值保留使 ``record`` 的领域对象重建与旧路径逐值一致。
    """
    import pyarrow as pa

    from finboard_data.releases import (
        _DAILY_METRICS_FLOAT_PAYLOAD_FIELDS,
        _DAILY_METRICS_INT_PAYLOAD_FIELDS,
        _daily_metrics_latest_visible_indices,
    )

    selected = _daily_metrics_latest_visible_indices(
        table,
        decision_at_micros=decision_at_micros,
        decision_day_ends=decision_day_ends,
        range_start_day=range_start_day,
        release_id=release_id,
    )
    n_periods = int(decision_at_micros.shape[0])
    # -1(无可见行)占位到行 0,取值后由 valid/available_at 掩码屏蔽。
    rows = np.where(selected >= 0, selected, 0)
    columns = tuple(
        name for name in _DAILY_METRICS_FLOAT_PAYLOAD_FIELDS if name in table.column_names
    )
    values = np.zeros((n_periods, len(columns)), dtype=np.float64)
    valid = np.zeros((n_periods, len(columns)), dtype=bool)
    for j, name in enumerate(columns):
        column = table.column(name)
        null_mask = (
            column.is_null().to_numpy(zero_copy_only=False).astype(dtype=bool, copy=False)
        )
        picked = np.asarray(
            column.to_numpy(zero_copy_only=False), dtype=np.float64
        )[rows]
        keep = (selected >= 0) & ~null_mask[rows]
        values[:, j] = np.where(keep, picked, 0.0)
        valid[:, j] = keep
    limit_status = np.zeros(n_periods, dtype=np.int64)
    limit_status_valid = np.zeros(n_periods, dtype=bool)
    for name in _DAILY_METRICS_INT_PAYLOAD_FIELDS:
        if name not in table.column_names:
            continue
        column = table.column(name)
        null_mask = (
            column.is_null().to_numpy(zero_copy_only=False).astype(dtype=bool, copy=False)
        )
        limit_status = (
            column.fill_null(0).cast(pa.int64()).to_numpy(zero_copy_only=False).astype(
                dtype=np.int64, copy=False
            )[rows]
        )
        limit_status_valid = (selected >= 0) & ~null_mask[rows]
        break
    # 选中行 trade_date 恒非空(可见子集 null 已在选行期具名拒绝)。
    trade_raw = (
        _trade_day_column_for_history(table).to_numpy(zero_copy_only=False).astype(np.float64)
    )
    trade_filled = np.where(np.isnan(trade_raw), 0, trade_raw).astype(np.int32)[rows]
    available_at: list[object] = [None] * n_periods
    source: list[object] = [None] * n_periods
    selected_periods = np.flatnonzero(selected >= 0)
    if selected_periods.size:
        selected_rows = pa.array(selected[selected_periods])
        taken_available = table.column("available_at").take(selected_rows).to_pylist()
        taken_source = (
            table.column("source").take(selected_rows).to_pylist()
            if "source" in table.column_names
            else [None] * selected_periods.size
        )
        for period, value, src in zip(
            selected_periods.tolist(), taken_available, taken_source, strict=True
        ):
            available_at[period] = value
            source[period] = src
    return SymbolDailyMetricsHistory(
        columns=columns,
        values=values,
        valid=valid,
        limit_status=limit_status,
        limit_status_valid=limit_status_valid,
        trade_date_days=trade_filled,
        available_at=tuple(available_at),
        source=tuple(source),
    )


def _trade_day_column_for_history(table: pa.Table) -> pa.ChunkedArray:
    """history 抽取用 trade_date → int32 epoch 天数(null 保持 null)。"""
    import pyarrow as pa

    from finboard_data.releases import _trade_date_day_column

    return _trade_date_day_column(table.column("trade_date")).cast(pa.int32())


async def _load_daily_metrics_features(
    provider: FrozenReleaseProvider,
    candidates: Sequence[UniverseCandidate],
    decision_at: datetime,
    release_id: str,
    *,
    precompute: DailyMetricsPrecompute | None = None,
) -> tuple[list[FeatureValue], tuple[str, ...]]:
    """把 daily_metrics 发布观测映射为因子值(PIT 门控,复用 extract_factor_matrix)。

    #252:缺标的容忍语义同 :func:`_load_financial_features`。

    #438:``precompute`` 命中(run 级预建,见
    :meth:`FrozenInputLoader.ensure_daily_metrics_histories`)时直接查矩阵
    装配本期观测——零 IO 零逐行解析;未预建(直接 ``load_context`` 调用 /
    stub provider)走既有逐期路径。

    列式优先(issue #371 同构的 getattr 探测):provider 提供
    ``fetch_daily_metrics_columns``(``FrozenReleaseProvider`` 已实现,PIT/
    区间门控在 Arrow 内完成)时,只把每标的 ``available_at`` 最新的一条可见行
    物化为 dict 并复用 ``_daily_metrics_from_release_row`` 强转——对象路径会把
    「发布起点→决策日」的全部历史行逐行强转成领域对象后仅取最新一条,全市场
    发布 x 多期下 99.9% 强转被扔掉、纯 Python 单线程成为加载瓶颈。测试 stub 等
    无该属性的 provider 回退对象路径,选择语义逐值一致(稳定排序并列取原顺序
    最后一条,PIT 边界 ``available_at == decision_at`` 两路径均可见)。
    """
    from finboard_data.factors import FactorInputRecord
    from finboard_data.releases import (
        ReleaseCapabilityError,
        _daily_metrics_from_release_row,
    )
    from finboard_shared.models import Symbol

    if precompute is not None:
        period = precompute.period_index.get(decision_at)
        if period is not None and precompute.slots[period] is not None:
            assembled = _daily_metrics_features_from_precompute(
                precompute, candidates, release_id, period
            )
            if assembled is not None:
                return assembled
        # 期槽位已释放(分块消费契约)/ 期不在预建集 → 回落逐期路径,值语义
        # 不变,多付一次 IO(与 stub provider 同一读取实现)。

    semaphore = asyncio.Semaphore(_LOAD_CONCURRENCY)
    # issue #371 同构(getattr 探测,``data_mount`` 挂载写入器 hasattr 同款):
    # 列式优先,无 ``fetch_daily_metrics_columns`` 属性的 provider 回退对象路径。
    fetch_columns = getattr(provider, "fetch_daily_metrics_columns", None)

    async def _one(
        candidate: UniverseCandidate,
    ) -> tuple[FactorInputRecord | None, bool]:
        async with semaphore:
            symbol = Symbol(code=candidate.symbol, market=_market_from_value(candidate.market))
            try:
                if fetch_columns is not None:
                    row = _latest_daily_metrics_row(
                        await fetch_columns(
                            symbol,
                            start=provider.release.start_date,
                            end=decision_at.date(),
                            decision_at=decision_at,
                        )
                    )
                    latest = (
                        _daily_metrics_from_release_row(row, symbol=symbol.code)
                        if row is not None
                        else None
                    )
                else:
                    records = await provider.fetch_daily_metrics(
                        symbol,
                        start=provider.release.start_date,
                        end=decision_at.date(),
                        decision_at=decision_at,
                    )
                    if not records:
                        latest = None
                    else:
                        # 取决策时点可见的最新一条(同一 trade_date 理论上一条;排序保最新)。
                        latest = sorted(records, key=lambda item: item.available_at)[-1]
            except ReleaseCapabilityError:
                return None, True
        if latest is None:
            return None, False
        return (
            FactorInputRecord(
                symbol=candidate.symbol,
                profile=None,
                daily=latest,
                financial=None,
                industry=None,
            ),
            False,
        )

    # issue #287:逐候选并发读取(gather + 信号量);结果与异常都按候选顺序
    # 组装/抛出,与串行实现逐值一致。
    results = await asyncio.gather(
        *(_one(candidate) for candidate in candidates), return_exceptions=True
    )
    factor_rows: list[FactorInputRecord] = []
    missing: list[str] = []
    for candidate, result in zip(candidates, results, strict=True):
        if isinstance(result, BaseException):
            raise result
        record, is_missing = result
        if is_missing:
            missing.append(candidate.symbol)
        elif record is not None:
            factor_rows.append(record)
    return _daily_feature_values(factor_rows, missing, release_id)


def _daily_metrics_features_from_precompute(
    precompute: DailyMetricsPrecompute,
    candidates: Sequence[UniverseCandidate],
    release_id: str,
    period: int,
) -> tuple[list[FeatureValue], tuple[str, ...]] | None:
    """查预计算槽位装配单期 daily_metrics 观测(#438;与逐期路径逐值等值)。

    候选顺序组装(与逐期路径一致):``symbol_rows`` 值 ``None`` = 预建期
    ``ReleaseCapabilityError``(标的不在该研究发布)→ #252 missing;槽位无
    可见行 → 该标的无观测(非 missing);有行 → 槽位行按需重建领域对象
    (Decimal 强转语义与旧矩阵 ``latest_row`` 路径逐值一致)。期槽位已释放
    (分块消费契约,见 :meth:`DailyMetricsPrecompute.release_period`)返回
    ``None``,调用方回落逐期读取路径。
    """
    from finboard_data.factors import FactorInputRecord
    from finboard_data.releases import _daily_metrics_from_release_row

    slot = precompute.slots[period]
    if slot is None:
        return None
    columns = precompute.columns
    factor_rows: list[FactorInputRecord] = []
    missing: list[str] = []
    for candidate in candidates:
        row = precompute.symbol_rows.get(candidate.symbol)
        if row is None:
            missing.append(candidate.symbol)
            continue
        available = slot.available_at[row]
        if available is None:
            continue
        row_dict: dict[str, object] = {
            "available_at": available,
            "trade_date": _EPOCH_DATE
            + timedelta(days=int(slot.trade_date_days[row])),
            "source": slot.source[row],
            "limit_status": (
                int(slot.limit_status[row])
                if slot.limit_status_valid[row]
                else None
            ),
        }
        for j, name in enumerate(columns):
            row_dict[name] = (
                float(slot.values[row, j]) if slot.valid[row, j] else None
            )
        latest = _daily_metrics_from_release_row(row_dict, symbol=candidate.symbol)
        factor_rows.append(
            FactorInputRecord(
                symbol=candidate.symbol,
                profile=None,
                daily=latest,
                financial=None,
                industry=None,
            )
        )
    return _daily_feature_values(factor_rows, missing, release_id)


def _daily_feature_values(
    factor_rows: Sequence[FactorInputRecord],
    missing: Sequence[str],
    release_id: str,
) -> tuple[list[FeatureValue], tuple[str, ...]]:
    """factor 行 + missing 集合 → (FeatureValue 列表, missing 元组) 共用尾部。

    ``FactorInputRecord`` 仅作窄化引用;批构造与矩阵提取与逐期路径共用。
    """
    from finboard_data.factors import FactorInputBatch

    if not factor_rows:
        return [], tuple(missing)
    batch = FactorInputBatch(records=tuple(factor_rows), source="tushare", dataset_versions={"research_release": "frozen"})
    return _matrix_to_feature_values(batch, release_id=release_id), tuple(missing)


async def _build_daily_metrics_precompute(
    provider: FrozenReleaseProvider,
    candidates: Sequence[UniverseCandidate],
    decision_ats: Sequence[datetime],
    release_id: str,
    *,
    tick: Callable[[], Awaitable[None]] | None = None,
) -> DailyMetricsPrecompute:
    """并发预建一个 daily_metrics 发布的全部决策期槽位矩阵(#438)。

    每标的以 ``decision_at=_PIT_UNBOUNDED`` 做一次列式读取(PIT/区间门控在
    Arrow 内完成,全区间可见),选行与列抽取 numpy 化后置 ``to_thread``;
    逐候选 ``gather`` + 信号量并发,异常按候选顺序抛出(与 close 矩阵构建
    同语义)。标的不在发布(``ReleaseCapabilityError``)→ ``None``(#252
    missing),其余异常原样传播(fail-closed)。``tick`` 非空时逐标的构建
    完成后调用一次(issue #450 预计算进度打点,节流见
    :func:`_make_precompute_ticker`)。

    存储形态 v2(2026-09-14 内存归因):每标的矩阵建出后**立即散转**进
    逐期槽位(行=标的、期=槽位下标)并丢弃——per-symbol (n_periods, n_cols)
    矩阵不再常驻整条 run,单期槽位是可独立释放的 numpy 大数组,分块消费
    完成后逐期真释放(见 :meth:`DailyMetricsPrecompute.release_period`)。
    ``available_at`` / ``source`` 经 memo 去重(同一期跨标的取值高度重复,
    ~556 期 x 每期一个串对象,不再逐标的复制)。
    """
    from finboard_data.releases import ReleaseCapabilityError, _epoch_micros
    from finboard_shared.models import Symbol

    semaphore = asyncio.Semaphore(_LOAD_CONCURRENCY)
    decision_at_micros = np.array(
        [_epoch_micros(at) for at in decision_ats], dtype=np.int64
    )
    decision_day_ends = np.array(
        [at.date().toordinal() - _EPOCH_ORDINAL for at in decision_ats],
        dtype=np.int32,
    )
    range_start_day = provider.release.start_date.toordinal() - _EPOCH_ORDINAL

    n_periods = len(decision_ats)
    n_rows = len(candidates)
    symbol_rows: dict[str, int | None] = {
        candidate.symbol: row for row, candidate in enumerate(candidates)
    }
    # 槽位负载惰性分配(列数来自首个成功标的;同一发布 schema 唯一,不一致
    # fail-closed)。available_at / source 槽位与 ``None``(该期无可见行)先占位。
    slot_arrays: list[list[np.ndarray] | None] = [None] * n_periods
    slot_columns: list[tuple[str, ...]] = []
    slot_available_at: list[list[object]] = [[None] * n_rows for _ in range(n_periods)]
    slot_source: list[list[object]] = [[None] * n_rows for _ in range(n_periods)]
    value_memo: dict[object, object] = {}

    def _scatter(row: int, history: SymbolDailyMetricsHistory) -> None:
        if not slot_columns:
            n_cols = len(history.columns)
            for p in range(n_periods):
                slot_arrays[p] = [
                    np.zeros((n_rows, n_cols), dtype=np.float64),
                    np.zeros((n_rows, n_cols), dtype=np.bool_),
                    np.zeros(n_rows, dtype=np.int64),
                    np.zeros(n_rows, dtype=np.bool_),
                    np.zeros(n_rows, dtype=np.int32),
                ]
            slot_columns.append(history.columns)
        elif slot_columns[0] != history.columns:
            raise ValueError(
                "daily_metrics 预建列序不一致: "
                f"{slot_columns[0]!r} vs {history.columns!r}"
            )
        assert len(slot_available_at[0]) == n_rows  # 占位已建
        arrays = slot_arrays
        for p in range(n_periods):
            group = arrays[p]
            assert group is not None  # 上面已全量分配
            group[0][row] = history.values[p]
            group[1][row] = history.valid[p]
            group[2][row] = history.limit_status[p]
            group[3][row] = history.limit_status_valid[p]
            group[4][row] = history.trade_date_days[p]
            available = history.available_at[p]
            if available is not None:
                slot_available_at[p][row] = value_memo.setdefault(
                    available, available
                )
            source = history.source[p]
            if source is not None:
                slot_source[p][row] = value_memo.setdefault(source, source)

    async def _one(row: int, candidate: UniverseCandidate) -> None:
        async with semaphore:
            symbol = Symbol(
                code=candidate.symbol, market=_market_from_value(candidate.market)
            )
            try:
                table = await provider.fetch_daily_metrics_columns(
                    symbol,
                    start=provider.release.start_date,
                    end=provider.release.end_date,
                    decision_at=_PIT_UNBOUNDED,
                )
            except ReleaseCapabilityError:
                symbol_rows[candidate.symbol] = None
                return
            history = await asyncio.to_thread(
                _daily_history_from_table,
                table,
                decision_at_micros=decision_at_micros,
                decision_day_ends=decision_day_ends,
                range_start_day=range_start_day,
                release_id=release_id,
            )
        if history is None:
            symbol_rows[candidate.symbol] = None
            return
        _scatter(row, history)
        if tick is not None:
            await tick()

    results = await asyncio.gather(
        *(_one(row, candidate) for row, candidate in enumerate(candidates)),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, BaseException):
            raise result
    slots: list[_DailyMetricsPeriodSlot | None] = []
    for p in range(n_periods):
        group = slot_arrays[p]
        slots.append(
            None
            if group is None
            else _DailyMetricsPeriodSlot(
                values=group[0],
                valid=group[1],
                limit_status=group[2],
                limit_status_valid=group[3],
                trade_date_days=group[4],
                available_at=slot_available_at[p],
                source=slot_source[p],
            )
        )
    logger.debug(
        "frozen_loader.daily_metrics_history_built",
        release_id=release_id,
        candidates=len(candidates),
        periods=len(decision_ats),
        symbols_precomputed=sum(
            1 for value in symbol_rows.values() if value is not None
        ),
        precompute_bytes=sum(
            slot.values.nbytes
            + slot.valid.nbytes
            + slot.limit_status.nbytes
            + slot.limit_status_valid.nbytes
            + slot.trade_date_days.nbytes
            for slot in slots
            if slot is not None
        ),
    )
    return DailyMetricsPrecompute(
        release_id=release_id,
        period_index={at: index for index, at in enumerate(decision_ats)},
        slots=slots,
        symbol_rows=symbol_rows,
        columns=slot_columns[0] if slot_columns else (),
    )


async def _prepare_financial_observations(
    provider: FrozenReleaseProvider,
    candidates: Sequence[UniverseCandidate],
    decision_ats: Sequence[datetime],
    progress: PrecomputeProgressReporter | None,
) -> tuple[dict[str, FinancialObservation], ...]:
    from finboard_data.releases import ReleaseCapabilityError
    from finboard_shared.models import Symbol

    semaphore = asyncio.Semaphore(_LOAD_CONCURRENCY)
    periods: tuple[dict[str, FinancialObservation], ...] = tuple({} for _ in decision_ats)

    async def load(candidate: UniverseCandidate) -> tuple[FinancialIndicator | None, ...]:
        symbol = Symbol(code=candidate.symbol, market=_market_from_value(candidate.market))
        async with semaphore:
            return await provider.fetch_latest_financial_indicators(symbol, decision_ats=decision_ats)

    for offset in range(0, len(candidates), 256):
        chunk = candidates[offset:offset + 256]
        results = await asyncio.gather(*(load(candidate) for candidate in chunk), return_exceptions=True)
        for candidate, result in zip(chunk, results, strict=True):
            if isinstance(result, ReleaseCapabilityError):
                for period in periods:
                    period[candidate.symbol] = result
            elif isinstance(result, Exception):
                # 在原逐期路径等待到标的入选再校验,保留首个失败决策与 PIT 边界。
                continue
            elif isinstance(result, BaseException):
                raise result
            else:
                for period, observation in zip(periods, result, strict=True):
                    period[candidate.symbol] = observation
        if progress is not None:
            with contextlib.suppress(Exception):
                await progress(f"research_run:decision_load financial "
                               f"{decision_ats[0].date()} {offset + len(chunk)}/{len(candidates)}")
    return periods


async def _load_financial_features(
    provider: FrozenReleaseProvider,
    candidates: Sequence[UniverseCandidate],
    decision_at: datetime,
    release_id: str,
    *,
    precomputed: Mapping[str, FinancialObservation] | None = None,
) -> tuple[list[FeatureValue], tuple[str, ...]]:
    """把 financial_indicators 发布观测映射为因子值(PIT 门控)。

    #252:标的不在发布中时容忍(factor_lab #212 同语义)——该标的因子观测
    缺失并计入返回的 missing 元组,不回退外部数据源、不 fail-closed。
    """
    from finboard_data.factors import FactorInputBatch, FactorInputRecord
    from finboard_data.releases import FrozenReleaseProvider, ReleaseCapabilityError
    from finboard_shared.models import Symbol

    semaphore = asyncio.Semaphore(_LOAD_CONCURRENCY)

    async def _latest(symbol: Symbol) -> FinancialIndicator | None:
        if isinstance(provider, FrozenReleaseProvider):
            return await provider.fetch_latest_financial_indicator(symbol, decision_at=decision_at)
        records = await provider.fetch_financial_indicators(symbol, decision_at=decision_at)
        by_period: dict[date, FinancialIndicator] = {}
        for item in records:
            previous = by_period.get(item.report_period)
            if previous is None or item.available_at > previous.available_at:
                by_period[item.report_period] = item
        return max(by_period.values(), key=lambda item: item.available_at, default=None)

    async def _one(candidate: UniverseCandidate) -> FinancialObservation:
        async with semaphore:
            symbol = Symbol(code=candidate.symbol, market=_market_from_value(candidate.market))
            try:
                return await _latest(symbol)
            except ReleaseCapabilityError as exc:
                return exc

    # 仅为未预取的标的创建读取任务。按候选顺序消费结果与异常(#287)。
    pending = [
        candidate for candidate in candidates
        if precomputed is None or candidate.symbol not in precomputed
    ]
    results = iter(
        await asyncio.gather(*(_one(candidate) for candidate in pending), return_exceptions=True)
        if pending else ()
    )
    factor_rows: list[FactorInputRecord] = []
    missing: list[str] = []
    for candidate in candidates:
        result = (
            precomputed[candidate.symbol]
            if precomputed is not None and candidate.symbol in precomputed
            else next(results)
        )
        if isinstance(result, ReleaseCapabilityError):
            missing.append(candidate.symbol)
        elif isinstance(result, BaseException):
            raise result
        elif result is not None:
            factor_rows.append(FactorInputRecord(
                symbol=candidate.symbol,
                profile=None,
                daily=None,
                financial=result,
                industry=None,
            ))
    if not factor_rows:
        return [], tuple(missing)
    batch = FactorInputBatch(records=tuple(factor_rows), source="tushare", dataset_versions={"research_release": "frozen"})
    return _matrix_to_feature_values(batch, release_id=release_id), tuple(missing)


def _latest_available_at(batch: FactorInputBatch, symbol: str) -> datetime:
    """单标的最新观测时点(逐对查询的参照语义,#454 等值测试基线)。

    生产路径走 :func:`_matrix_to_feature_values` 的一次遍历预聚合
    (``latest_by_symbol``);本函数保留逐对查询形态供测试参照使用。
    """
    candidates = [
        _require_aware(item.available_at)
        for record in batch.records
        if record.symbol == symbol
        for item in (record.daily, record.financial)
        if item is not None
    ]
    return max(candidates)


def _matrix_to_feature_values(
    batch: FactorInputBatch,
    *,
    release_id: str,
) -> list[FeatureValue]:
    """复用因子提取矩阵,把研究数据横截面映射为 ``FeatureValue``。

    只提取 universe 过滤依赖的日频/财务因子(pb / 市值 / 换手 / ROE /
    毛利率 / 负债率 / 营收增速),与 ``extract_factor_matrix`` 输出一致,
    避免因子映射逻辑在加载器与快照构建之间漂移。

    issue #454(对象税预构建):每标的最新 ``available_at`` 只计算一次
    (旧实现逐 (因子, 标的) 重扫全部 records,O(因子数 x 标的数²) 的主进程
    纯 Python 扫描,全市场 7 因子 x 5215 标的每期 ≈ 1.9 亿次记录比较);
    ``source_artifact_ids`` 按标的共享同一元组实例,字段逐值相等。
    """
    from finboard_backtest.factors.extract import extract_factor_matrix

    matrix = extract_factor_matrix(batch)
    # symbol → 最新观测时点一次遍历预聚合(此前逐 (因子 x 标的) 全量扫描
    # records,矩阵 75k 键 x 5000 记录 = 每期数亿次比较,是加载期主导热点;
    # 映射后 O(records + 矩阵键数))。#454:source_artifact_ids 按期共享实例。
    latest_by_symbol: dict[str, datetime] = {}
    for record in batch.records:
        candidates = [
            _require_aware(item.available_at)
            for item in (record.daily, record.financial)
            if item is not None
        ]
        if not candidates:
            continue
        latest = max(candidates)
        current = latest_by_symbol.get(record.symbol)
        if current is None or latest > current:
            latest_by_symbol[record.symbol] = latest
    artifact_ids = (release_id,)
    values: list[FeatureValue] = []
    for factor_name, by_symbol in sorted(matrix.items()):
        for symbol, value in sorted(by_symbol.items()):
            available_at = latest_by_symbol.get(symbol)
            if available_at is None:
                available_at = datetime.now(UTC)
            values.append(
                FeatureValue(
                    symbol=symbol,
                    feature_id=factor_name,
                    value=float(value),
                    source_artifact_ids=artifact_ids,
                    available_at=available_at,
                )
            )
    return values


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _build_candidates_and_lots(
    instruments: Sequence[ReleasedInstrument],
) -> tuple[tuple[UniverseCandidate, ...], dict[str, AssetLotInfo]]:
    """从发布 instruments 构造候选池(全部 included)与执行元数据映射。

    issue #256:指数基准资产(``instrument_type=index``)只做基准数据
    (``benchmark_config.symbol`` 经 ``_load_benchmark_curve`` 单独读取),
    不可撮合,不进候选池与执行元数据——与静态预检
    (``static_universe_candidates``)共用 :func:`is_benchmark_only_instrument`,
    两边口径一致。
    """
    from finboard_backtest.strategy_spec.universe_precheck import (
        is_benchmark_only_instrument,
    )

    candidates: list[UniverseCandidate] = []
    lot_info: dict[str, AssetLotInfo] = {}
    skipped_benchmark: list[str] = []
    for inst in instruments:
        if not inst.ready:
            continue
        if is_benchmark_only_instrument(inst):
            skipped_benchmark.append(inst.code)
            continue
        candidates.append(
            UniverseCandidate(
                symbol=inst.code,
                included=True,
                reasons=("冻结发布标的且 ready=True",),
                asset_class=inst.asset_class.value,
                market=inst.market.value,
            )
        )
        lot_info[inst.code] = _execution_to_lot_info(inst)
    if skipped_benchmark:
        logger.debug(
            "frozen_loader.benchmark_only_skipped",
            count=len(skipped_benchmark),
            symbols=skipped_benchmark[:20],
            message="指数基准资产不进候选池(只做 benchmark 行情)",
        )
    return tuple(candidates), lot_info


def _execution_to_lot_info(instrument: ReleasedInstrument) -> AssetLotInfo:
    """``ExecutionMetadata`` → ``AssetLotInfo`` 字段映射。"""
    exec_meta = instrument.execution
    return AssetLotInfo(
        code=instrument.code,
        lot_size=int(exec_meta.lot_size),
        multiplier=float(exec_meta.multiplier),
        margin_rate=float(exec_meta.margin_rate) if exec_meta.margin_rate is not None else None,
        commission_rate=float(exec_meta.commission_rate),
        commission_min=float(exec_meta.commission_min),
        stamp_tax_rate=float(exec_meta.stamp_tax_rate),
    )


def _history_from_points(
    points: Sequence[PointInTimeBar],
) -> SymbolCloseHistory | None:
    """把发布全区间 PIT bars 转成可切片的 close 历史(#287,对象路径)。

    issue #300 后矩阵预建已走列式直出(:func:`_load_close_histories`),本函数
    保留给需要从对象序列构建历史的调用方(等值测试对照)。``available_at`` /
    bar 日期任一序列出现回退(异常数据,非递减被破坏)时返回 ``None``:前缀
    切片不再与逐期过滤等价,调用方对该标的回退逐期读取(校验在
    :meth:`SymbolCloseHistory.from_sequences` 的 int64 数组上进行,#439)。
    """
    return SymbolCloseHistory.from_sequences(
        available_at=[item.available_at for item in points],
        dates=[item.bar.timestamp.date() for item in points],
        closes=[float(item.bar.close) for item in points],
    )


async def _load_close_histories(
    provider: FrozenReleaseProvider,
    candidates: Sequence[UniverseCandidate],
    *,
    include_open: bool = False,
    progress: PrecomputeProgressReporter | None = None,
    cancel_probe: PrecomputeCancelProbe | None = None,
) -> dict[str, SymbolCloseHistory | None]:
    """并发读取各标的冻结全区间 close 历史,构建 close 矩阵(issue #287)。

    只对真实 ``FrozenReleaseProvider`` 启用:其 ``available_at`` 由发布元数据
    确定性派生(日线 = 各市场收盘规则时点),全区间一次读取 + 逐期前缀切片
    与逐期 PIT 过滤读取逐值等价。其它实现(测试 stub 等)返回空映射,调用方
    全部走逐期回退读取,行为与优化前一致。逐标的读取经 ``asyncio.gather`` +
    信号量并发化;异常按候选顺序抛出,与串行语义一致。

    issue #300:读取走列式直出(``fetch_close_history``,timestamp/close 两列
    float64 直出),不再经 Bar / Decimal 逐行对象构造;列式序列按发布 bar 顺序
    平行排列且 available_at 是业务日期的确定性函数,矩阵切片的「时间升序前缀」
    前提由构造保证(此前依赖逐点单调性检查,异常数据回退逐期读取——列式路径
    排序后该前提恒成立,回退不再有触发面,取值语义不变)。
    """
    from finboard_data.releases import FrozenReleaseProvider
    from finboard_shared.models import Symbol

    if not candidates or not isinstance(provider, FrozenReleaseProvider):
        return {}
    semaphore = asyncio.Semaphore(_LOAD_CONCURRENCY)
    tick = _make_precompute_ticker(progress, "close", len(candidates), cancel_probe)

    async def _one(candidate: UniverseCandidate) -> SymbolCloseHistory | None:
        async with semaphore:
            columns = await provider.fetch_close_history(
                Symbol(
                    code=candidate.symbol,
                    market=_market_from_value(candidate.market),
                ),
                provider.release.period,
                provider.release.start_date,
                provider.release.end_date,
                decision_at=_PIT_UNBOUNDED,
                adjust=provider.release.adjustment,
                include_open=include_open,
            )
        history = SymbolCloseHistory.from_sequences(
            available_at=columns.available_at,
            dates=columns.dates,
            closes=columns.closes,
            opens=columns.opens,
        )
        await tick()
        return history

    results = await asyncio.gather(
        *(_one(candidate) for candidate in candidates), return_exceptions=True
    )
    built: dict[str, SymbolCloseHistory | None] = {}
    for candidate, result in zip(candidates, results, strict=True):
        if isinstance(result, BaseException):
            raise result
        built[candidate.symbol] = result
    logger.debug(
        "frozen_loader.close_history_built",
        release_id=provider.release.release_id,
        candidates=len(candidates),
        sliceable=sum(1 for item in built.values() if item is not None),
    )
    return built


async def build_price_feature_snapshot_from_close_matrix(
    *,
    histories: Mapping[str, SymbolCloseHistory | None],
    provider: FrozenReleaseProvider,
    decision_at: datetime,
    code_version: str,
    symbols: Sequence[str],
    momentum_lookback: int | None = None,
    volatility_windows: tuple[int, ...] | None = None,
) -> FeatureSnapshot:
    """从 close 矩阵切片直接构建逐期价格特征快照(#450 追续)。

    逐期 ``build_price_feature_snapshot`` 在进程池对每标的整文件重读 close
    历史(全市场 x 多期 = 数十万次重复读盘),而 close 矩阵(#287/#439)已
    持有同一发布的全区间 close——特征数学(:func:`price_observations_from_
    closes`)只依赖序列尾部连续元素,尾切片与全序列计算逐位等值,直接切片
    供数即可。切片/重建在单次 ``to_thread`` 内完成(纯 numpy + 少量
    datetime,秒级);矩阵未覆盖的标的(``None`` / 缺键)回退 provider
    逐标的读取(与原路径同 PIT/边界语义);FeatureSnapshot 装配与列式路径
    共用 :func:`_assemble_price_snapshot_from_observations`(单一样本源)。
    仅支持 D1 发布(矩阵只对日线构建);``decision_at`` 需带时区。
    """
    from finboard_backtest.factor_lab import (
        DEFAULT_MOMENTUM_LOOKBACK,
        FactorAnalysisError,
        _assemble_price_snapshot_from_observations,
        _build_price_observations,
        price_observations_from_closes,
    )
    from finboard_shared.models import Symbol

    if decision_at.tzinfo is None:
        raise ValueError("decision_at 必须带时区")
    lookback = momentum_lookback if momentum_lookback is not None else DEFAULT_MOMENTUM_LOOKBACK
    windows = volatility_windows if volatility_windows is not None else (20, 60, 120)
    release = provider.release
    by_code = {item.code: item for item in release.instruments}
    scoped = [code for code in by_code if code in set(symbols)]
    tail_n = max(lookback + 1, max(windows) + 1, 61)

    async def _fallback(code: str) -> list[FeatureObservation]:
        columns = await provider.fetch_close_history(
            Symbol(code, by_code[code].market),
            release.period,
            release.start_date,
            min(decision_at.date(), release.end_date),
            decision_at=decision_at,
            adjust=release.adjustment,
        )
        return _build_price_observations(
            source=release.source,
            source_version=release.version,
            symbol=code,
            market=by_code[code].market,
            asset_class=by_code[code].asset_class,
            columns=columns,
            momentum_lookback=lookback,
            volatility_windows=windows,
        )

    def _slice_one(code: str) -> list[FeatureObservation]:
        history = histories[code]
        assert history is not None  # 调用方已按矩阵覆盖过滤
        item = by_code[code]
        index = history.visible_index(decision_at)
        if index < 0:
            return []
        lo = max(0, index + 1 - tail_n)
        closes = history.closes[lo : index + 1]
        last_date = date.fromordinal(int(history.date_days[index]) + _EPOCH_ORDINAL)
        return price_observations_from_closes(
            source=release.source,
            source_version=release.version,
            symbol=code,
            market=item.market,
            asset_class=item.asset_class,
            closes=closes,
            last_timestamp=datetime.combine(last_date, time(0, 0), tzinfo=UTC),
            last_available_at=history.available_at_at(index),
            momentum_lookback=lookback,
            volatility_windows=windows,
        )

    results: dict[str, list[FeatureObservation]] = {}
    matrix_codes = [code for code in scoped if histories.get(code) is not None]
    fallback_codes = [code for code in scoped if histories.get(code) is None]
    if matrix_codes:
        def _slice_batch() -> dict[str, list[FeatureObservation]]:
            return {code: _slice_one(code) for code in matrix_codes}

        results.update(await asyncio.to_thread(_slice_batch))
    if fallback_codes:
        semaphore = asyncio.Semaphore(_LOAD_CONCURRENCY)

        async def _one(code: str) -> tuple[str, list[FeatureObservation]]:
            async with semaphore:
                return code, await _fallback(code)

        for code, obs in await asyncio.gather(
            *(_one(code) for code in fallback_codes)
        ):
            results[code] = obs
    observations = [item for code in scoped for item in results.get(code, [])]
    if not observations:
        raise FactorAnalysisError("冻结发布在决策时点没有足够数据计算价格特征")
    return _assemble_price_snapshot_from_observations(
        release=release,
        decision_at=decision_at,
        code_version=code_version,
        observations=observations,
        momentum_lookback=lookback,
        volatility_windows=windows,
    )


@dataclass(frozen=True, slots=True)
class PeriodPriceFeatures:
    """单标的在单个决策期的价格特征集(#450 追续预计算形态)。

    ``names``/``values`` 平行且同长(names 顺序 = 特征数学的构造顺序);
    ``None`` 项表示该期无可见数据或历史不足。仅在**消费期重建**
    (:meth:`SymbolPriceFeatureHistory.period`),不再是常驻存储形态
    (2026-09-13 内存优化:全市场 x 556 期 ≈ 290 万实例常驻 ≈ 1.5GB)。
    """

    available_at: datetime
    observed_at: datetime
    names: tuple[str, ...]
    values: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class SymbolPriceFeatureHistory:
    """单标的全部决策期的价格特征**紧凑矩阵**(2026-09-13 内存优化)。

    此前每标的逐期一个 :class:`PeriodPriceFeatures` 实例(2 个 datetime +
    2 个 tuple + 若干 float 对象 ≈ 450B/个),全市场 5215 标的 x 556 期 ≈
    290 万实例常驻 ≈ 1.5GB,是 run 期内存最大头;改为每标的固定列矩阵后
    约 26KB/标的(全市场 ≈ 140MB,约 1/10),且进程池回传载荷从
    「逐期对象元组」变「小数组」(IPC 同步大幅下降)。

    语义与逐期对象形态**逐值等值**:``values``/``valid`` 的列序 = 构建期
    固定列序(``columns``,momentum → volatility_{w}d → downside_volatility,
    与旧构造顺序一致);``available_at_us`` 为该期可见 bar 的 epoch 微秒
    (0 = 无可见 bar,与可见索引 -1 对应),``observed_days`` 为该期可见
    bar 的 epoch 天数;两者在 :meth:`period` 内还原为与旧路径逐值相同的
    datetime(时区语义取构建期标的的 ``available_tz``)。
    """

    columns: tuple[str, ...]
    #: (n_periods, n_cols) float64;无效格填 0,以 ``valid`` 掩码为准
    values: np.ndarray
    #: (n_periods, n_cols) bool
    valid: np.ndarray
    #: (n_periods,) int64 epoch 微秒;0 = 该期无可见 bar
    available_at_us: np.ndarray
    #: (n_periods,) int32 epoch 天数;0 = 该期无可见 bar
    observed_days: np.ndarray
    #: 可见 bar available_at 的时区(None = naive 序列,按「即 UTC」锚定还原)
    available_tz: tzinfo | None = None

    @property
    def nbytes(self) -> int:
        return int(
            self.values.nbytes
            + self.valid.nbytes
            + self.available_at_us.nbytes
            + self.observed_days.nbytes
        )

    def period(self, index: int) -> PeriodPriceFeatures | None:
        """重建该期特征对象(与旧逐期预计算路径逐值一致)。"""
        micros = int(self.available_at_us[index])
        if micros == 0:
            return None
        mask = self.valid[index]
        if not mask.any():
            return None
        names = tuple(
            name for name, ok in zip(self.columns, mask.tolist(), strict=True) if ok
        )
        values = tuple(
            float(value)
            for value, ok in zip(self.values[index].tolist(), mask.tolist(), strict=True)
            if ok
        )
        base = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=micros)
        available_at = (
            base.replace(tzinfo=None)
            if self.available_tz is None
            else base.astimezone(self.available_tz)
        )
        observed_day = date.fromordinal(int(self.observed_days[index]) + _EPOCH_ORDINAL)
        return PeriodPriceFeatures(
            available_at=available_at,
            observed_at=datetime.combine(observed_day, time(0, 0), tzinfo=UTC),
            names=names,
            values=values,
        )


def _price_feature_columns(windows: tuple[int, ...]) -> tuple[str, ...]:
    """全部决策期可能出现的最宽特征列序(与旧构造顺序一致)。"""
    return ("momentum", *(f"volatility_{window}d" for window in windows), "downside_volatility")


@dataclass(frozen=True, slots=True)
class PriceFeaturePrecompute:
    """run 级价格特征预计算:每标的一次向量化计算覆盖全部决策期(#450 追续)。

    逐期 ``build_price_feature_snapshot`` 即使走矩阵切片,仍要 5000 次
    Python 级 per-symbol 循环 + 快照 checksum(全市场 ≈ 30s/期);预建后
    逐期消费变查表 + ``FeatureValue`` 构造。2026-09-13 内存优化后驻留为
    每标的固定列矩阵(:class:`SymbolPriceFeatureHistory`,全市场 ≈ 140MB),
    消费期按需重建当期的 :class:`PeriodPriceFeatures`。
    """

    release_id: str
    decision_ats: tuple[datetime, ...]
    by_symbol: dict[str, SymbolPriceFeatureHistory | None]
    symbols: tuple[str, ...]
    #: 已释放决策期序号(issue #463 下半场语义保持):被释放期复读返回 None
    #: (消费口回落快照重算路径)。紧凑矩阵下释放不再影响内存量级,仅保留
    #: 契约。
    _released: set[int] = field(default_factory=set, repr=False)

    @property
    def nbytes(self) -> int:
        """常驻数组负载字节数(容量规划 / 测试断言用)。"""
        return sum(
            item.nbytes for item in self.by_symbol.values() if item is not None
        )

    def feature_values(
        self, decision_at: datetime, release_id: str
    ) -> tuple[FeatureValue, ...] | None:
        """取该决策期的全部价格特征 ``FeatureValue``(无该期返回 None)。"""
        try:
            index = self.decision_ats.index(decision_at)
        except ValueError:
            return None
        if index in self._released:
            return None
        from finboard_backtest.research_run.contracts import FeatureValue

        # 来源元组全期共享(2026-09-13 内存事故):全市场 x 556 期 ≈ 千万级
        # FeatureValue,逐实例各造一个 (release_id,) 元组白付 ~60B/个。
        src = (release_id,)
        out: list[FeatureValue] = []
        for code in self.symbols:
            history = self.by_symbol.get(code)
            if history is None:
                continue
            item = history.period(index)
            if item is None:
                continue
            for name, value in zip(item.names, item.values, strict=True):
                out.append(
                    FeatureValue(
                        symbol=code,
                        feature_id=name,
                        value=value,
                        source_artifact_ids=src,
                        available_at=item.available_at,
                    )
                )
        return tuple(out)

    def release_period(self, decision_at: datetime) -> int:
        """标记单个决策期已消费(issue #463 下半场契约保持)。

        紧凑矩阵下每期槽位 ≈ 26KB/标的,释放不再影响内存量级;该方法保留
        原契约:重复释放 / 未知决策期为 no-op(计数 0),被释放期复读由
        :meth:`feature_values` 返回 None,消费口回落快照重算路径(值语义
        不变,只是多付一次计算)。
        """
        try:
            index = self.decision_ats.index(decision_at)
        except ValueError:
            return 0
        if index in self._released:
            return 0
        self._released.add(index)
        return len(self.symbols)


def _price_feature_history_for_symbol(
    history: SymbolCloseHistory,
    decision_epochs: np.ndarray,
    decision_ordinals: np.ndarray,
    *,
    lookback: int,
    windows: tuple[int, ...],
    tail_n: int,
) -> SymbolPriceFeatureHistory:
    """单标的向量化计算全部决策期的价格特征,写入紧凑矩阵(#450 追续)。

    与 :func:`price_observations_from_closes` 逐值等值:可见索引是同一
    双键 searchsorted;returns 在全序列上只算一次,各期窗口是它的连续
    切片(元素与尾切片逐一相同,np.std 逐位等值)。2026-09-13 内存优化:
    逐期小对象改为固定列矩阵(见 :class:`SymbolPriceFeatureHistory`)。
    """
    columns = _price_feature_columns(windows)
    column_of = {name: index for index, name in enumerate(columns)}
    n_periods = int(decision_epochs.size)
    values = np.zeros((n_periods, len(columns)), dtype=np.float64)
    valid = np.zeros((n_periods, len(columns)), dtype=bool)
    available_at_us = np.zeros(n_periods, dtype=np.int64)
    observed_days = np.zeros(n_periods, dtype=np.int32)
    n = int(history.available_at_us.size)
    idx = np.minimum(
        np.searchsorted(history.available_at_us, decision_epochs, side="right"),
        np.searchsorted(history.date_days, decision_ordinals, side="right"),
    ).astype(np.int64) - 1
    closes = history.closes
    returns = np.diff(closes) / closes[:-1] if n >= 2 else np.empty(0)
    visible = idx >= 0
    n_returns = np.minimum(idx, tail_n - 1)
    eligible = visible & (n_returns >= lookback)
    if eligible.any():
        ip = idx[eligible]
        col = column_of["momentum"]
        values[eligible, col] = closes[ip] / closes[ip - lookback] - 1.0
        valid[eligible, col] = True

    for window in windows:
        eligible = visible & (n_returns >= window)
        if not eligible.any():
            continue
        col = column_of[f"volatility_{window}d"]
        # 每行仍是同一段连续收益序列。沿末轴归约保留逐期的浮点运算顺序。
        recent = np.lib.stride_tricks.sliding_window_view(returns, window)[idx[eligible] - window]
        values[eligible, col] = np.std(recent, axis=-1, ddof=1)
        valid[eligible, col] = True

    downside_rows = np.flatnonzero(visible & (n_returns >= 10))
    col = column_of["downside_volatility"]
    if downside_rows.size < 8:
        for row in downside_rows:
            end = int(idx[row])
            start = end - min(60, int(n_returns[row]))
            recent = returns[start:end]
            downside = recent[recent < 0]
            if downside.size >= 3:
                values[row, col] = np.std(downside, ddof=1)
                valid[row, col] = True
    else:
        ends = idx[downside_rows]
        starts = ends - np.minimum(60, n_returns[downside_rows])
        negative = returns < 0
        downside_returns = returns[negative]
        prefix = np.empty(returns.size + 1, dtype=np.intp)
        prefix[0] = 0
        np.cumsum(negative, out=prefix[1:])
        starts = prefix[starts]
        counts = prefix[ends] - starts
        # 负收益保持时间顺序。仅在长度相同的窗口间批量计算。
        for count in np.unique(counts[counts >= 3]):
            eligible = counts == count
            recent = np.lib.stride_tricks.sliding_window_view(downside_returns, int(count))[starts[eligible]]
            rows = downside_rows[eligible]
            values[rows, col] = np.std(recent, axis=-1, ddof=1)
            valid[rows, col] = True

    has_values = valid.any(axis=1)
    available_at_us[has_values] = history.available_at_us[idx[has_values]]
    observed_days[has_values] = history.date_days[idx[has_values]]
    return SymbolPriceFeatureHistory(
        columns=columns,
        values=values,
        valid=valid,
        available_at_us=available_at_us,
        observed_days=observed_days,
        available_tz=history.available_tz,
    )


def _empty_price_feature_history(
    n_periods: int, windows: tuple[int, ...]
) -> SymbolPriceFeatureHistory:
    """全期无可见数据的价格特征矩阵(标的历史不可得时的占位,值语义同旧
    「逐期 None 元组」)。"""
    columns = _price_feature_columns(windows)
    return SymbolPriceFeatureHistory(
        columns=columns,
        values=np.zeros((n_periods, len(columns)), dtype=np.float64),
        valid=np.zeros((n_periods, len(columns)), dtype=bool),
        available_at_us=np.zeros(n_periods, dtype=np.int64),
        observed_days=np.zeros(n_periods, dtype=np.int32),
    )


def _period_features_for_symbol(
    history: SymbolCloseHistory,
    decision_epochs: np.ndarray,
    decision_ordinals: np.ndarray,
    *,
    lookback: int,
    windows: tuple[int, ...],
    tail_n: int,
) -> tuple[PeriodPriceFeatures | None, ...]:
    """逐期对象形态(紧凑矩阵的展开视图,测试与等值对照用;#450 追续)。"""
    compact = _price_feature_history_for_symbol(
        history,
        decision_epochs,
        decision_ordinals,
        lookback=lookback,
        windows=windows,
        tail_n=tail_n,
    )
    return tuple(compact.period(index) for index in range(int(decision_epochs.size)))



@dataclass(frozen=True, slots=True)
class _PricePrecomputeTask:
    """价格特征预计算的进程池任务载荷(issue #464,字段全部可 pickle)。

    ``history`` 为冻结 close 历史的 numpy 底座(:class:`SymbolCloseHistory`,
    #439 原生数组表示使跨进程搬运 ≈ 2834 天 x 24B/标的);worker 进程内
    跑 :func:`_period_features_for_symbol`,只回逐期小结果元组。
    """

    code: str
    history: SymbolCloseHistory
    decision_epochs: np.ndarray
    decision_ordinals: np.ndarray
    lookback: int
    windows: tuple[int, ...]
    tail_n: int


def _price_precompute_process_task(
    task: _PricePrecomputeTask,
) -> tuple[str, SymbolPriceFeatureHistory]:
    """进程池 worker 入口(模块级函数,spawn 可 pickle;#464)。

    2026-09-13 内存优化:回传紧凑矩阵(小数组)而非逐期对象元组,IPC 载荷
    从 ~200KB/标的 降到 ~26KB/标的。
    """
    return (
        task.code,
        _price_feature_history_for_symbol(
            task.history,
            task.decision_epochs,
            task.decision_ordinals,
            lookback=task.lookback,
            windows=task.windows,
            tail_n=task.tail_n,
        ),
    )


async def build_price_feature_precompute(
    *,
    histories: Mapping[str, SymbolCloseHistory | None],
    provider: FrozenReleaseProvider,
    decision_ats: Sequence[datetime],
    symbols: Sequence[str],
    momentum_lookback: int | None = None,
    volatility_windows: tuple[int, ...] | None = None,
    cancel_probe: PrecomputeCancelProbe | None = None,
    progress: PrecomputeProgressReporter | None = None,
    process_pool: PriceFeatureProcessPool | None = None,
) -> PriceFeaturePrecompute:
    """run 级价格特征预计算(#450 追续):每标的一次覆盖全部决策期。

    矩阵未覆盖的标的(``None`` / 缺键)经 provider 做一次全区间列式读取
    (同 #371 门控语义)后走同一计算;产出按 ``symbols`` 顺序保留。

    主批计算优先交给常驻进程池(#464)。同长度收益窗口按行批量归约(#622),
    每行保留原窗口的采样顺序及样本标准差。池不可用或任务异常时降级进程内
    分块路径(结果逐值一致,close 矩阵预建 #301 同语义)。``progress``
    按 :func:`_make_precompute_ticker` 节流上报 ``precompute price
    k/n`` 帧——该段此前零进度帧,job phase 冻结在 daily 段最后一帧
    (5120/5215 形态)造成「卡死」观感。
    """
    from finboard_backtest.factor_lab import DEFAULT_MOMENTUM_LOOKBACK
    from finboard_shared.models import Symbol

    lookback = momentum_lookback if momentum_lookback is not None else DEFAULT_MOMENTUM_LOOKBACK
    windows = volatility_windows if volatility_windows is not None else (20, 60, 120)
    release = provider.release
    by_code = {item.code: item for item in release.instruments}
    symbol_scope = set(symbols)
    scoped = tuple(code for code in by_code if code in symbol_scope)
    ordered = sorted(decision_ats)
    epochs = np.array([_datetime_epoch_micros(at) for at in ordered], dtype=np.int64)
    ordinals = np.array(
        [at.date().toordinal() - _EPOCH_ORDINAL for at in ordered], dtype=np.int64
    )
    tail_n = max(lookback + 1, max(windows) + 1, 61)
    tick = _make_precompute_ticker(progress, "price", len(scoped), cancel_probe)

    def _from_history(history: SymbolCloseHistory) -> SymbolPriceFeatureHistory:
        return _price_feature_history_for_symbol(
            history,
            epochs,
            ordinals,
            lookback=lookback,
            windows=windows,
            tail_n=tail_n,
        )

    fallback_codes = [
        code for code in scoped if histories.get(code) is None
    ]

    async def _fallback_history(code: str) -> SymbolCloseHistory | None:
        columns = await provider.fetch_close_history(
            Symbol(code, by_code[code].market),
            release.period,
            release.start_date,
            release.end_date,
            decision_at=_PIT_UNBOUNDED,
            adjust=release.adjustment,
        )
        return SymbolCloseHistory.from_sequences(
            available_at=columns.available_at,
            dates=columns.dates,
            closes=columns.closes,
            opens=columns.opens,
        )

    batch_codes = [code for code in scoped if histories.get(code) is not None]
    by_symbol: dict[str, SymbolPriceFeatureHistory] | None = None

    if process_pool is not None and not process_pool.broken and batch_codes:
        by_symbol = await _price_precompute_with_pool(
            batch_codes,
            histories,
            process_pool,
            epochs=epochs,
            ordinals=ordinals,
            lookback=lookback,
            windows=windows,
            tail_n=tail_n,
            tick=tick,
        )
        if by_symbol is None:
            logger.warning(
                "frozen_loader.price_precompute_pool_failed",
                stage="decision_load",
                release_id=release.release_id,
                symbols=len(batch_codes),
                message="价格特征预计算池分发失败,降级进程内路径",
            )
    if by_symbol is None:
        by_symbol = await _price_precompute_inprocess(
            batch_codes,
            histories,
            _from_history,
            tick=tick,
        )

    if cancel_probe is not None:
        await cancel_probe()
    if fallback_codes:
        semaphore = asyncio.Semaphore(_LOAD_CONCURRENCY)

        async def _one(code: str) -> tuple[str, SymbolPriceFeatureHistory]:
            async with semaphore:
                history = await _fallback_history(code)
            if cancel_probe is not None:
                await cancel_probe()
            per = (
                _from_history(history)
                if history is not None
                else _empty_price_feature_history(len(ordered), windows)
            )
            return code, per

        for code, per in await asyncio.gather(
            *(_one(code) for code in fallback_codes)
        ):
            by_symbol[code] = per
    return PriceFeaturePrecompute(
        release_id=release.release_id,
        decision_ats=tuple(ordered),
        by_symbol=dict(by_symbol),
        symbols=scoped,
    )


async def _price_precompute_with_pool(
    batch_codes: Sequence[str],
    histories: Mapping[str, SymbolCloseHistory | None],
    pool: PriceFeatureProcessPool,
    *,
    epochs: np.ndarray,
    ordinals: np.ndarray,
    lookback: int,
    windows: tuple[int, ...],
    tail_n: int,
    tick: Callable[[], Awaitable[None]],
) -> dict[str, SymbolPriceFeatureHistory] | None:
    """价格特征预计算主批分发进程池(#464);失败返回 None 交进程内降级。

    每标的一个池任务(任务载荷 = 冻结 close 历史的 numpy 底座 + 决策期
    键,worker 内跑 :func:`_price_feature_history_for_symbol` 后回紧凑
    矩阵);取消/打断探针异常原样上抛(#450 追续语义),其余任务异常整体
    降级(close 矩阵预建 #301 同语义)。
    """
    if not batch_codes or pool.broken:
        return None
    try:
        executor = pool.executor
    except RuntimeError:
        return None
    loop = asyncio.get_running_loop()

    def _task_for(code: str) -> _PricePrecomputeTask:
        history = histories[code]
        assert history is not None  # batch_codes 已过滤缺矩阵标的
        return _PricePrecomputeTask(
            code=code,
            history=history,
            decision_epochs=epochs,
            decision_ordinals=ordinals,
            lookback=lookback,
            windows=windows,
            tail_n=tail_n,
        )

    tasks = [_task_for(code) for code in batch_codes]

    async def _run_one(
        task: _PricePrecomputeTask,
    ) -> tuple[str, SymbolPriceFeatureHistory]:
        result = await loop.run_in_executor(
            executor, _price_precompute_process_task, task
        )
        await tick()
        return result

    try:
        results = await asyncio.gather(
            *(_run_one(task) for task in tasks),
            return_exceptions=True,
        )
    except ResearchRunInterruptedError:
        raise
    except Exception:
        return None
    built: dict[str, SymbolPriceFeatureHistory] = {}
    for _task, result in zip(tasks, results, strict=True):
        if isinstance(result, BaseException):
            if isinstance(result, ResearchRunInterruptedError):
                raise result
            return None
        built[result[0]] = result[1]
    return built


async def _price_precompute_inprocess(
    batch_codes: Sequence[str],
    histories: Mapping[str, SymbolCloseHistory | None],
    from_history: Callable[[SymbolCloseHistory], SymbolPriceFeatureHistory],
    *,
    tick: Callable[[], Awaitable[None]],
) -> dict[str, SymbolPriceFeatureHistory]:
    """进程内分块批处理(池不可用时的降级;每块一个 to_thread,块间打点)。

    与旧单批 ``to_thread(_build_batch)`` 逐值一致;分块只为让事件循环周
    期性回到 async 侧逐标的打点(节流器自决是否上报)——此前整段一个阻
    塞调用,零帧零取消检查。
    """
    by_symbol: dict[str, SymbolPriceFeatureHistory] = {}
    chunk_size = 256
    for start in range(0, len(batch_codes), chunk_size):
        chunk = list(batch_codes[start : start + chunk_size])

        def _compute_chunk(
            codes: list[str],
        ) -> list[tuple[str, SymbolPriceFeatureHistory]]:
            out: list[tuple[str, SymbolPriceFeatureHistory]] = []
            for code in codes:
                history = histories.get(code)
                if history is None:
                    continue
                out.append((code, from_history(history)))
            return out

        for code, per in await asyncio.to_thread(_compute_chunk, chunk):
            by_symbol[code] = per
        for _ in chunk:
            await tick()
    return by_symbol


async def _load_close_histories_via_pool(
    pool: PriceFeatureProcessPool,
    provider: FrozenReleaseProvider,
    candidates: Sequence[UniverseCandidate],
    *,
    include_open: bool = False,
    progress: PrecomputeProgressReporter | None = None,
    cancel_probe: PrecomputeCancelProbe | None = None,
) -> dict[str, SymbolCloseHistory | None] | None:
    """经常驻进程池预建 close 矩阵(issue #301);不可用时返回 ``None``。

    worker 内完成 parquet 解码、PIT 门控与 ``SymbolCloseHistory`` 转换,
    主进程只收原生数组;磁盘并发由
    ``worker_count`` 个串行 worker 进程自然钳制(与 io_semaphore 同语义)。
    池未启动 / 任务损坏(BrokenProcessPool 等)/ 逐任务业务异常时记具名
    warning 并返回 ``None``,调用方降级为进程内线程路径(结果逐值一致,
    :func:`_load_close_histories`);不修改池自身状态(#288 特征路径的降级
    语义自行处理)。结果按候选顺序组装,与进程内路径逐值一致。
    """
    from finboard_backtest.factor_lab import (
        _CloseHistoryProcessTask,
        _compute_close_history_process_task,
    )
    if not candidates or pool.broken:
        return None
    try:
        executor = pool.executor
    except RuntimeError:
        return None
    loop = asyncio.get_running_loop()
    tasks = [
        _CloseHistoryProcessTask(
            code=candidate.symbol,
            start=provider.release.start_date,
            end=provider.release.end_date,
            decision_at=_PIT_UNBOUNDED,
            include_open=include_open,
        )
        for candidate in candidates
    ]
    tick = _make_precompute_ticker(progress, "close", len(candidates), cancel_probe)

    # 2026-09-14 内存(全市场全历史 run 实测:close 阶段主进程 RSS 冲到
    # 4.36GB 后才回落):此前 ``asyncio.gather`` 把全部标的的**列式肥结果**
    # (每标的 4 列 x 全历史 ≈ 0.7MB Python 对象)攒在一个 list 里,5215
    # 标的全部完成后才开始逐个转紧凑 numpy —— 全部肥载荷同时驻留 ≈ 3.5GB
    # 纯瞬时。保留有界在途(信号量) + ``as_completed`` 逐项消费,并在子进程
    # 内先转紧凑矩阵。驻留以原生数组计量。语义保持:
    # 全部任务仍会被消费(与 gather 等价,不提前打死池队列);任一任务异常
    # → 整体返回 None 降级进程内路径(记录第一个异常);打断异常优先上抛。
    inflight = asyncio.Semaphore(_CLOSE_POOL_MAX_INFLIGHT)

    async def _run_one(
        task: _CloseHistoryProcessTask,
    ) -> tuple[str, SymbolCloseHistory | None] | BaseException:
        async with inflight:
            try:
                result = await loop.run_in_executor(
                    executor, _compute_close_history_process_task, task
                )
            except BaseException as exc:  # gather(return_exceptions=True) 等价语义:异常作为结果回传,不中断其余任务
                return exc
            await tick()
            return result

    built: dict[str, SymbolCloseHistory | None] = {}
    failure: BaseException | None = None
    interrupted: ResearchRunInterruptedError | None = None
    for coro in asyncio.as_completed([_run_one(task) for task in tasks]):
        result = await coro
        if isinstance(result, BaseException):
            if isinstance(result, ResearchRunInterruptedError):
                interrupted = result
                continue
            if failure is None:
                failure = result
            continue
        code, history = result
        built[code] = history
    if interrupted is not None:
        raise interrupted
    if failure is not None:
        logger.warning(
            "frozen_loader.close_matrix_pool_failed",
            stage="decision_load",
            release_id=provider.release.release_id,
            candidates=len(candidates),
            symbol=next(
                (
                    candidate.symbol
                    for candidate in candidates
                    if candidate.symbol not in built
                ),
                None,
            ),
            error=str(failure),
            message="close 矩阵池任务异常,降级进程内路径",
        )
        return None
    logger.debug(
        "frozen_loader.close_history_built_via_pool",
        release_id=provider.release.release_id,
        candidates=len(candidates),
        worker_count=pool.worker_count,
    )
    return built


async def _load_close_prices(
    provider: FrozenReleaseProvider,
    candidates: Sequence[UniverseCandidate],
    as_of: datetime,
) -> dict[str, float]:
    """PIT 门控逐期读取各标的在 ``as_of`` 时点可见的最新 close 价(回退路径)。

    issue #287:逐 symbol 串行改 ``asyncio.gather`` + 信号量;结果按候选顺序
    组装、异常按候选顺序抛出,与串行实现逐值一致。
    """
    # 延迟导入避免顶层依赖 finboard_shared.models 的循环引用。
    from finboard_shared.models import Symbol

    semaphore = asyncio.Semaphore(_LOAD_CONCURRENCY)

    async def _one(candidate: UniverseCandidate) -> float | None:
        async with semaphore:
            bars = await provider.fetch_point_in_time_bars(
                Symbol(
                    code=candidate.symbol,
                    market=_market_from_value(candidate.market),
                ),
                provider.release.period,
                provider.release.start_date,
                as_of.date(),
                decision_at=as_of,
                adjust=provider.release.adjustment,
            )
        if not bars:
            return None
        return float(bars[-1].bar.close)

    results = await asyncio.gather(
        *(_one(candidate) for candidate in candidates), return_exceptions=True
    )
    prices: dict[str, float] = {}
    for candidate, result in zip(candidates, results, strict=True):
        if isinstance(result, BaseException):
            raise result
        if result is not None:
            prices[candidate.symbol] = result
    return prices


async def _load_execution_prices_from_bars(
    provider: FrozenReleaseProvider,
    candidates: Sequence[UniverseCandidate],
    read_as_of: datetime,
    *,
    want_open: bool,
    require_session: bool = False,
) -> dict[str, float]:
    """逐期对象路径读取执行价(issue #336;矩阵未覆盖 / 未携带 opens 的回退)。

    与 :func:`_load_close_prices` 同一 PIT 门控与并发语义,取最后可见 bar 的
    open(next_open)或 close(next_close)。要求执行日 bar 时,拒绝用历史价替代。
    """
    from finboard_shared.models import Symbol

    semaphore = asyncio.Semaphore(_LOAD_CONCURRENCY)

    async def _one(candidate: UniverseCandidate) -> float | None:
        async with semaphore:
            bars = await provider.fetch_point_in_time_bars(
                Symbol(
                    code=candidate.symbol,
                    market=_market_from_value(candidate.market),
                ),
                provider.release.period,
                read_as_of.date() if require_session else provider.release.start_date,
                read_as_of.date(),
                decision_at=read_as_of,
                adjust=provider.release.adjustment,
            )
        if not bars:
            return None
        last = bars[-1].bar
        if require_session and last.timestamp.date() != read_as_of.date():
            return None
        return float(last.open if want_open else last.close)

    results = await asyncio.gather(
        *(_one(candidate) for candidate in candidates), return_exceptions=True
    )
    prices: dict[str, float] = {}
    for candidate, result in zip(candidates, results, strict=True):
        if isinstance(result, BaseException):
            raise result
        if result is not None:
            prices[candidate.symbol] = result
    return prices


def _market_from_value(value: str) -> Market:
    """接受发布 market 值或标的代码;代码后缀仅供缺少 manifest 时兜底。"""
    from finboard_shared.types import Market

    try:
        return Market(value)
    except ValueError:
        # 兜底:A 股代码默认 A_SHARE,其它按 value 小写启发式映射。
        lowered = value.lower()
        if "a_share" in lowered or lowered.endswith((".sh", ".sz", ".bj")):
            return Market.A_SHARE
        if "future" in lowered or lowered.endswith(
            (".cffex", ".shfe", ".dce", ".czce", ".ine", ".gfex")
        ):
            return Market.FUTURE
        return Market.A_SHARE


def series_feature_values(
    record: FactorSeriesRecordLike,
    decision_at: datetime,
    *,
    factor_name: str,
    day_values: Mapping[str, float | None] | None = None,
) -> tuple[FeatureValue, ...]:
    """把序列在 ``decision_at`` 决策日的截面映射为 ``FeatureValue``(#360)。

    与快照路径(``_load_features``)喂同一 ``extract_factor_matrix`` 消费的
    ``FeatureValue`` 形态;``available_at = decision_at`` 由前缀不变性审计
    背书(序列构建即审计,决策日观测只用决策日之前的数据)。调用方负责
    判定决策日已被序列覆盖(缺失日发具名 warning 后跳过)。
    ``day_values``(#464):调用方已经 ``record.values.get`` 过的截面 ——
    传入则免二次查表(工件行惰性映射的单日切片不必重复做);缺省保持
    旧自取行为。
    """
    if day_values is None:
        day_values = record.values.get(decision_at.date().isoformat())
    if day_values is None:
        return ()
    # issue #454:source_artifact_ids / available_at 全截面共享实例(等值压缩)。
    artifact_ids = (record.series_id,)
    return tuple(
        FeatureValue(
            symbol=symbol,
            feature_id=factor_name,
            value=None if value is None else float(value),
            source_artifact_ids=artifact_ids,
            available_at=decision_at,
        )
        for symbol, value in sorted(day_values.items())
    )


def _build_artifact_ids(manifest: ResearchRunManifest) -> tuple[str, ...]:
    """收集 manifest 冻结的所有 artifact_id(release + snapshot + series)。"""
    ids: list[str] = [ref.artifact_id for ref in manifest.dataset_releases]
    ids.extend(ref.artifact_id for ref in manifest.factor_snapshots)
    ids.extend(ref.artifact_id for ref in manifest.factor_series)
    # 去重保序(PortfolioDecisionInput 要求 input_artifact_ids 唯一)。
    seen: set[str] = set()
    unique: list[str] = []
    for artifact_id in ids:
        if artifact_id not in seen:
            seen.add(artifact_id)
            unique.append(artifact_id)
    return tuple(unique)


__all__ = [
    "DailyMetricsPrecompute",
    "FactorSeriesProvider",
    "FeatureSnapshotProvider",
    "FrozenInputLoader",
    "LoadedDecisionContext",
    "ReleaseProviderFactory",
    "SuspensionView",
    "SymbolCloseHistory",
    "SymbolDailyMetricsHistory",
    "series_feature_values",
]
