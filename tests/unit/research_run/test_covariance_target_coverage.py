"""协方差窗口塌缩与目标覆盖缺口修复(2026-09-13 全历史 run 双事故)。

两条同族的生产事故(RR-bff0 / RR-0c2aa,556 期全市场小市值周频 replay)在
早期决策期被 ``hard_constraint_rejected`` 杀死:

1. **窗口塌缩**(RR-0c2aa 决策 6,2015-03-20):universe 选股是
   ``ranking=market_cap bottom + selection_limit=200``,小市值池天然纳入
   次新股;池内只要出现一只「恰好 2 个价点」的新上市标的,全池最短窗口就
   塌缩到 2 → 观测 1 期 → ``_estimate_covariance`` 返回 ``None`` →
   builder「风险贡献硬约束缺少可用协方差矩阵」fail-closed 拒整条 run。
   最终修复:窗口只在**可估计标的**(≥31 价点,≥30 期收益观测)上表决,
   短历史/退化标的以同池中位方差 + 零相关保守并入(矩阵扩展 + PD clip),
   具名 warning 可见;避免初版零方差补齐造成组合方差塌缩。

2. **目标覆盖缺口**(RR-bff0 决策 3,2015-02-27):组合阶段的再平衡带会保留
   已掉出当期选股池的持仓(市值排名轮换 → ``included=False``),
   ``price_series`` / 协方差只覆盖选股池 → builder「协方差缺少目标标的:
   ['000815.SZ']」fail-closed 拒整条 run。修复:组合构建前按「信号标的与
   当前持仓」补齐覆盖 —— ``close_series_provider``(close 矩阵切片)可取到
   全部目标标的序列时用同一估计器重建协方差并具名 warning;取不到则保持
   原样(矩阵缺失照旧 fail-closed,语义零变化)。

纯离线研究域,不连 broker 不下单。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from hashlib import sha256
from json import loads
from struct import pack
from typing import Any

import numpy as np
import numpy.typing as npt
import pytest
import structlog

from finboard_app.research_run_submission import ResearchRunSubmitInput
from finboard_backtest.portfolio import (
    PSD_MIN_EIGENVALUE,
    AssetLotInfo,
    CovarianceError,
    CovarianceEstimate,
)
from finboard_backtest.portfolio.builder import _covariance_problem
from finboard_backtest.research_run import (
    NormalizedSignal,
    UniverseCandidate,
)
from finboard_backtest.research_run import (
    portfolio_pipeline as portfolio_pipeline_module,
)
from finboard_backtest.research_run import (
    signal_engine as signal_engine_module,
)
from finboard_backtest.research_run.contracts import (
    LAZY_COVARIANCE_POLICY_VERSION,
    MATRIX_DIGEST_COVARIANCE_POLICY_VERSION,
)
from finboard_backtest.research_run.portfolio_pipeline import (
    DeferredCovariance,
    PortfolioDecisionInput,
    PortfolioPipelineAdapter,
    _covariance_json_parts,
    _covariance_with_target_coverage,
)
from finboard_backtest.research_run.signal_engine import (
    _defer_candidate_covariance,
    _estimate_covariance,
)


@pytest.fixture(autouse=True)
def _uncached_signal_engine_logger():
    """隔离 ``setup_logging`` 对 structlog 的全局污染(#465 同款)。"""
    saved_config = structlog.get_config()
    saved_logger = signal_engine_module.logger
    structlog.reset_defaults()
    structlog.configure(cache_logger_on_first_use=False)
    signal_engine_module.logger = structlog.get_logger(
        "finboard_backtest.research_run.signal_engine"
    )
    yield
    signal_engine_module.logger = saved_logger
    structlog.configure(**saved_config)


@pytest.fixture
def pipeline_logger(
    monkeypatch: pytest.MonkeyPatch,
) -> structlog.testing.CapturingLogger:
    """用调用捕获器隔离 pipeline 日志,不依赖全套测试的 structlog 状态。"""
    logger = structlog.testing.CapturingLogger()
    monkeypatch.setattr(portfolio_pipeline_module, "logger", logger)
    return logger


def _prices(n: int, *, seed: int, start: float = 10.0, scale: float = 0.02) -> list[float]:
    rng = np.random.default_rng(seed)
    values: list[float] = [
        float(value)
        for value in start * np.cumprod(1.0 + rng.standard_normal(n) * scale)
    ]
    return values


def _min_eigenvalue(matrix: npt.NDArray[np.float64]) -> float:
    return float(np.linalg.eigvalsh((matrix + matrix.T) / 2.0).min())


class TestWindowCollapse:
    """C1:池内 2 价点标的不再塌缩全池窗口。"""

    def test_two_point_symbol_does_not_collapse_window(self) -> None:
        """1 只 2 价点新上市标的 + 5 只长历史:估计非 None,窗口取长历史组。"""
        price_series: dict[str, list[float]] = {
            f"{index:06d}.SZ": _prices(40, seed=index) for index in range(5)
        }
        price_series["300999.SZ"] = _prices(2, seed=99)  # 新上市:2 个价点

        with structlog.testing.capture_logs() as logs:
            estimate = _estimate_covariance(price_series)

        assert estimate is not None
        # 旧口径对照:全池最短序列 = 2 → n_obs = 1 → None(事故形态)。
        assert min(len(values) for values in price_series.values()) == 2
        assert min(len(values) for values in price_series.values()) - 1 < 2
        # 覆盖完整:信号标的 / 目标标的覆盖校验都按 tickers 判定。
        assert set(estimate.tickers) == set(price_series)
        assert estimate.n_observations == 39
        assert _covariance_problem(estimate, set(price_series)) is None
        events = [
            event
            for event in logs
            if event.get("event") == "research_run.covariance_short_history_symbols"
        ]
        assert len(events) == 1
        assert events[0]["count"] == 1
        assert events[0]["samples"] == ["300999.SZ"]
        assert events[0]["window_points"] == 40

    def test_two_point_symbol_row_is_conservative_imputation(self) -> None:
        """历史不足标的以「中位方差 + 零相关」并入(不视为无风险),矩阵仍正定。

        零方差行会让风险贡献投影把它当无风险资产 → 组合方差塌到 1e-9 以下
        → builder「组合方差必须为正且有限」fail-closed(RR-aec3ca74 决策 79)。
        中位方差取同池真实尺度,方向保守(零相关下单标的风险占比偏大)。
        """
        price_series: dict[str, list[float]] = {
            f"{index:06d}.SZ": _prices(60, seed=index) for index in range(4)
        }
        price_series["300999.SZ"] = _prices(2, seed=5)

        estimate = _estimate_covariance(price_series)

        assert estimate is not None
        index = list(estimate.tickers).index("300999.SZ")
        row = estimate.matrix[index]
        others = np.delete(np.diag(estimate.matrix), index)
        assert float(row[index]) == pytest.approx(float(np.median(others)), rel=1e-9)
        assert float(row[index]) > 1e-8  # 不是「无风险」
        assert float(np.abs(np.delete(row, index)).max()) <= PSD_MIN_EIGENVALUE * 4.0
        assert _min_eigenvalue(estimate.matrix) >= PSD_MIN_EIGENVALUE - 1e-15
        assert _covariance_problem(estimate, {"300999.SZ"}) is None

    def test_all_short_history_returns_none(self) -> None:
        """可估计标的不足 2 只:仍返回 None(fail-closed 语义不变)。"""
        price_series = {"000001.SZ": _prices(2, seed=1), "000002.SZ": _prices(2, seed=2)}

        assert _estimate_covariance(price_series) is None

    def test_single_point_symbol_still_excluded_from_estimation(self) -> None:
        """1 价点标的(收益不可得)照旧不进估计域,不影响窗口。"""
        price_series: dict[str, list[float]] = {
            f"{index:06d}.SZ": _prices(30, seed=index) for index in range(3)
        }
        price_series["300999.SZ"] = [10.0]

        estimate = _estimate_covariance(price_series)

        assert estimate is not None
        assert "300999.SZ" not in estimate.tickers
        assert estimate.n_observations == 29


def _item(
    *,
    covariance: CovarianceEstimate | None,
    symbols: tuple[str, ...] = ("A.SH", "B.SH"),
    signal_symbols: tuple[str, ...] | None = None,
    provider: Any = None,
    day: int = 2,
) -> PortfolioDecisionInput:
    signals = signal_symbols or symbols
    decision_at = datetime(2025, 1, day, 15, tzinfo=UTC)
    execution_at = datetime(2025, 1, day + 1, 9, 30, tzinfo=UTC)
    prices = dict.fromkeys(symbols, 10.0)
    return PortfolioDecisionInput(
        business_date=date(2025, 1, day),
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
            for symbol in symbols
        ),
        features=(),
        signals=tuple(
            NormalizedSignal(
                symbol=symbol,
                score=1.0,
                action="buy",
                rule_id="fixed",
                factor_snapshot_id=None,
                rationale="测试信号",
            )
            for symbol in signals
        ),
        prices=prices,
        execution_prices=prices,
        lot_info={symbol: AssetLotInfo(code=symbol, lot_size=100) for symbol in symbols},
        input_artifact_ids=("release-v1",),
        covariance=covariance,
        close_series_provider=provider,
    )


