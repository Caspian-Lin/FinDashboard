"""portfolio/covariance.py 的单元测试。"""

from __future__ import annotations

from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest

from finboard_backtest.portfolio import _cuda_cholesky
from finboard_backtest.portfolio.builder import _covariance_problem
from finboard_backtest.portfolio.covariance import (
    PSD_MIN_EIGENVALUE,
    CovarianceError,
    CovarianceEstimate,
    _ensure_positive_definite,
    _estimate_from_covariance_matrix,
    _has_positive_definite_margin,
    estimate_covariance,
    pairwise_aligned_returns,
)
from finboard_backtest.research_run.signal_engine import _impute_unestimable_assets
from finboard_backtest.research_run.stage_timing import collect_stage_timings


def _make_returns(
    n: int = 100,
    tickers: list[str] | None = None,
    seed: int = 42,
) -> dict[str, np.ndarray]:
    if tickers is None:
        tickers = ["A", "B", "C"]
    rng = np.random.default_rng(seed)
    return {t: rng.standard_normal(n) * 0.01 for t in tickers}


class TestPairwiseAlignedReturns:
    def test_basic_alignment(self) -> None:
        rets = _make_returns(100)
        tickers, matrix = pairwise_aligned_returns(rets)
        assert len(tickers) == 3
        assert matrix.shape == (100, 3)

    def test_different_lengths(self) -> None:
        rets = {
            "A": np.random.default_rng(1).standard_normal(100) * 0.01,
            "B": np.random.default_rng(2).standard_normal(80) * 0.01,
        }
        tickers, matrix = pairwise_aligned_returns(rets, min_overlap=30)
        assert "A" in tickers
        assert "B" in tickers
        assert matrix.shape[0] >= 80

    def test_excludes_short_series(self) -> None:
        rets = {
            "A": np.random.default_rng(1).standard_normal(100) * 0.01,
            "B": np.random.default_rng(2).standard_normal(10) * 0.01,
        }
        tickers, _ = pairwise_aligned_returns(rets, min_overlap=30)
        assert "A" in tickers
        assert "B" not in tickers

    def test_empty_raises(self) -> None:
        with pytest.raises(CovarianceError):
            pairwise_aligned_returns({})

    def test_all_too_short_raises(self) -> None:
        rets = {"A": np.zeros(5)}
        with pytest.raises(CovarianceError):
            pairwise_aligned_returns(rets, min_overlap=30)


class TestEstimateCovariance:
    def test_reuses_sample_covariance_for_shrinkage_target(self) -> None:
        with patch.object(np, "cov", wraps=np.cov) as compute_sample:
            estimate_covariance(_make_returns())
        compute_sample.assert_called_once()

    def test_basic(self) -> None:
        rets = _make_returns(100)
        est = estimate_covariance(rets)
        assert est.n_assets == 3
        assert est.matrix.shape == (3, 3)
        assert 0 <= est.shrinkage <= 1
        assert est.n_observations == 100

    def test_single_asset(self) -> None:
        rets = {"A": np.random.default_rng(1).standard_normal(100) * 0.01}
        est = estimate_covariance(rets)
        assert est.n_assets == 1
        assert est.matrix.shape == (1, 1)
        assert est.shrinkage == pytest.approx(1.0)

    def test_perfectly_correlated(self) -> None:
        base = np.random.default_rng(1).standard_normal(100) * 0.01
        rets = {"A": base, "B": base * 2}
        est = estimate_covariance(rets)
        corr = est.correlation()
        assert corr[0, 1] > 0.99

    def test_independent(self) -> None:
        rng = np.random.default_rng(42)
        rets = {"A": rng.standard_normal(500), "B": rng.standard_normal(500)}
        est = estimate_covariance(rets)
        corr = est.correlation()
        assert abs(corr[0, 1]) < 0.5

    def test_volatilities(self) -> None:
        rets = {
            "A": np.random.default_rng(1).standard_normal(200) * 0.01,
            "B": np.random.default_rng(2).standard_normal(200) * 0.03,
        }
        est = estimate_covariance(rets)
        vols = est.volatilities
        assert vols[1] > vols[0]

    def test_positive_definite(self) -> None:
        rets = _make_returns(100)
        est = estimate_covariance(rets)
        eigenvalues = np.linalg.eigvalsh(est.matrix)
        assert eigenvalues.min() > 0

    def test_shrinkage_increases_with_fewer_obs(self) -> None:
        rng = np.random.default_rng(42)
        rets_few = {t: rng.standard_normal(35) * 0.02 for t in ["A", "B", "C"]}
        rets_many = {t: rng.standard_normal(500) * 0.02 for t in ["A", "B", "C"]}
        est_few = estimate_covariance(rets_few)
        est_many = estimate_covariance(rets_many)
        assert est_few.shrinkage >= est_many.shrinkage

    def test_high_shrinkage_with_min_obs(self) -> None:
        rng = np.random.default_rng(1)
        rets = {t: rng.standard_normal(31) * 0.02 for t in ["A", "B", "C", "D"]}
        est = estimate_covariance(rets, min_observations=30)
        assert est.shrinkage > 0.3

    def test_zero_volatility_asset(self) -> None:
        rng = np.random.default_rng(1)
        rets = {
            "A": rng.standard_normal(100) * 0.01,
            "B": np.zeros(100),
        }
        est = estimate_covariance(rets)
        assert est.n_assets == 2
        assert est.volatilities[1] >= 0.0



