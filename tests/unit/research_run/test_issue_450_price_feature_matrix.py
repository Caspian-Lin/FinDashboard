"""issue #450 追续:逐期价格特征从 close 矩阵切片直接计算。

逐期 ``build_price_feature_snapshot`` 在进程池对每标的整文件重读 close
历史(全市场 x 多期 = 数十万次重复读盘),是矩阵化之后加载期的主导成本。
矩阵路径(:func:`build_price_feature_snapshot_from_close_matrix`)直接切片
内存 close 矩阵——特征数学只依赖序列尾部连续元素,本文件锁定:矩阵路径
与 provider 列式路径的快照观测逐值等值、矩阵缺标的回退、尾切片等值、
available_at 重建精确性。纯离线研究域,不连 broker 不下单。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest

from finboard_backtest.factor_lab import (
    build_price_feature_snapshot,
    price_observations_from_closes,
)
from finboard_backtest.research_run.contracts import UniverseCandidate
from finboard_backtest.research_run.frozen_loader import (
    SymbolCloseHistory,
    _datetime_epoch_micros,
    _load_close_histories,
    _period_features_for_symbol,
    build_price_feature_snapshot_from_close_matrix,
)
from finboard_data.factor_lab import FeatureObservation
from finboard_data.releases import (
    DatasetReleaseSpec,
    FrozenDatasetReleaseBuilder,
    FrozenReleaseProvider,
)
from finboard_shared.models import Bar, Symbol
from finboard_shared.types import AssetClass, BarPeriod, InstrumentType, Market

_RELEASE_ID = "pf-matrix-eq-r1"
_CODES = ("600001.SH", "000002.SZ", "300750.SZ")
_START = date(2024, 1, 2)
_END = date(2024, 8, 30)


def _trade_days() -> list[date]:
    result: list[date] = []
    current = _START
    while current <= _END:
        if current.weekday() < 5:
            result.append(current)
        current += timedelta(days=1)
    return result


def _closes(code_index: int, count: int) -> list[Decimal]:
    """确定性伪随机 close(逐标的不同,保证特征值非平凡)。"""
    return [Decimal("10") + Decimal((code_index * 7 + j * 13) % 31) * Decimal("0.1") for j in range(count)]


def _stock(code: str):
    from finboard_data.releases import (
        ReleaseInstrumentSpec,
        default_execution_metadata,
    )

    return ReleaseInstrumentSpec(
        code=code,
        name=f"样本{code}",
        market=Market.A_SHARE,
        instrument_type=InstrumentType.STOCK,
        asset_class=AssetClass.EQUITY,
        available_at=datetime(2023, 1, 1, tzinfo=UTC),
        execution=default_execution_metadata(
            market=Market.A_SHARE,
            instrument_type=InstrumentType.STOCK,
        ),
        list_date=date(2020, 1, 1),
    )


async def _publish_bars_release(tmp_path: Path) -> FrozenReleaseProvider:
    """真实发布构建器冻结一份多标的 bars 发布(夹具同款)。"""
    from finboard_data.cache import ParquetCache

    days = _trade_days()
    cache = ParquetCache(tmp_path / "cache")
    for i, code in enumerate(_CODES):
        symbol = Symbol(code, Market.A_SHARE)
        closes = _closes(i, len(days))
        bars = [
            Bar(
                symbol=symbol,
                period=BarPeriod.D1,
                timestamp=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
                open=close,
                high=close,
                low=close,
                close=close,
                volume=Decimal("10000"),
                amount=Decimal("100000"),
                source="fixed_sample",
            )
            for day, close in zip(days, closes, strict=True)
        ]
        await cache.write(symbol, BarPeriod.D1, "qfq", bars)
    release_root = tmp_path / "releases"
    builder = FrozenDatasetReleaseBuilder(
        cache_dir=tmp_path / "cache",
        release_root=release_root,
    )
    spec = DatasetReleaseSpec(
        release_id=_RELEASE_ID,
        dataset_name="pf_matrix_equivalence",
        source="fixed_sample",
        version="v1",
        start_date=_START,
        end_date=_END,
        code_version="test",
        required_capabilities=("stock",),
    )
    release = await builder.publish(spec, [_stock(code) for code in _CODES])
    assert release.is_usable
    return FrozenReleaseProvider(release_root=release_root, release_id=_RELEASE_ID)


def _candidates(provider: FrozenReleaseProvider) -> list[UniverseCandidate]:
    return [
        UniverseCandidate(
            symbol=item.code,
            included=True,
            reasons=("x",),
            asset_class="stock",
            market=item.market.value,
        )
        for item in provider.release.instruments
    ]


def _observation_map(
    observations: Sequence[FeatureObservation],
) -> dict[tuple[str, str], tuple[float, datetime, datetime]]:
    return {
        (item.symbol, item.feature_name): (
            item.value,
            item.available_at,
            item.observed_at,
        )
        for item in observations
    }


@pytest.mark.asyncio
async def test_matrix_path_matches_provider_path(tmp_path: Path) -> None:
    provider = await _publish_bars_release(tmp_path)
    histories = await _load_close_histories(provider, _candidates(provider))
    assert all(item is not None for item in histories.values())
    decision_at = datetime(2024, 5, 15, 23, 0, tzinfo=UTC)

    reference = await build_price_feature_snapshot(
        provider=provider,
        decision_at=decision_at,
        code_version="c0",
        symbols=list(_CODES),
    )
    from_matrix = await build_price_feature_snapshot_from_close_matrix(
        histories=histories,
        provider=provider,
        decision_at=decision_at,
        code_version="c0",
        symbols=list(_CODES),
    )
    assert _observation_map(from_matrix.observations) == _observation_map(
        reference.observations
    )
    # checksum 含 published_at=now(),两次构建本就不同——不比 checksum,
    # 观测逐值等值才是消费契约(_period_feature_values 只读 observations)。


@pytest.mark.asyncio
async def test_matrix_missing_symbol_falls_back_to_provider(tmp_path: Path) -> None:
    provider = await _publish_bars_release(tmp_path)
    histories = await _load_close_histories(provider, _candidates(provider))
    partial = dict(histories)
    partial.pop(_CODES[0])  # 模拟矩阵未覆盖:该标的必须走 provider 回退
    decision_at = datetime(2024, 5, 15, 23, 0, tzinfo=UTC)

    reference = await build_price_feature_snapshot(
        provider=provider,
        decision_at=decision_at,
        code_version="c0",
        symbols=list(_CODES),
    )
    from_matrix = await build_price_feature_snapshot_from_close_matrix(
        histories=partial,
        provider=provider,
        decision_at=decision_at,
        code_version="c0",
        symbols=list(_CODES),
    )
    assert _observation_map(from_matrix.observations) == _observation_map(
        reference.observations
    )


def test_tail_slice_equals_full_series_math() -> None:
    """特征数学只依赖尾部连续元素:尾切片与全序列计算逐位等值。"""
    rng = np.random.default_rng(7)
    closes = 10.0 + np.cumsum(rng.standard_normal(500) * 0.1)

    def _obs(closes: np.ndarray) -> list[FeatureObservation]:
        return price_observations_from_closes(
            source="fixed_sample",
            source_version="v1",
            symbol="600001.SH",
            market=Market.A_SHARE,
            asset_class=AssetClass.EQUITY,
            closes=closes,
            last_timestamp=datetime(2024, 5, 15, tzinfo=UTC),
            last_available_at=datetime(2024, 5, 15, 7, 30, tzinfo=UTC),
            momentum_lookback=20,
            volatility_windows=(20, 60, 120),
        )

    assert _observation_map(_obs(closes)) == _observation_map(_obs(closes[-130:]))


def test_price_feature_batch_keeps_scalar_float_bits() -> None:
    epoch = date(1970, 1, 1)
    first = datetime(2023, 1, 2, 7, 30, tzinfo=UTC)
    available = tuple(first + timedelta(days=index) for index in range(440))
    closes = 10.0 + np.cumsum(np.random.default_rng(622).uniform(-0.20, 0.22, len(available)))
    history = SymbolCloseHistory.from_sequences(
        available_at=available, dates=tuple(item.date() for item in available), closes=closes,
    )
    assert history is not None
    decisions = tuple(
        first + timedelta(days=index, microseconds=-int(index % 2 == 0))
        for index in range(-5, 440, 9)
    )
    windows = (20, 60, 120)
    result = _period_features_for_symbol(
        history,
        np.array([_datetime_epoch_micros(item) for item in decisions], dtype=np.int64),
        np.array([(item.date() - epoch).days for item in decisions], dtype=np.int64),
        lookback=20, windows=windows, tail_n=121,
    )
    for decision_at, row in zip(decisions, result, strict=True):
        last = history.visible_index(decision_at)
        if last < 0:
            assert row is None
            continue
        observed_at = available[last].replace(hour=0, minute=0)
        expected = price_observations_from_closes(
            source="sample", source_version="v1", symbol="600001.SH",
            market=Market.A_SHARE, asset_class=AssetClass.EQUITY,
            closes=closes[: last + 1], last_timestamp=observed_at, last_available_at=available[last],
            momentum_lookback=20, volatility_windows=windows,
        )
        if expected:
            assert row is not None
            assert row.available_at == available[last]
            assert row.observed_at == observed_at
            assert row.names == tuple(item.feature_name for item in expected)
            assert np.asarray(row.values).tobytes() == np.asarray([item.value for item in expected]).tobytes()
        else:
            assert row is None


def test_available_at_at_roundtrip_exact() -> None:
    """epoch 微秒 + 保留时区的重建与原值逐值相等(含微秒与 +08:00)。"""
    aware = [
        datetime(2024, 5, 13, 15, 30, 0, 123456, tzinfo=timezone(timedelta(hours=8))),
        datetime(2024, 5, 14, 15, 30, 0, 999999, tzinfo=timezone(timedelta(hours=8))),
    ]
    history = SymbolCloseHistory.from_sequences(
        available_at=aware,
        dates=[item.date() for item in aware],
        closes=[1.0, 2.0],
    )
    assert history is not None
    assert history.available_at_at(0) == aware[0]
    assert history.available_at_at(1) == aware[1]
    naive = SymbolCloseHistory.from_sequences(
        available_at=[datetime(2024, 5, 13, 15, 30)],
        dates=[date(2024, 5, 13)],
        closes=[1.0],
    )
    assert naive is not None
    assert naive.available_at_at(0) == datetime(2024, 5, 13, 15, 30)
    assert naive.available_at_at(0).tzinfo is None


@pytest.mark.asyncio
async def test_precompute_cancel_probe_aborts_matrix_build(tmp_path: Path) -> None:
    """预计算打点器上的取消探针:命中即中止预建(#450 追续取消空白区)。

    此前预建段只报进度不查取消,cancel_requested 要等首个分块边界才被
    看见——全市场预建 3-5 分钟,取消延迟为分钟级。
    """
    from finboard_backtest.research_run.contracts import ResearchRunInterruptedError
    from finboard_backtest.research_run.frozen_loader import (
        _load_close_histories,
        _make_precompute_ticker,
    )

    calls: list[int] = []
    reports: list[str] = []

    async def probe() -> None:
        calls.append(1)
        raise ResearchRunInterruptedError("cancel_requested")

    async def reporter(message: str) -> None:
        reports.append(message)

    tick = _make_precompute_ticker(reporter, "close", 4, probe)
    with pytest.raises(ResearchRunInterruptedError):
        await tick()
    assert reports == []  # 取消异常先于进度上报,进度帧不再写出

    # 端到端:真实发布 + raise 探针 → _load_close_histories 中止且不产出矩阵
    provider = await _publish_bars_release(tmp_path)

    async def probe2() -> None:
        raise ResearchRunInterruptedError("cancel_requested")

    with pytest.raises(ResearchRunInterruptedError):
        await _load_close_histories(provider, _candidates(provider), cancel_probe=probe2)

    # 无探针时行为不变:矩阵正常构建
    histories = await _load_close_histories(provider, _candidates(provider))
    assert histories
    assert all(item is not None for item in histories.values())


@pytest.mark.asyncio
async def test_price_precompute_matches_snapshot_path(tmp_path: Path) -> None:
    """run 级价格特征预计算与逐期快照路径逐值等值(#450 追续)。"""
    from finboard_backtest.research_run.frozen_loader import (
        build_price_feature_precompute,
    )

    provider = await _publish_bars_release(tmp_path)
    histories = await _load_close_histories(provider, _candidates(provider))
    days = [
        datetime(2024, 4, 15, 23, 0, tzinfo=UTC),
        datetime(2024, 6, 15, 23, 0, tzinfo=UTC),
        datetime(2024, 8, 20, 23, 0, tzinfo=UTC),
    ]
    pre = await build_price_feature_precompute(
        histories=histories,
        provider=provider,
        decision_ats=days,
        symbols=list(_CODES),
    )
    assert set(pre.symbols) == set(_CODES)  # 顺序 = 发布 instruments 序(与快照路径一致)
    for day in days:
        values = pre.feature_values(day, "rel-x")
        assert values is not None
        assert values
        reference = await build_price_feature_snapshot(
            provider=provider,
            decision_at=day,
            code_version="c0",
            symbols=list(_CODES),
        )
        ref_map = {
            (item.symbol, item.feature_name): (item.value, item.available_at)
            for item in reference.observations
        }
        val_map = {
            (item.symbol, item.feature_id): (item.value, item.available_at)
            for item in values
        }
        assert val_map == ref_map, day


# --------------------------------------------------------------------- #
# issue #464:价格特征预计算进程池分发 + 进度帧
# --------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_price_precompute_pool_path_value_equal(tmp_path: Path) -> None:
    """池分发路径与进程内路径逐值等值(#464)。"""
    from finboard_backtest.factor_lab import PriceFeatureProcessPool
    from finboard_backtest.research_run.frozen_loader import (
        build_price_feature_precompute,
    )

    provider = await _publish_bars_release(tmp_path)
    histories = await _load_close_histories(provider, _candidates(provider))
    days = [
        datetime(2024, 4, 15, 23, 0, tzinfo=UTC),
        datetime(2024, 6, 15, 23, 0, tzinfo=UTC),
        datetime(2024, 8, 20, 23, 0, tzinfo=UTC),
    ]
    baseline = await build_price_feature_precompute(
        histories=histories,
        provider=provider,
        decision_ats=days,
        symbols=list(_CODES),
    )
    pool = PriceFeatureProcessPool(provider=provider, worker_count=2)
    await pool.start()
    try:
        pooled = await build_price_feature_precompute(
            histories=histories,
            provider=provider,
            decision_ats=days,
            symbols=list(_CODES),
            process_pool=pool,
        )
    finally:
        await pool.aclose()
    assert pooled.symbols == baseline.symbols
    assert pooled.by_symbol.keys() == baseline.by_symbol.keys()
    # 2026-09-13 内存优化:常驻为紧凑矩阵,逐期展开比较池路径与进程内路径
    # 的值等价(以及矩阵数组本身的一致性检查)。
    for code in baseline.symbols:
        pooled_history = pooled.by_symbol[code]
        baseline_history = baseline.by_symbol[code]
        assert pooled_history is not None
        assert baseline_history is not None
        assert pooled_history.columns == baseline_history.columns
        assert np.array_equal(pooled_history.valid, baseline_history.valid)
        assert np.array_equal(
            pooled_history.available_at_us, baseline_history.available_at_us
        )
        for index in range(len(baseline.decision_ats)):
            assert pooled_history.period(index) == baseline_history.period(index)


@pytest.mark.asyncio
async def test_price_precompute_progress_frames(tmp_path: Path) -> None:
    """进度帧接通:首帧 1/n、末帧 n/n(#464;此前该段零帧冻住 phase)。"""
    from finboard_backtest.research_run.frozen_loader import (
        build_price_feature_precompute,
    )

    provider = await _publish_bars_release(tmp_path)
    histories = await _load_close_histories(provider, _candidates(provider))
    days = [datetime(2024, 6, 15, 23, 0, tzinfo=UTC)]
    reports: list[str] = []

    async def reporter(message: str) -> None:
        reports.append(message)

    await build_price_feature_precompute(
        histories=histories,
        provider=provider,
        decision_ats=days,
        symbols=list(_CODES),
        progress=reporter,
    )
    assert reports[0] == "research_run:decision_load precompute price 1/3"
    assert reports[-1] == "research_run:decision_load precompute price 3/3"


def test_price_precompute_process_task_matches_history_fn() -> None:
    """进程池任务函数与进程内逐标的应用同一计算(逐值一致)。"""
    import numpy as np

    from finboard_backtest.research_run.frozen_loader import (
        _price_precompute_process_task,
        _PricePrecomputeTask,
    )

    rng = np.arange(120, dtype=np.float64)
    history = SymbolCloseHistory.from_sequences(
        available_at=[
            datetime(2024, 1, 2, 15, 30, tzinfo=UTC) + timedelta(days=i)
            for i in range(120)
        ],
        dates=[date(2024, 1, 2) + timedelta(days=i) for i in range(120)],
        closes=[float(v) for v in rng],
    )
    assert history is not None
    epochs = np.array([1_710_000_000_000_000 + k * 86_400_000_000 for k in range(4)], dtype=np.int64)
    ordinals = np.array(
        [(date(2024, 3, 10) + timedelta(days=k)).toordinal() - date(1970, 1, 1).toordinal()
         for k in range(4)],
        dtype=np.int64,
    )
    task = _PricePrecomputeTask(
        code="600001.SH",
        history=history,
        decision_epochs=epochs,
        decision_ordinals=ordinals,
        lookback=20,
        windows=(20, 60),
        tail_n=61,
    )
    code, compact = _price_precompute_process_task(task)
    assert code == "600001.SH"
    # 2026-09-13 内存优化:任务回传紧凑矩阵(SymbolPriceFeatureHistory),
    # 逐期展开后与进程内逐标的应用同一计算结果逐值一致。
    from finboard_backtest.research_run.frozen_loader import (
        SymbolPriceFeatureHistory,
    )

    assert isinstance(compact, SymbolPriceFeatureHistory)
    expected = _period_features_for_symbol(
        history,
        epochs,
        ordinals,
        lookback=20,
        windows=(20, 60),
        tail_n=61,
    )
    assert tuple(compact.period(index) for index in range(len(expected))) == expected


@pytest.mark.asyncio
async def test_feature_values_share_source_tuple(tmp_path: Path) -> None:
    """feature_values 的来源元组跨标的/跨期共享(2026-09-13 内存事故)。

    全市场 x 556 期 ≈ 千万级 FeatureValue,逐实例各造 (release_id,) 元组
    白付 ~60B/个;共享后同一 run 内所有实例持有同一元组对象。
    """
    from finboard_backtest.research_run.frozen_loader import (
        build_price_feature_precompute,
    )

    provider = await _publish_bars_release(tmp_path)
    histories = await _load_close_histories(provider, _candidates(provider))
    days = [
        datetime(2024, 4, 15, 23, 0, tzinfo=UTC),
        datetime(2024, 6, 15, 23, 0, tzinfo=UTC),
    ]
    pre = await build_price_feature_precompute(
        histories=histories,
        provider=provider,
        decision_ats=days,
        symbols=list(_CODES),
    )
    first = pre.feature_values(days[0], "rel-x")
    second = pre.feature_values(days[1], "rel-x")
    assert first is not None
    assert second is not None
    assert first
    assert second
    # 同期内跨标的共享同一来源元组;跨期各一个元组但等值(元组不可变,
    # 值语义不变 —— 省的是每 FV 一份,而非每期一份)。
    assert first[0].source_artifact_ids is first[-1].source_artifact_ids
    assert first[0].source_artifact_ids == second[0].source_artifact_ids
    assert first[0].source_artifact_ids == ("rel-x",)


# --------------------------------------------------------------------- #
# 2026-09-13 内存优化:价格特征预计算常驻形态紧凑矩阵化
# --------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_price_precompute_compact_residency(tmp_path: Path) -> None:
    """常驻形态为每标的固定列矩阵:每标的字节数与期数成线性(不造逐期对象)。

    旧形态每标的逐期一个 ``PeriodPriceFeatures``(2 个 datetime + 2 个 tuple
    + 若干 float 对象 ≈ 450B/期),全市场 5215 标的 x 556 期 ≈ 290 万实例
    ≈ 1.5GB(run 期内存最大头);紧凑矩阵为
    ``n_periods x (n_cols x 9B + 12B)``(556 期 x 5 列 ≈ 32KB/标的,
    全市场 ≈ 140MB)。本用例以真实构建路径断言每标的字节数上界 ——
    旧形态同规模必然超过该上界(450B x n_periods)。
    """
    from finboard_backtest.research_run.frozen_loader import (
        build_price_feature_precompute,
    )

    provider = await _publish_bars_release(tmp_path)
    histories = await _load_close_histories(provider, _candidates(provider))
    n_periods = 300
    days = [
        datetime(2024, 1, 2, 15, 0, tzinfo=UTC) + timedelta(days=index)
        for index in range(n_periods)
    ]
    precompute = await build_price_feature_precompute(
        histories=histories,
        provider=provider,
        decision_ats=days,
        symbols=list(_CODES),
    )

    symbols_with_history = [
        item for item in precompute.by_symbol.values() if item is not None
    ]
    assert len(symbols_with_history) == len(_CODES)
    per_symbol_limit = n_periods * (5 * 9 + 12) + 4096  # 5 列 x (float64 + bool) + 双索引
    for history in symbols_with_history:
        assert history.nbytes <= per_symbol_limit
        # 旧形态对照:逐期对象(按 2 个 datetime + 2 个 tuple + 4 float 保守
        # 估 400B/期)在同等期数下至少 4 倍于紧凑矩阵(真实全市场 run 实测
        # 约 1.5GB → 0.14GB,≈10 倍;本用例期数/可见期比例更低故取保守下界)。
        assert history.nbytes * 4 < n_periods * 400
    assert precompute.nbytes <= len(_CODES) * per_symbol_limit