def _estimate(symbols: tuple[str, ...], *, seed: int = 0) -> CovarianceEstimate:
    price_series = {
        symbol: _prices(40, seed=seed + index) for index, symbol in enumerate(symbols)
    }
    estimate = _estimate_covariance(price_series)
    assert estimate is not None
    return estimate


def _diagonal(symbols: tuple[str, ...], *, variance: float = 0.0004) -> CovarianceEstimate:
    """直接构造对角协方差(单标的场景:估计器要求 >=2 标的)。"""
    return CovarianceEstimate(
        matrix=np.diag([variance] * len(symbols)),
        tickers=list(symbols),
        shrinkage=0.0,
        n_observations=252,
    )


@pytest.mark.parametrize("covariance_policy", [
    LAZY_COVARIANCE_POLICY_VERSION, MATRIX_DIGEST_COVARIANCE_POLICY_VERSION,
])
def test_covariance_version_submission_and_fingerprint_are_explicit(
    manifest_factory, covariance_policy: str,
) -> None:
    original = manifest_factory()
    assert not original.uses_lazy_effective_covariance
    assert "covariance_policy_version" not in original.parameters
    body = {
        "idempotency_key": "fixture-version",
        "strategy_id": "fixture",
        "strategy_version": 1,
        "dataset_release_ids": ["fixture-bars"],
        "code_version": "abcdef0",
        "initial_capital": 100000,
        "requested_by": "fixture",
    }
    omitted = ResearchRunSubmitInput.model_validate(body)
    null = ResearchRunSubmitInput.model_validate({
        **body, "parameters": {"covariance_policy_version": None},
    })
    assert omitted.parameters == null.parameters == {}
    explicit = ResearchRunSubmitInput.model_validate({
        **body, "parameters": {"covariance_policy_version": covariance_policy},
    })
    updated = replace(original, parameters=explicit.parameters)
    assert updated.uses_lazy_effective_covariance
    assert updated.input_checksum != original.input_checksum
    invalid = {"covariance_policy_version": "obsolete"}
    with pytest.raises(ValueError, match="covariance_policy_version"):
        ResearchRunSubmitInput.model_validate({**body, "parameters": invalid})
    with pytest.raises(ValueError, match="covariance_policy_version"):
        replace(original, parameters=invalid)


