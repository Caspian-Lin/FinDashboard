"""指数基准数据链路端到端集成测试(issue #256)。

#184 读取端能力的运营化:打通「指数登记 → 同步 → mixed 发布 →
benchmark_return 非 null」全链路:

* ``discover_indices``(tushare index_basic 源,#394;#256 受控表收窄为基准
  资格白名单)→ ``InstrumentRepository.sync_with_diff`` + list_date 回填
  → instruments 表出现 ``instrument_type=index`` 行(断点①,登记写入者);
* 指数 + 股票 bars 进 ParquetCache → ``multi_asset_mixed`` 发布 —— manifest
  只允许一个 bars 主发布,基准行情必须与候选池同处一份发布(#184);
* research_run worker 走**真实 FrozenReleaseProvider**(非 stub)→ COMPLETED、
  ``benchmark_return`` 非 null、超额方向正确(断点②③④闭合);
* 指数不进候选池:UNIVERSE artifact 无 000300.SH(只做基准数据,不可撮合)。

依赖 PostgreSQL(``FINBOARD_TEST_DB_URL``)。不连 broker / 不下实盘单。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
import pytest_asyncio
import structlog.testing
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from finboard_backtest.background_jobs import JobExecutorRegistry
from finboard_backtest.background_jobs.executors import ResearchRunExecutor
from finboard_backtest.background_jobs.executors.research_run import (
    default_store_factory,
)
from finboard_backtest.background_jobs.worker import BackgroundWorker, WorkerConfig
from finboard_backtest.research_run import (
    FrozenArtifactRef,
    ResearchRunManifest,
    ResearchRunStatus,
    stable_checksum,
    to_json_value,
)
from finboard_backtest.research_run.contracts import manifest_from_json
from finboard_backtest.research_run.signal_engine import (
    SignalEnginePipelineAdapter,
)
from finboard_backtest.strategy_spec import (
    build_strategy_template,
    compile_registered_strategy_spec,
)
from finboard_backtest.strategy_spec.contracts import (
    FeatureGraph,
    FeatureKind,
    FeatureNode,
    FeatureOperator,
    ResearchStrategySpec,
    SignalAction,
    SignalComparator,
    SignalRule,
    SignalRules,
)
from finboard_data.cache import ParquetCache
from finboard_data.releases import ReleaseDatasetKind
from finboard_mcp.tools.data_scope import data_scope_preview
from finboard_mcp.tools.runs import queue_run
from finboard_persistence import (
    BackgroundJobRepository,
    Base,
    ResearchRunRepository,
    ResearchStrategySpecRepository,
    TradeCalRepository,
    create_async_engine,
    session_factory,
)
from finboard_persistence.models import (
    BackgroundJobModel,
    InstrumentModel,
    ResearchDatasetReleaseModel,
    ResearchRunArtifactModel,
    ResearchRunModel,
    ResearchStrategySpecModel,
    TradeCalModel,
)
from finboard_shared.background_jobs import (
    BackgroundJobStatus,
    generate_background_job_id,
)
from finboard_shared.models import Bar, Symbol
from finboard_shared.types import BarPeriod, Market
from tests.integration.test_report_export_mcp_e2e import _make_app

if TYPE_CHECKING:
    from finboard_data.tushare_provider import TushareResearchDataProvider

pytestmark = pytest.mark.asyncio

_RELEASE_ID = "mixed-index-r256"
_STOCKS = ("600001.SH", "600002.SH", "600003.SH")
_BENCHMARK = "000300.SH"
_ALTERNATE_BENCHMARK = "000905.SH"
_GAPPED_BENCHMARK = "000852.SH"
_BENCHMARK_GAP = date(2024, 3, 12)
_FUTURE_BENCHMARK = "IM0.CFFEX"
_START = date(2024, 1, 1)
_END = date(2024, 4, 30)


def _run_id(idempotency_key: str) -> str:
    digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:24]
    return f"RR-{digest}"


def _trading_days() -> list[date]:
    """发布区间的真实 A 股交易日(akshare / exchange_calendars 双源一致)。"""
    from finboard_data.trading_calendar import trading_days

    return sorted(trading_days(_START, _END))


@pytest_asyncio.fixture(scope="module")
async def engine() -> AsyncIterator[AsyncEngine]:
    from tests.integration.conftest import TEST_DB_URL, ensure_test_db

    await ensure_test_db(TEST_DB_URL)
    eng = create_async_engine(TEST_DB_URL)
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> AsyncIterator[None]:
    async with engine.begin() as conn:
        await conn.execute(delete(ResearchRunArtifactModel))
        await conn.execute(delete(ResearchRunModel))
        await conn.execute(delete(BackgroundJobModel))
        await conn.execute(
            delete(ResearchDatasetReleaseModel).where(
                ResearchDatasetReleaseModel.release_id == _RELEASE_ID
            )
        )
        await conn.execute(
            delete(InstrumentModel).where(
                InstrumentModel.code.in_([
                    *_STOCKS, _BENCHMARK, _FUTURE_BENCHMARK, _ALTERNATE_BENCHMARK, _GAPPED_BENCHMARK,
                ])
            )
        )
    yield
    async with engine.begin() as conn:
        await conn.execute(delete(TradeCalModel).where(TradeCalModel.source == "index-bench-alpha9"))


# ---- 步骤①:登记(tushare index_basic → instruments 表,#394)------------------


_BASE_DATES = {
    "000001.SH": "19901219",
    "000016.SH": "20040102",
    "000300.SH": "20050408",
    "000688.SH": "20191231",
    "000905.SH": "20040102",
    "000852.SH": "20040102",
    "399001.SZ": "19910403",
    "399006.SZ": "20100531",
    "899050.BJ": "20221104",
}


class _FakeIndexBasicClient:
    """离线 index_basic:返回基准资格白名单形制的指数行(#394)。

    其余 ``TushareClient`` 成员按「未预期调用」失败(本链路只打 index_basic)。
    """

    def __init__(self) -> None:
        from finboard_data.discovery import BENCHMARK_INDEX_REGISTRY

        self.rows: list[dict[str, object]] = [
            {
                "ts_code": code,
                "name": name,
                "fullname": name,
                "publisher": "",
                "category": "",
                "market": code.rpartition(".")[2],
                "base_date": _BASE_DATES.get(code, ""),
                "list_date": "",
                "list_status": "L",
            }
            for code, name in BENCHMARK_INDEX_REGISTRY
        ]

    def index_basic(self, **kwargs: str) -> object:
        return self.rows

    def stock_basic(self, **kwargs: str) -> object:
        raise AssertionError("unexpected call")

    def daily_basic(self, **kwargs: str) -> object:
        raise AssertionError("unexpected call")

    def fina_indicator(self, **kwargs: str) -> object:
        raise AssertionError("unexpected call")

    def index_member_all(self, **kwargs: str) -> object:
        raise AssertionError("unexpected call")

    def namechange(self, **kwargs: str) -> object:
        raise AssertionError("unexpected call")

    def cb_basic(self, **kwargs: str) -> object:
        raise AssertionError("unexpected call")

    def suspend_d(self, **kwargs: str) -> object:
        raise AssertionError("unexpected call")


class NoopBudget:
    async def acquire(self) -> None:
        return None


def _offline_index_provider() -> TushareResearchDataProvider:
    """离线 index_basic provider(注入 discover_indices,#394)。"""
    from finboard_data.tushare_provider import TushareResearchDataProvider

    return TushareResearchDataProvider(
        client=_FakeIndexBasicClient(),
        now=lambda: datetime.now(UTC),
        budget=NoopBudget(),
    )


async def test_index_registration_via_sync_with_diff(engine: AsyncEngine) -> None:
    """discover_indices(tushare index_basic 源)经 sync_with_diff 写入
    instruments(issue #256 断点①,#394 登记扩大 + base_date 随登记携带)。"""
    from finboard_data.discovery import UniverseDiscovery
    from finboard_persistence import InstrumentRepository

    discovery = UniverseDiscovery()
    indices = await discovery.discover_indices(_offline_index_provider())
    dicts: list[dict[str, object]] = [
        {
            "code": ins.code,
            "name": ins.name,
            "market": ins.market.value,
            "instrument_type": ins.instrument_type.value,
            "exchange": ins.exchange,
            "listing_board": ins.listing_board.value,
        }
        for ins in indices
    ]
    async with session_factory(engine)() as session:
        result = await InstrumentRepository(session).sync_with_diff(
            dicts, as_of=date.today()
        )
        await session.commit()
    # 共享测试库可能已有历史登记行(只删 000300.SH 做隔离):本次同步零失败,
    # 终态必须覆盖全部登记表条目。
    assert result.new + result.updated >= len(indices)

    async with session_factory(engine)() as session:
        repo = InstrumentRepository(session)
        rows, _ = await repo.list_page(
            instrument_type="index", status=None, limit=100
        )
        by_code = {row.code: row for row in rows}
        assert _BENCHMARK in by_code
        row = by_code[_BENCHMARK]
        assert row.name == "沪深300"
        assert row.market == "a_share"
        assert row.instrument_type == "index"
        assert row.exchange == "SSE"
        # sync_with_diff 本身不写 list_date:登记与回填是两步(#185 语义)。
        assert row.list_date is None
        # #394:base_date 经 backfill_listing_dates 回填(只补 null)——
        # data_sync 执行器的后置步骤,消除 mixed 发布 list_date 恒缺失噪音。
        listing = await repo.backfill_listing_dates(
            {
                ins.code: (ins.list_date, None)
                for ins in indices
                if ins.list_date is not None
            }
        )
        await session.commit()
        assert listing["backfilled_list_date"] >= 1
        refreshed_rows, _ = await repo.list_page(
            instrument_type="index", status=None, limit=100
        )
        refreshed_by_code = {row.code: row for row in refreshed_rows}
        assert refreshed_by_code[_BENCHMARK].list_date == date(2005, 4, 8)


# ---- 步骤②③④:缓存 → mixed 发布 → research_run benchmark_return --------------


def _price_only_spec() -> ResearchStrategySpec:
    """价格因子专用 multi_factor 规格(多期免快照,基准收益来自同发布指数)。"""
    spec = build_strategy_template(
        "multi_factor",
        strategy_id="index_bench_r256",
        dataset_release_ids=(_RELEASE_ID,),
    )
    nodes = (
        FeatureNode(
            node_id="momentum",
            label="动量",
            kind=FeatureKind.FACTOR,
            operator=FeatureOperator.IDENTITY,
            source="momentum",
        ),
        FeatureNode(
            node_id="volatility",
            label="波动率",
            kind=FeatureKind.FACTOR,
            operator=FeatureOperator.IDENTITY,
            source="volatility_20d",
        ),
        FeatureNode(
            node_id="composite",
            label="复合得分",
            kind=FeatureKind.COMPOSITE,
            operator=FeatureOperator.WEIGHTED_SUM,
            inputs=("momentum", "volatility"),
            weights=(0.6, 0.4),
        ),
    )
    return spec.model_copy(
        update={
            # 测试样本 instruments 无 list_date,关掉上市天数过滤。
            "universe": spec.universe.model_copy(update={"min_listing_days": 0}),
            "feature_graph": FeatureGraph(nodes=nodes, outputs=("composite",)),
            "signal_rules": SignalRules(
                rules=(
                    SignalRule(
                        rule_id="top_score_buy",
                        feature_id="composite",
                        comparator=SignalComparator.RANK_TOP,
                        threshold=0.5,
                        action=SignalAction.BUY,
                        rationale="复合得分前 50% 纳入目标仓位。",
                    ),
                )
            ),
        }
    )


def _manifest() -> ResearchRunManifest:
    spec = _price_only_spec()
    return ResearchRunManifest(
        run_id=_run_id("index-bench-r256"),
        idempotency_key="index-bench-r256",
        strategy_spec=spec,
        strategy_spec_checksum=stable_checksum(spec.canonical_payload()),
        dataset_releases=(
            FrozenArtifactRef(
                artifact_id=_RELEASE_ID,
                version="v1",
                checksum="a" * 64,
                capabilities=("stock", "index"),
            ),
        ),
        parameters={"decision_schedule": {"kind": "monthly"}},
        benchmark_config={"symbol": _BENCHMARK},
        # 3 只候选 RANK_TOP 0.5 只选 1 只,1/n=1.0 会撞默认 0.35 风险贡献上限
        # (数学不可行,fail-closed);测试关注基准链路,放宽到 1.0。
        portfolio_config={"overrides": {"max_risk_contribution": 1.0}},
        code_version="abcdef0123456789",
        initial_capital=Decimal("200000"),
        requested_by="index-chain-test",
    )


async def _register_instruments(engine: AsyncEngine, *, include_alternates: bool = False) -> None:
    """股票(手工清单)+ 指数(discover_indices)经 sync_with_diff 登记。"""
    from finboard_data.discovery import UniverseDiscovery
    from finboard_persistence import InstrumentRepository

    dicts: list[dict[str, object]] = [
        {
            "code": code,
            "name": f"样本{index + 1}号",  # 不得含 ST 子串(issue #213)
            "market": "a_share",
            "instrument_type": "stock",
            "exchange": "SSE",
            "listing_board": "sse_main",
        }
        for index, code in enumerate(_STOCKS)
    ]
    benchmarks = {_BENCHMARK}
    if include_alternates:
        benchmarks.update((_ALTERNATE_BENCHMARK, _GAPPED_BENCHMARK))
    for ins in await UniverseDiscovery().discover_indices(_offline_index_provider()):
        if ins.code not in benchmarks:
            continue
        dicts.append(
            {
                "code": ins.code,
                "name": ins.name,
                "market": ins.market.value,
                "instrument_type": ins.instrument_type.value,
                "exchange": ins.exchange,
                "listing_board": ins.listing_board.value,
            }
        )
    async with session_factory(engine)() as session:
        await InstrumentRepository(session).sync_with_diff(dicts, as_of=date.today())
        if include_alternates:
            await session.execute(update(InstrumentModel).where(
                InstrumentModel.code.in_(_STOCKS),
            ).values(list_date=date(2020, 1, 1)))
        await session.commit()


async def _publish_mixed_release(
    engine: AsyncEngine, tmp_path: Path, *, include_future: bool = False,
    include_alternates: bool = False,
) -> None:
    """股票 + 指数 bars 进缓存,发布 multi_asset_mixed(单一 bars 主发布)。"""
    from finboard_data import DatasetReleaseSpec
    from finboard_persistence import ResearchDatasetReleaseService

    days = _trading_days()
    cache = ParquetCache(tmp_path / "cache")
    # 指数直线 10 → 15(+50%):基准收益方向确定。
    index_symbol = Symbol(_BENCHMARK, Market.A_SHARE)
    total = len(days) - 1
    index_bars: list[Bar] = []
    for index, day in enumerate(days):
        close = Decimal("10") + Decimal("5") * Decimal(index) / Decimal(total)
        index_bars.append(
            Bar(
                symbol=index_symbol,
                period=BarPeriod.D1,
                timestamp=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
                open=close * Decimal("0.999"),
                high=close * Decimal("1.005"),
                low=close * Decimal("0.995"),
                close=close,
                volume=Decimal("100000000"),
                amount=Decimal("0"),
                source="fixed_sample",
            )
        )
    await cache.write(index_symbol, BarPeriod.D1, "qfq", index_bars)
    codes = [*_STOCKS, _BENCHMARK]
    if include_alternates:
        alternate = Symbol(_ALTERNATE_BENCHMARK, Market.A_SHARE)
        falling_bars = []
        for bar in index_bars:
            close = Decimal("25") - bar.close
            falling_bars.append(replace(
                bar, symbol=alternate, open=close, high=close, low=close, close=close,
            ))
        gapped = Symbol(_GAPPED_BENCHMARK, Market.A_SHARE)
        await cache.write(alternate, BarPeriod.D1, "qfq", falling_bars)
        await cache.write(gapped, BarPeriod.D1, "qfq", [
            replace(bar, symbol=gapped) for bar in index_bars if bar.timestamp.date() != _BENCHMARK_GAP
        ])
        codes.extend((_ALTERNATE_BENCHMARK, _GAPPED_BENCHMARK))
    if include_future:
        from finboard_persistence import InstrumentRepository

        async with session_factory(engine)() as session:
            await InstrumentRepository(session).sync_with_diff([
                {"code": _FUTURE_BENCHMARK, "name": "中金所主连样本",
                 "market": "future", "instrument_type": "futures", "exchange": "CFFEX"},
            ], as_of=_START)
            await session.commit()
        future_symbol = Symbol(_FUTURE_BENCHMARK, Market.FUTURE)
        future_bars = [replace(bar, symbol=future_symbol) for bar in index_bars]
        await cache.write(future_symbol, BarPeriod.D1, "qfq", future_bars)
        codes.append(_FUTURE_BENCHMARK)

    # 股票:固定 seed 独立随机游走(协方差满秩,组合优化可用)。
    import numpy as np

    rng = np.random.default_rng(20240401)
    for code in _STOCKS:
        symbol = Symbol(code, Market.A_SHARE)
        price = 10.0
        bars: list[Bar] = []
        for day in days:
            price *= 1.0 + float(rng.normal(0.0008, 0.008))
            close = Decimal(str(round(price, 4)))
            bars.append(
                Bar(
                    symbol=symbol,
                    period=BarPeriod.D1,
                    timestamp=datetime.combine(day, datetime.min.time(), tzinfo=UTC),
                    open=close * Decimal("0.999"),
                    high=close * Decimal("1.005"),
                    low=close * Decimal("0.995"),
                    close=close,
                    volume=Decimal("1000000"),
                    amount=close * Decimal("1000000"),
                    source="fixed_sample",
                )
            )
        await cache.write(symbol, BarPeriod.D1, "qfq", bars)

    async with session_factory(engine)() as session:
        service = ResearchDatasetReleaseService(
            session,
            cache_dir=tmp_path / "cache",
            release_root=tmp_path / "releases",
        )
        release = await service.publish(
            DatasetReleaseSpec(
                release_id=_RELEASE_ID,
                dataset_name="mixed_index_benchmark_bars",
                source="fixed_sample",
                version="r256-integration",
                start_date=_START,
                end_date=_END,
                code_version="integration-test",
                required_capabilities=("stock", "index"),
            ),
            codes,
        )
        await session.commit()

    assert release.dataset_kind is ReleaseDatasetKind.BARS
    index_item = release.instrument(_BENCHMARK)
    assert index_item is not None
    assert index_item.ready


def _worker_factory(tmp_path: Path) -> object:
    """注入真实 FrozenReleaseProvider(读发布目录,非 stub)的适配器工厂。"""

    def factory(manifest: ResearchRunManifest) -> SignalEnginePipelineAdapter:
        from finboard_data import FrozenReleaseProvider

        def release_factory(release_id: str) -> FrozenReleaseProvider:
            return FrozenReleaseProvider(
                release_root=tmp_path / "releases",
                release_id=release_id,
            )

        async def snapshot_provider(snapshot_id: str) -> None:
            return None

        return SignalEnginePipelineAdapter(
            manifest=manifest,
            release_provider_factory=release_factory,
            snapshot_provider=snapshot_provider,
        )

    return factory


def _build_worker(engine: AsyncEngine, tmp_path: Path) -> BackgroundWorker:
    registry = JobExecutorRegistry()
    registry.register(
        "research_run",
        ResearchRunExecutor(
            session_maker=session_factory(engine),
            store_factory=default_store_factory,
            adapter_factory=_worker_factory(tmp_path),  # type: ignore[arg-type]
        ),
    )
    return BackgroundWorker(
        engine=engine,
        session_maker=session_factory(engine),
        registry=registry,
        config=WorkerConfig(
            worker_id="w-index-bench",
            poll_interval_seconds=0.05,
            max_concurrent=2,
            lease_timeout_seconds=60,
            heartbeat_interval_seconds=10.0,
        ),
    )


async def _queue_and_run(
    engine: AsyncEngine, tmp_path: Path, manifest: ResearchRunManifest | None = None,
) -> str:
    manifest = manifest or _manifest()
    async with session_factory(engine)() as session:
        repo = ResearchRunRepository(session)
        row, _ = await repo.create_or_get(
            run_id=manifest.run_id,
            idempotency_key=manifest.idempotency_key,
            replay_of_run_id=manifest.replay_of_run_id,
            strategy_id=manifest.strategy_spec.strategy_id,
            strategy_kind=manifest.strategy_kind,
            status=ResearchRunStatus.QUEUED.value,
            schema_version=manifest.schema_version,
            manifest_checksum=manifest.checksum,
            manifest=cast(dict[str, object], to_json_value(manifest)),
            requested_by=manifest.requested_by,
        )
        payload: dict[str, object] = {
            "run_id": manifest.run_id,
            "strategy_kind": manifest.strategy_kind,
        }
        checksum = hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        job_row, _ = await BackgroundJobRepository(session).create_or_get(
            job_id=generate_background_job_id(),
            idempotency_key=manifest.idempotency_key,
            kind="research_run",
            queue="research",
            status=BackgroundJobStatus.QUEUED.value,
            priority=0,
            payload=payload,
            payload_checksum=checksum,
            max_attempts=3,
            requested_by=manifest.requested_by,
        )
        row.job_id = job_row.job_id
        await repo.checkpoint()

    worker = _build_worker(engine, tmp_path)
    await worker._fill_concurrency()
    for _ in range(400):
        if not worker._inflight:
            break
        await asyncio.sleep(0.02)
    assert not worker._inflight
    return manifest.run_id


class TestIndexBenchmarkChain:
    async def test_mcp_override_freezes_and_runs_the_preflighted_benchmark(
        self, engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("FINBOARD_DATA_RELEASE_ROOT", str(tmp_path / "releases"))
        await _register_instruments(engine, include_alternates=True)
        await _publish_mixed_release(engine, tmp_path, include_alternates=True)
        spec = _price_only_spec()
        spec = spec.model_copy(update={
            "universe": spec.universe.model_copy(update={
                "ranking": None, "required_data_fields": ("price",),
                "exclude_st": False, "min_average_amount": None,
            }),
            "validation_plan": spec.validation_plan.model_copy(update={"benchmark_symbol": _BENCHMARK}),
        })
        compiled = compile_registered_strategy_spec(spec, user_factor_sources=frozenset())
        async with session_factory(engine)() as session:
            await TradeCalRepository(session).upsert_trading_days(set(_trading_days()), source="index-bench-alpha9")
            repo = ResearchStrategySpecRepository(session)
            await repo.create_draft(
                strategy_id=spec.strategy_id, schema_version=spec.schema_version, name=spec.name,
                strategy_kind=spec.strategy_kind, checksum=compiled.checksum, payload=spec.canonical_payload(),
            )
            await repo.publish(spec.strategy_id, 1, expected_version=1)
            await session.commit()

        try:
            app = _make_app(engine)
            run_ids: dict[str, str] = {}
            for benchmark in (_BENCHMARK, _ALTERNATE_BENCHMARK, _GAPPED_BENCHMARK):
                scope = {
                    "universe": {"explicit_symbols": list(_STOCKS)},
                    "decision": {"start": "2024-02-01", "end": "2024-03-29"},
                    "warmup_sessions": 20, "tail_sessions": 1,
                    "benchmarks": [benchmark], "datasets": {"required": ["bars"]},
                    "release_selection": "locked", "locked_release_ids": [_RELEASE_ID],
                }
                resolution = await data_scope_preview(app, scope=scope)
                assert resolution.data is not None, resolution.error
                assert resolution.data["blockers"] == []
                payload = {
                    "idempotency_key": f"alpha9-benchmark-{benchmark}",
                    "strategy_id": spec.strategy_id, "strategy_version": 1,
                    "dataset_release_ids": [_RELEASE_ID], "data_scope": scope,
                    "data_scope_resolution_id": resolution.data["resolution_id"],
                    "parameters": {"decision_schedule": {"kind": "monthly"}},
                    "portfolio_config": {"max_risk_contribution": 1.0},
                    "benchmark_config": {} if benchmark == _BENCHMARK else {"symbol": benchmark},
                    "code_version": "abcdef0123456789", "initial_capital": "200000",
                    "requested_by": "index-chain-test",
                }
                if benchmark == _BENCHMARK:
                    mismatch = await queue_run(app, payload={
                        **payload, "benchmark_config": {"symbol": "H00300.SH"},
                    }, preview_only=True)
                    assert mismatch.error is not None
                    assert "scope_benchmark_mismatch" in mismatch.error.message
                preview = await queue_run(app, payload=payload, preview_only=True)
                if benchmark == _GAPPED_BENCHMARK:
                    assert preview.error is not None
                    assert "benchmark_missing_bars" in preview.error.message
                    continue
                assert preview.data is not None, preview.error
                manifest = manifest_from_json(preview.data["manifest"])
                assert manifest.benchmark_config == {
                    "symbol": benchmark, "overrides": payload["benchmark_config"],
                }
                assert manifest.data_scope is not None
                frozen_scope = manifest.data_scope["scope"]
                assert isinstance(frozen_scope, dict)
                assert frozen_scope["benchmarks"] == [benchmark]
                submitted = await queue_run(app, payload={
                    **payload, "expected_manifest_checksum": preview.data["manifest_checksum"],
                })
                assert submitted.data is not None, submitted.error
                assert submitted.data["run_id"] == manifest.run_id
                run_ids[benchmark] = manifest.run_id

            worker = _build_worker(engine, tmp_path)
            await worker._fill_concurrency()
            for _ in range(400):
                if not worker._inflight:
                    break
                await asyncio.sleep(0.02)
            assert not worker._inflight
            async with session_factory(engine)() as session:
                for benchmark, run_id in run_ids.items():
                    row = await ResearchRunRepository(session).get(run_id)
                    assert row is not None
                    assert row.status == "completed", row.error_summary
                    assert row.result is not None
                    assert row.result["benchmark_symbol"] == benchmark
                    benchmark_return = Decimal(str(row.result["benchmark_return"]))
                    direction = 1 if benchmark == _BENCHMARK else -1
                    assert benchmark_return * direction > 0
        finally:
            async with session_factory(engine)() as session:
                await session.execute(delete(ResearchStrategySpecModel).where(
                    ResearchStrategySpecModel.strategy_id == spec.strategy_id,
                ))
                await session.commit()

    async def test_future_benchmark_mixed_release_replay(
        self, engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """真实混合发布经 worker 原跑/重放,期货基准不丢且不可撮合(#496)。"""
        await _register_instruments(engine)
        await _publish_mixed_release(engine, tmp_path, include_future=True)
        manifest = replace(_manifest(), benchmark_config={"symbol": _FUTURE_BENCHMARK})
        replay = replace(
            manifest, run_id=_run_id("future-bench-replay-496"),
            idempotency_key="future-bench-replay-496", replay_of_run_id=manifest.run_id,
            replay_source_status="completed",
        )
        logger = structlog.testing.CapturingLogger()
        monkeypatch.setattr("finboard_backtest.research_run.signal_engine.logger", logger)
        run_ids = [await _queue_and_run(engine, tmp_path, item) for item in (manifest, replay)]
        assert not any(log.args[0] in {
            "research_run.trading_calendar_instrument_unreadable",
            "research_run.benchmark_release_unavailable",
        } for log in logger.calls)
        results = []
        async with session_factory(engine)() as session:
            for run_id in run_ids:
                row = await ResearchRunRepository(session).get(run_id)
                assert row is not None
                assert row.status == "completed", row.error_summary
                assert row.result is not None
                assert row.result["benchmark_symbol"] == _FUTURE_BENCHMARK
                assert float(str(row.result["benchmark_return"])) == pytest.approx(0.5)
                assert row.result["decision_count"] == 3
                assert len(cast(list[object], row.result["equity_curve"])) == len(_trading_days())
                results.append(row.result)
                artifacts = (await session.execute(select(ResearchRunArtifactModel).where(
                    ResearchRunArtifactModel.run_id == run_id,
                    ResearchRunArtifactModel.stage == "universe",
                ))).scalars().all()
                assert artifacts
                assert all(_FUTURE_BENCHMARK not in {
                    str(candidate["symbol"]) for candidate in
                    cast(list[dict[str, object]], artifact.payload["candidates"])
                } for artifact in artifacts)
        assert results[0]["equity_curve"] == results[1]["equity_curve"]

    async def test_mixed_release_run_benchmark_return_non_null(
        self, engine: AsyncEngine, tmp_path: Path
    ) -> None:
        """含指数的 mixed 发布 → research_run benchmark_return 非 null(#256)。"""
        await _register_instruments(engine)
        await _publish_mixed_release(engine, tmp_path)
        run_id = await _queue_and_run(engine, tmp_path)

        async with session_factory(engine)() as session:
            run_row = await ResearchRunRepository(session).get(run_id)
            assert run_row is not None
            assert run_row.status == ResearchRunStatus.COMPLETED.value, (
                f"status={run_row.status} error_code={run_row.error_code} "
                f"error_summary={run_row.error_summary}"
            )
            result = run_row.result
            assert result is not None
            benchmark_return = result["benchmark_return"]
            assert benchmark_return is not None
            bm = float(str(benchmark_return))
            st = float(str(result["strategy_return"]))
            ex = float(str(result["excess_return"]))
            # 基准:买入持有 000300.SH(10 → 15,+50%),来自真实冻结发布。
            assert bm == pytest.approx(0.5, abs=1e-6)
            assert result["benchmark_symbol"] == _BENCHMARK
            assert ex == pytest.approx(st - bm, abs=1e-9)
            # 多期:2024-01~2024-04,期末无下一成交日的 4 月剔除 → 3 期。
            assert result["execution_mode"] == "multi_period"
            assert result["decision_count"] == 3

    async def test_benchmark_index_not_in_universe_candidates(
        self, engine: AsyncEngine, tmp_path: Path
    ) -> None:
        """指数不进候选池:UNIVERSE artifact 无 000300.SH(#184 不可撮合边界)。"""
        await _register_instruments(engine)
        await _publish_mixed_release(engine, tmp_path)
        run_id = await _queue_and_run(engine, tmp_path)

        async with session_factory(engine)() as session:
            rows = (
                (
                    await session.execute(
                        select(ResearchRunArtifactModel).where(
                            ResearchRunArtifactModel.run_id == run_id,
                            ResearchRunArtifactModel.stage == "universe",
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert rows, "UNIVERSE artifacts 应逐决策持久化"
            candidate_symbols: set[str] = set()
            for row in rows:
                payload = cast("dict[str, list[dict[str, object]]]", row.payload)
                for candidate in payload.get("candidates", []):
                    candidate_symbols.add(str(candidate["symbol"]))
            # 候选池只含股票;指数只做基准行情,不可撮合。
            assert candidate_symbols == set(_STOCKS)
            assert _BENCHMARK not in candidate_symbols