def test_clear_positive_margin_skips_both_spectral_solves() -> None:
    size = 96
    matrix = np.eye(size) * 0.0004 + 0.00001
    with patch.object(np.linalg, "eigh", side_effect=AssertionError):
        result = _ensure_positive_definite(matrix)
    assert result.tobytes() == matrix.tobytes()

    estimate = CovarianceEstimate(matrix, [str(i) for i in range(size)], 0.5, 40)
    with patch.object(np.linalg, "eigvalsh", side_effect=AssertionError):
        assert _covariance_problem(estimate, {"0", "1"}) is None


def test_near_floor_matrix_uses_exact_cpu_repair() -> None:
    matrix = np.eye(96) * 0.0004
    matrix[0, 1] = matrix[1, 0] = matrix[0, 0] - PSD_MIN_EIGENVALUE / 2
    eigenvalues, eigenvectors = np.linalg.eigh(matrix)
    legacy = eigenvectors @ np.diag(np.maximum(eigenvalues, PSD_MIN_EIGENVALUE)) @ eigenvectors.T
    legacy = (legacy + legacy.T) / 2.0

    with (
        collect_stage_timings() as timings,
        patch.object(np.linalg, "eigh", wraps=np.linalg.eigh) as cpu_eigh,
    ):
        result = _ensure_positive_definite(matrix)
    cpu_eigh.assert_called_once()
    assert result.tobytes() == legacy.tobytes()
    stages = timings.as_dict()
    for stage in ("covariance_cholesky_cpu", "covariance_eigh", "covariance_clip"):
        measurement = stages[stage]
        assert isinstance(measurement, dict)
        assert measurement["calls"] == 1


def test_proved_covariance_is_validated_again_after_mutation() -> None:
    size = 512
    estimate = _estimate_from_covariance_matrix(
        np.eye(size) * 0.0004 + 0.00001,
        tickers=[str(i) for i in range(size)],
        shrinkage=0.5,
        n_observations=40,
    )
    with patch.object(np.linalg, "cholesky", side_effect=AssertionError):
        assert _covariance_problem(estimate, {"0"}) is None
        assert _covariance_problem(estimate, {"missing"}) is not None
    assert set(asdict(estimate)) == {
        "matrix", "tickers", "shrinkage", "n_observations", "method",
    }

    invalid = replace(estimate, matrix=-estimate.matrix)
    assert _covariance_problem(invalid, {"0"}) is not None

    estimate.matrix[0, 0] = -1.0
    with patch.object(np.linalg, "eigvalsh", wraps=np.linalg.eigvalsh) as cpu_eigenvalues:
        assert _covariance_problem(estimate, {"0"}) is not None
    cpu_eigenvalues.assert_called_once()


def test_turnover_reuses_spectral_validation_for_the_same_matrix() -> None:
    size = 512
    matrix = np.eye(size) * 0.0004
    matrix[0, 1] = matrix[1, 0] = matrix[0, 0] - PSD_MIN_EIGENVALUE
    covariance = CovarianceEstimate(matrix, [str(i) for i in range(size)], 0.5, 40)
    with (
        patch(
            "finboard_backtest.portfolio.builder._has_positive_definite_margin",
            return_value=False,
        ),
        patch.object(np.linalg, "eigvalsh", wraps=np.linalg.eigvalsh) as spectral_check,
    ):
        assert _covariance_problem(covariance, {"0", "1"}) is None
        assert _covariance_problem(covariance, {"1"}) is None
        assert _covariance_problem(covariance, {"missing"}) is not None
        spectral_check.assert_called_once()

        covariance.matrix[0, 0] = -1.0
        assert _covariance_problem(covariance, {"1"}) is not None
        assert spectral_check.call_count == 2


def test_imputed_covariance_reuses_validated_matrix() -> None:
    size = 512
    estimate = CovarianceEstimate(
        np.eye(size) * 0.0004 + 0.00001,
        [str(i) for i in range(size)],
        0.5,
        40,
    )
    expanded = _impute_unestimable_assets(estimate, ["new"])
    with patch.object(np.linalg, "cholesky", side_effect=AssertionError):
        assert _covariance_problem(expanded, {"new"}) is None