def test_covariance_matrix_digest_hashes_canonical_bytes_and_signed_zero() -> None:
    data = np.array([[1.0, -0.0], [0.0, 2e-100]], dtype=">f8", order="F")
    estimate = CovarianceEstimate(
        matrix=data, tickers=["B.SH", "A.SH"], shrinkage=0.25, n_observations=40,
    )
    payload = loads("".join(_covariance_json_parts(estimate, use_matrix_digest=True)))
    assert payload["tickers"] == ["B.SH", "A.SH"]
    assert payload["shrinkage"] == 0.25
    assert payload["n_observations"] == 40
    assert payload["matrix"] == {
        "encoding": "float64_le_row_major",
        "shape": [2, 2],
        "sha256": sha256(pack("<4d", 1.0, -0.0, 0.0, 2e-100)).hexdigest(),
    }
    native = replace(estimate, matrix=np.asarray(data, dtype=np.float64, order="C"))
    assert loads("".join(_covariance_json_parts(native, use_matrix_digest=True))) == payload
    native.matrix[0, 1] = 0.0
    assert loads("".join(_covariance_json_parts(native, use_matrix_digest=True))) != payload
    native.matrix[0, 1] = np.nan
    with pytest.raises(ValueError, match="有限值"):
        list(_covariance_json_parts(native, use_matrix_digest=True))


def test_deferred_coverage_rebuild_skips_first_estimate() -> None:
    series = {
        "A.SH": _prices(40, seed=0), "B.SH": _prices(40, seed=3),
        "Z.SH": _prices(40, seed=7),
    }

    def unexpected() -> CovarianceEstimate:
        pytest.fail("successful target rebuild must skip the first estimate")

    initial = _diagonal(("A.SH", "B.SH"))
    eager = _item(covariance=initial, provider=lambda codes: {code: series[code] for code in codes})
    lazy = replace(
        eager, covariance=None,
        deferred_covariance=DeferredCovariance(frozenset(initial.tickers), unexpected),
    )
    weights = {"Z.SH": 0.02}
    result = _covariance_with_target_coverage(lazy, current_weights=weights)
    expected = _covariance_with_target_coverage(eager, current_weights=weights)
    assert result is not None
    assert expected is not None
    assert result.tickers == expected.tickers
    assert result.matrix.tobytes() == expected.matrix.tobytes()


def test_skipped_candidate_estimate_reports_degenerate_and_short_history() -> None:
    series = {code: _prices(40, seed=seed) for seed, code in enumerate(("A.SH", "B.SH", "Z.SH"))}
    candidates = {
        "A.SH": series["A.SH"], "B.SH": series["B.SH"],
        "F.SH": [12.0] * 40, "S.SH": [10.0, 10.1],
    }
    item = replace(
        _item(covariance=None, provider=lambda codes: {code: series[code] for code in codes}),
        deferred_covariance=_defer_candidate_covariance(candidates),
    )
    with structlog.testing.capture_logs() as logs:
        result = _covariance_with_target_coverage(item, current_weights={"Z.SH": 0.02})
    assert result is not None
    skipped = {event["event"]: event for event in logs if event.get("estimated") is False}
    assert skipped["research_run.covariance_degenerate_symbols"]["samples"] == ["F.SH"]
    short = skipped["research_run.covariance_short_history_symbols"]
    assert short["samples"] == ["F.SH", "S.SH"]
    assert short["scope"] == "candidate_pool"
    assert "imputed_variance" not in short