@pytest.mark.parametrize(("distance", "needs_repair"), [(5e-14, False), (-5e-14, True)])
def test_trace_bound_preserves_near_floor_covariance(
    distance: float, needs_repair: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("FINBOARD_COVARIANCE_CUDA_BIN", raising=False)
    size = 512
    matrix = np.eye(size) * (PSD_MIN_EIGENVALUE + distance) + 0.0002
    tickers = [str(i) for i in range(size)]
    reference = _estimate_from_covariance_matrix(
        matrix, tickers=tickers, shrinkage=0.5, n_observations=44,
    )
    with patch.object(np.linalg, "eigh", wraps=np.linalg.eigh) as full_eigenvectors:
        actual = _estimate_from_covariance_matrix(
            matrix, tickers=tickers, shrinkage=0.5, n_observations=44,
            use_trace_error_bound=True,
        )
    assert full_eigenvectors.call_count == int(needs_repair)
    assert actual.matrix.tobytes() == reference.matrix.tobytes()
    if not needs_repair:
        with patch.object(np.linalg, "eigvalsh", side_effect=AssertionError):
            assert _covariance_problem(actual, {"0"}) is None


def test_diagonal_scaling_verifies_low_variance_without_changing_the_matrix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("FINBOARD_COVARIANCE_CUDA_BIN", raising=False)
    size = 512
    variances = np.full(size, 0.01)
    variances[0] = 1.1 * PSD_MIN_EIGENVALUE
    factor = np.full(size, 0.005)
    factor[0] = 2e-7
    matrix = np.diag(variances) + np.outer(factor, factor)
    with collect_stage_timings() as timings:
        assert _has_positive_definite_margin(
            matrix, PSD_MIN_EIGENVALUE, use_trace_error_bound=True,
        )
    measurement = timings.as_dict()["covariance_scaled_certified"]
    assert isinstance(measurement, dict)
    assert measurement["calls"] == 1

    expected = _ensure_positive_definite(matrix)
    with patch.object(np.linalg, "eigh", side_effect=AssertionError):
        actual = _estimate_from_covariance_matrix(
            matrix, tickers=[str(i) for i in range(size)], shrinkage=0.5,
            n_observations=44, use_trace_error_bound=True,
        )
    assert actual.matrix.tobytes() == expected.tobytes() == matrix.tobytes()


def test_gpu_dependency_failure_falls_back_to_cpu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FINBOARD_COVARIANCE_CUDA_BIN", "missing-cuda")
    monkeypatch.setattr(_cuda_cholesky, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(_cuda_cholesky, "_MIN_CUDA_ASSETS", 64)
    monkeypatch.setattr(_cuda_cholesky, "_unavailable", set())
    missing = Mock(side_effect=OSError("test missing CUDA runtime"))
    monkeypatch.setattr(_cuda_cholesky, "_backend", missing)

    matrix = np.eye(96) * 0.0004 + 0.00001
    with (
        collect_stage_timings() as timings,
        patch.object(np.linalg, "cholesky", wraps=np.linalg.cholesky) as cpu_cholesky,
    ):
        assert _has_positive_definite_margin(matrix, PSD_MIN_EIGENVALUE)
        assert _has_positive_definite_margin(matrix, PSD_MIN_EIGENVALUE)
    assert cpu_cholesky.call_count == 2
    missing.assert_called_once()
    fallback = timings.as_dict()["covariance_cuda_unavailable"]
    assert isinstance(fallback, dict)
    assert fallback["calls"] == 2


def test_gpu_uncertain_margin_uses_original_cpu_eigensolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FINBOARD_COVARIANCE_CUDA_BIN", "test-cuda")
    monkeypatch.setattr(_cuda_cholesky, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(_cuda_cholesky, "_MIN_CUDA_ASSETS", 64)
    backend = Mock()
    backend.check.return_value = False
    monkeypatch.setattr(_cuda_cholesky, "_backend", lambda _path: backend)

    matrix = np.eye(96) * 0.0004 + 0.00001
    with (
        collect_stage_timings() as timings,
        patch.object(np.linalg, "cholesky", side_effect=AssertionError),
        patch.object(np.linalg, "eigh", wraps=np.linalg.eigh) as cpu_eigh,
    ):
        result = _ensure_positive_definite(matrix)
    cpu_eigh.assert_called_once()
    backend.check.assert_called_once()
    assert result.tobytes() == matrix.tobytes()
    fallback = timings.as_dict()["covariance_cuda_inconclusive"]
    assert isinstance(fallback, dict)
    assert fallback["calls"] == 1