@pytest.mark.parametrize("all_prices_missing", [False, True])
def test_skipped_candidate_preserves_legacy_common_observation_checks(all_prices_missing: bool) -> None:
    series = {code: _prices(40, seed=seed) for seed, code in enumerate(("A.SH", "B.SH", "Z.SH"))}
    incomplete = _prices(40, seed=7)
    incomplete[0] = float("nan")
    candidates = {
        "A.SH": series["A.SH"], "B.SH": series["B.SH"],
        "X.SH": [float("nan")] * 40 if all_prices_missing else incomplete,
    }
    item = replace(
        _item(covariance=None, provider=lambda codes: {code: series[code] for code in codes}),
        deferred_covariance=_defer_candidate_covariance(candidates),
    )
    if all_prices_missing:
        with pytest.raises(CovarianceError, match="仅 0 个共同观测"):
            _covariance_with_target_coverage(item, current_weights={"Z.SH": 0.02})
    else:
        result = _covariance_with_target_coverage(item, current_weights={"Z.SH": 0.02})
        assert result is not None
        assert result.tickers == ["A.SH", "B.SH", "Z.SH"]


@pytest.mark.parametrize("fallback", ["complete", "no_provider", "missing_data", "short"])
def test_deferred_initial_estimate_runs_once_when_needed(fallback: str) -> None:
    covariance = _diagonal(("A.SH", "B.SH"))
    calls = 0

    def evaluate() -> CovarianceEstimate:
        nonlocal calls
        calls += 1
        return covariance

    series = {
        "A.SH": [10.0, 10.1], "B.SH": [10.0, 10.2], "Z.SH": [10.0, 10.3],
    }
    provider = None if fallback == "no_provider" else (
        (lambda codes: {"A.SH": series["A.SH"]})
        if fallback == "missing_data" else (lambda codes: {code: series[code] for code in codes})
    )
    item = replace(
        _item(covariance=None, provider=provider),
        deferred_covariance=DeferredCovariance(frozenset(covariance.tickers), evaluate),
    )
    weights = {} if fallback == "complete" else {"Z.SH": 0.02}
    assert _covariance_with_target_coverage(item, current_weights=weights) is covariance
    assert calls == 1


def test_deferred_estimate_failure_is_propagated() -> None:
    def evaluate() -> CovarianceEstimate:
        raise ValueError("fixture estimate failed")

    item = replace(
        _item(covariance=None),
        deferred_covariance=DeferredCovariance(frozenset({"A.SH", "B.SH"}), evaluate),
    )
    with pytest.raises(ValueError, match="fixture estimate failed"):
        _covariance_with_target_coverage(item, current_weights={})


class TestTargetCoverageFallback:
    """C2:池内估计未覆盖目标标的(持仓掉出选股池)时按目标集合重建。"""

    def test_full_coverage_returns_original(self) -> None:
        """覆盖完整:原对象原样返回,零重建零 warning。"""
        covariance = _estimate(("A.SH", "B.SH"))
        item = _item(covariance=covariance, provider=lambda codes: {})

        with structlog.testing.capture_logs() as logs:
            result = _covariance_with_target_coverage(
                item, current_weights={"A.SH": 0.4, "B.SH": 0.4}
            )

        assert result is covariance
        assert not [e for e in logs if "covariance_coverage" in str(e.get("event"))]

    def test_missing_holding_triggers_rebuild(
        self, pipeline_logger: structlog.testing.CapturingLogger
    ) -> None:
        """持仓掉出选股池 → 用目标集合序列重建(tickers 覆盖目标)。"""
        covariance = _diagonal(("A.SH",))
        series = {
            "A.SH": _prices(40, seed=0),
            "B.SH": _prices(40, seed=3),
            "Z.SH": _prices(40, seed=7),
        }
        item = _item(
            covariance=covariance,
            provider=lambda codes: {c: series[c] for c in codes if c in series},
        )

        result = _covariance_with_target_coverage(
            item, current_weights={"Z.SH": 0.02}
        )

        assert result is not None
        assert set(result.tickers) == {"A.SH", "B.SH", "Z.SH"}
        assert _covariance_problem(result, {"A.SH"}) is None
        events = [
            call
            for call in pipeline_logger.calls
            if call.args == ("research_run.covariance_coverage_rebuilt",)
        ]
        assert len(events) == 1
        # 信号标的 B.SH 与持仓 Z.SH 都未被池内估计覆盖。
        assert events[0].kwargs["missing"] == ["B.SH", "Z.SH"]
        assert events[0].kwargs["target_symbols"] == 3

    def test_partial_provider_keeps_original(
        self, pipeline_logger: structlog.testing.CapturingLogger
    ) -> None:
        """序列不全:保持原样(矩阵缺失照旧 fail-closed,不静默补零)。"""
        covariance = _diagonal(("A.SH",))
        item = _item(
            covariance=covariance,
            provider=lambda codes: {"A.SH": _prices(40, seed=0)},
        )

        result = _covariance_with_target_coverage(
            item, current_weights={"Z.SH": 0.02}
        )

        assert result is covariance
        events = [
            call
            for call in pipeline_logger.calls
            if call.args == ("research_run.covariance_coverage_unavailable",)
        ]
        assert len(events) == 1
        assert events[0].kwargs["missing"] == ["B.SH", "Z.SH"]
        assert events[0].kwargs["missing_count"] == 2
        assert events[0].kwargs["resolved"] == 1

    def test_none_covariance_rebuilt_from_targets(
        self, pipeline_logger: structlog.testing.CapturingLogger
    ) -> None:
        """池内估计为 None(窗口塌缩消费端):目标集合可估时重建。"""
        series = {"A.SH": _prices(30, seed=1), "B.SH": _prices(30, seed=2)}
        item = _item(covariance=None, provider=lambda codes: series)

        result = _covariance_with_target_coverage(item, current_weights={})

        assert result is not None
        assert set(result.tickers) == {"A.SH", "B.SH"}
        events = [
            call
            for call in pipeline_logger.calls
            if call.args == ("research_run.covariance_coverage_rebuilt",)
        ]
        assert len(events) == 1
        assert events[0].kwargs["missing_count"] == 2
        assert events[0].kwargs["target_symbols"] == 2

    def test_none_covariance_without_provider_unchanged(self) -> None:
        """无 provider(矩阵未启用 / stub):行为与历史一致(None 透传)。"""
        item = _item(covariance=None, provider=None)

        assert _covariance_with_target_coverage(item, current_weights={}) is None


class TestPipelineCoverageIntegration:
    """E2E:持仓掉出选股池的第二期组合构建不再被目标覆盖校验拒绝。"""

    @staticmethod
    async def _run(
        manifest_factory, *, provider: Any, covariance_policy: str | None = None,
    ) -> list[Any]:
        manifest = manifest_factory(run_id="RR-coverage", idempotency_key="idem-coverage")
        manifest = replace(
            manifest,
            parameters={"covariance_policy_version": covariance_policy}
            if covariance_policy is not None else manifest.parameters,
            portfolio_config={
                "overrides": {
                    "max_weight_per_asset": 0.5,
                    # 3 只持仓 x ~1/3 权重 → 阈值 0.40 可行(单资产占比下限 1/3)。
                    "max_risk_contribution": 0.40,
                    # 再平衡带上限 0.5:持仓偏离 0.33 <= 0.5 → 一律保留
                    # (目标 = 持仓与本期信号),复现「掉出选股池的持仓仍是
                    # 目标」形态(#380 带保留语义)。
                    "rebalance_threshold": 0.5,
                }
            },
        )
        pool = ("A.SH", "B.SH", "C.SH")
        first = _item(
            covariance=_estimate(pool), symbols=pool, provider=provider
        )
        second = _item(
            covariance=_diagonal(("A.SH",)),
            symbols=pool,
            signal_symbols=("A.SH",),
            provider=provider,
            day=3,
        )
        if covariance_policy is not None:
            def unexpected() -> CovarianceEstimate:
                pytest.fail("covered target rebuild should not require the first matrix")

            second = replace(
                second, covariance=None,
                deferred_covariance=DeferredCovariance(frozenset({"A.SH"}), unexpected),
            )
        adapter = PortfolioPipelineAdapter(
            strategy_kind="ma_cross", decision_inputs=(first, second)
        )
        adapter.validate_manifest(manifest)
        return [decision async for decision in adapter.decisions(manifest)]

    async def test_held_symbol_outside_pool_passes_with_provider(
        self, manifest_factory
    ) -> None:
        """提供目标序列 → 重建协方差 → 第二期正常产出(事故形态修复)。"""
        pool = ("A.SH", "B.SH", "C.SH")
        series = {
            symbol: _prices(40, seed=index) for index, symbol in enumerate(pool)
        }
        decisions = await self._run(
            manifest_factory,
            provider=lambda codes: {c: series[c] for c in codes if c in series},
        )

        assert len(decisions) == 2
        second = decisions[1]
        # 掉出选股池的持仓(B/C)经再平衡带保留仍是目标,且覆盖校验通过。
        retained = {
            snapshot.symbol if hasattr(snapshot, "symbol") else str(snapshot)
            for snapshot in second.targets_after_risk
        }
        assert retained <= set(pool)
        assert {"B.SH", "C.SH"} & retained
        risk_outcomes = [
            item
            for item in second.constraints
            if item.constraint == "max_risk_contribution"
        ]
        assert risk_outcomes
        assert risk_outcomes[0].passed

    @pytest.mark.parametrize("covariance_policy", [
        LAZY_COVARIANCE_POLICY_VERSION, MATRIX_DIGEST_COVARIANCE_POLICY_VERSION,
    ])
    async def test_versioned_covariance_keeps_the_business_trajectory(
        self, manifest_factory, covariance_policy: str,
    ) -> None:
        pool = ("A.SH", "B.SH", "C.SH")
        series = {symbol: _prices(40, seed=index) for index, symbol in enumerate(pool)}

        def provider(codes: tuple[str, ...]) -> dict[str, list[float]]:
            return {code: series[code] for code in codes}

        legacy = await self._run(manifest_factory, provider=provider)
        assert [decision.pipeline_evidence.input_checksum for decision in legacy] == [
            "11029ca4f3f644326cdc0d8f3148c09a338bd8abf0965151e979c08edd7af021",
            "c22ae1bd2bc4eee69adbcdd70d54ae47f45cf875a51fb0cc799c69622ef1513e",
        ]
        revised = await self._run(
            manifest_factory, provider=provider, covariance_policy=covariance_policy,
        )
        repeated = await self._run(
            manifest_factory, provider=provider, covariance_policy=covariance_policy,
        )
        for before, after, repeat in zip(legacy, revised, repeated, strict=True):
            assert before.ledger == after.ledger
            assert before.positions == after.positions
            assert before.constraints == after.constraints
            assert before.targets_after_constraints == after.targets_after_constraints
            assert tuple(
                replace(order, research_order_id="RR-fixture-order", instruction_id="RR-fixture-instruction")
                for order in before.orders
            ) == tuple(
                replace(order, research_order_id="RR-fixture-order", instruction_id="RR-fixture-instruction")
                for order in after.orders
            )
            assert tuple(
                replace(fill, research_order_id="RR-fixture-order", research_fill_id="RR-fixture-fill")
                for fill in before.fills
            ) == tuple(
                replace(fill, research_order_id="RR-fixture-order", research_fill_id="RR-fixture-fill")
                for fill in after.fills
            )
            assert before.pipeline_evidence.input_checksum != after.pipeline_evidence.input_checksum
            assert after.pipeline_evidence == repeat.pipeline_evidence
            assert after == repeat

    async def test_held_symbol_outside_pool_still_rejected_without_provider(
        self, manifest_factory
    ) -> None:
        """无 provider 对照:同一形态照旧 fail-closed(证明测试在测修复本身)。"""
        from finboard_backtest.research_run.contracts import (
            ResearchConstraintViolationError,
        )

        with pytest.raises(ResearchConstraintViolationError) as excinfo:
            await self._run(manifest_factory, provider=None)

        assert "协方差缺少目标标的" in str(excinfo.value)
