"""协方差矩阵估计 —— Ledoit-Wolf 收缩 + 缺数 / 新标的处理。

issue #59 的核心安全要求:**只用回看窗口内已知的数据**,不因缺数静默
放大其他资产权重。本模块提供:

* ``CovarianceEstimate``:协方差矩阵估计结果(含收缩强度 / 有效样本量)。
* ``estimate_covariance``:从收益率矩阵计算 Ledoit-Wolf 收缩协方差。
* ``pairwise_aligned_returns``:对齐多标的收益率序列,缺数标的不参与
  协方差计算但权重被压缩(不静默放大)。

Ledoit-Wolf 收缩目标为常数相关系数矩阵,强度由样本量驱动;当窗口内
有效样本不足时收缩到单位矩阵,避免极端权重。
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from time import perf_counter

import numpy as np
import numpy.typing as npt

from finboard_backtest.portfolio._cuda_cholesky import cuda_cholesky_check

MIN_OBS_FOR_FULL_COVARIANCE = 30
"""最少观测数:少于该值时收缩强度 → 1.0(完全使用目标矩阵)。"""

DEFAULT_LOOKBACK_DAYS = 252
"""默认回看窗口:约 1 年交易日。"""

PSD_MIN_EIGENVALUE = 1e-12
"""PD 修复的特征值下限:``_ensure_positive_definite`` 把低于该值的特征值
clip 到该值。

同时也是 PSD 校验容差的对齐锚(issue #465):``builder._covariance_problem``
与 ``max_ir`` 的同公式校验容差取 ``min(eps * max(1, ‖A‖∞) * N,
PSD_MIN_EIGENVALUE / 2)`` —— 此前纯数值容差在大 N(N≈5000)时约 1.1e-12,
反而高于 clip 下限 1e-12,存在「修复过的矩阵仍被校验拒绝」的边界;对齐后
修复过的矩阵(最小特征值 >= 1e-12)恒过校验,真坏矩阵(最小特征值 <= 0
或 NaN / 不对称)照旧被拦。"""

_MIN_CERTIFICATE_ASSETS = 512


class CovarianceError(RuntimeError):
    """协方差估计失败 —— 标的为空、窗口不足或矩阵非正定。"""


class _CovarianceCertificateSlot:
    # 证书只用于进程内复用。现有 dataclass 字段和序列化保持原样。
    __slots__ = ("_positive_definite_digest",)
    _positive_definite_digest: bytes


@dataclass(frozen=True, slots=True)
class CovarianceEstimate(_CovarianceCertificateSlot):
    """协方差矩阵估计结果。

    属性:
        matrix: NxN 正定协方差矩阵(日收益率尺度)。
        tickers: 与矩阵行列对齐的标的列表。
        shrinkage: Ledoit-Wolf 收缩强度 delta in [0, 1];0 = 纯样本,
            1 = 纯目标矩阵。
        n_observations: 有效观测数(对齐后)。
        method: 估计方法标识("ledoit_wolf")。
"""

    matrix: npt.NDArray[np.float64]
    tickers: list[str]
    shrinkage: float
    n_observations: int
    method: str = "ledoit_wolf"

    def __post_init__(self) -> None:
        n = len(self.tickers)
        if n == 0:
            raise CovarianceError("标的列表为空")
        if self.matrix.shape != (n, n):
            raise CovarianceError(
                f"协方差矩阵形状 {self.matrix.shape} 与标的数 {n} 不匹配"
            )
        if not (0.0 <= self.shrinkage <= 1.0):
            raise CovarianceError("shrinkage 必须落在 [0, 1]")
        if self.n_observations <= 0:
            raise CovarianceError("n_observations 必须为正")

    def _matches_positive_definite_certificate(self) -> bool:
        digest = getattr(self, "_positive_definite_digest", None)
        matrix = self.matrix
        return (
            digest is not None
            and matrix.shape == (self.n_assets, self.n_assets)
            and matrix.dtype == np.float64
            and matrix.flags.c_contiguous
            and sha256(memoryview(matrix)).digest() == digest
        )

    def _validation_matrix(self) -> npt.NDArray[np.float64]:
        matrix = self.matrix
        if (
            self.n_assets < _MIN_CERTIFICATE_ASSETS
            or matrix.dtype != np.float64
            or not matrix.flags.c_contiguous
        ):
            return matrix
        # 校验后的摘要绑定被求解器实际读到的矩阵。调用者仍可修改原数组。
        return matrix.copy(order="C")

    def _remember_positive_definite_certificate(self, matrix: npt.NDArray[np.float64]) -> None:
        if (
            self.n_assets >= _MIN_CERTIFICATE_ASSETS
            and matrix.shape == (self.n_assets, self.n_assets)
            and matrix.dtype == np.float64
            and matrix.flags.c_contiguous
        ):
            digest = sha256(memoryview(matrix)).digest()
            object.__setattr__(self, "_positive_definite_digest", digest)

    @property
    def n_assets(self) -> int:
        return len(self.tickers)

    @property
    def volatilities(self) -> npt.NDArray[np.float64]:
        """各标的日波动率(对角线开方)。"""
        return np.sqrt(np.diag(self.matrix))

    def annualized_volatilities(self, trading_days: int = 252) -> npt.NDArray[np.float64]:
        """年化波动率。"""
        result: npt.NDArray[np.float64] = self.volatilities * float(np.sqrt(trading_days))
        return result

    def correlation(self) -> npt.NDArray[np.float64]:
        """相关系数矩阵。"""
        vols = self.volatilities
        mask = vols > 0
        corr = np.eye(self.n_assets)
        outer = np.outer(vols, vols)
        nonzero = outer > 0
        corr[nonzero] = self.matrix[nonzero] / outer[nonzero]
        corr[~mask, :] = 0.0
        corr[:, ~mask] = 0.0
        for i in range(self.n_assets):
            corr[i, i] = 1.0 if mask[i] else 0.0
        return corr


def pairwise_aligned_returns(
    returns_by_ticker: dict[str, npt.NDArray[np.float64]],
    min_overlap: int = MIN_OBS_FOR_FULL_COVARIANCE,
) -> tuple[list[str], npt.NDArray[np.float64]]:
    """对齐多标的收益率序列,返回 (tickers, matrix[T, N])。

    缺数标的(有效观测 < min_overlap)被**排除**,而不是填充零或插值。
    这避免了"因缺数静默放大其他标的权重"的风险。
    """
    if not returns_by_ticker:
        raise CovarianceError("收益率字典为空")

    max_len = max(len(r) for r in returns_by_ticker.values())
    if max_len < min_overlap:
        raise CovarianceError(
            f"最长序列仅 {max_len} 个观测,不足 {min_overlap}"
        )

    valid_tickers: list[str] = []
    for ticker, rets in returns_by_ticker.items():
        if len(rets) >= min_overlap:
            valid_tickers.append(ticker)

    if not valid_tickers:
        raise CovarianceError(
            f"无标的有效观测数 >= {min_overlap};所有标的被排除"
        )

    valid_tickers.sort()
    n = len(valid_tickers)

    aligned = np.full((max_len, n), np.nan)
    for col, ticker in enumerate(valid_tickers):
        rets = np.asarray(returns_by_ticker[ticker], dtype=np.float64)
        offset = max_len - len(rets)
        aligned[offset:, col] = rets

    mask = ~np.isnan(aligned).any(axis=1)
    clean = aligned[mask]

    if clean.shape[0] < min_overlap:
        raise CovarianceError(
            f"对齐后仅 {clean.shape[0]} 个共同观测,不足 {min_overlap}"
        )

    return valid_tickers, clean


def _ledoit_wolf_target_correlation(
    sample_cov: npt.NDArray[np.float64],
    n_samples: int,
) -> tuple[npt.NDArray[np.float64], float]:
    """Ledoit-Wolf 常数相关系数收缩目标。

    返回 (target_matrix, shrinkage_intensity)。

    参考:Ledoit & Wolf (2004) "Honey, I Shrunk the Sample Covariance Matrix."
    """
    n_assets = sample_cov.shape[0]
    std = np.sqrt(np.diag(sample_cov))
    std_safe = np.where(std > 0, std, 1.0)
    outer_std = np.outer(std_safe, std_safe)
    scratch = sample_cov / outer_std
    np.fill_diagonal(scratch, 1.0)

    k_bar = scratch.mean()
    target = np.full((n_assets, n_assets), k_bar)
    np.fill_diagonal(target, 1.0)
    np.multiply(target, outer_std, out=target)

    # std_safe 的正值来自方差开方, 其余取 1。乘积恒为正, 原先的
    # outer_std > 0 选择全矩阵。按原布尔索引的行序做同一浮点归约。
    np.subtract(sample_cov, target, out=scratch)
    np.square(scratch, out=scratch)
    sum_var_diff = np.sum(scratch.ravel(order="C")) / n_samples

    if np.all(std > 0):
        # 相邻对角元素之间有 n 个非对角元素。按行序取这些片段,
        # 与布尔索引去掉对角元素的次序相同。
        segments = (n_assets - 1, n_assets + 1)
        entries = sample_cov.ravel(order="C")[1:].reshape(segments)[:, :-1]
        products = outer_std.ravel()[1:].reshape(segments)[:, :-1]
        r_ij = entries / products
    else:
        np.multiply.outer(std, std, out=outer_std)
        off_diag_valid = outer_std > 0
        np.fill_diagonal(off_diag_valid, False)
        r_ij = sample_cov[off_diag_valid]
        r_ij /= outer_std[off_diag_valid]

    r_ij -= k_bar ** 2
    np.square(r_ij, out=r_ij)
    sum_bar = np.sum(r_ij.ravel(order="C")) / n_samples

    denom = sum_var_diff + sum_bar
    if denom <= 0:
        return target, 0.0

    shrinkage = float(min(1.0, max(0.0, sum_var_diff / denom)))

    return target, shrinkage


def estimate_covariance(
    returns_by_ticker: dict[str, npt.NDArray[np.float64]],
    *,
    min_observations: int = MIN_OBS_FOR_FULL_COVARIANCE,
    use_trace_error_bound: bool = False,
) -> CovarianceEstimate:
    """Ledoit-Wolf 收缩协方差估计。

    步骤:
    1. 对齐收益率序列,排除有效观测不足的标的。
    2. 计算样本协方差矩阵 S。
    3. 构造常数相关系数目标矩阵 F。
    4. 计算最优收缩强度 delta = pi / gamma(Ledoit-Wolf 2004)。
    5. 返回 delta*F + (1-delta)*S。

    当窗口内有效样本不足时,delta -> 1.0,避免不稳定矩阵导致极端权重。
    """
    tickers, aligned = pairwise_aligned_returns(
        returns_by_ticker, min_overlap=min_observations
    )

    n_samples, n_assets = aligned.shape

    if n_assets == 1:
        var = float(np.var(aligned[:, 0], ddof=1)) if n_samples > 1 else 0.0
        return CovarianceEstimate(
            matrix=np.array([[var]], dtype=np.float64),
            tickers=tickers,
            shrinkage=1.0,
            n_observations=n_samples,
        )

    sample_cov = np.cov(aligned, rowvar=False, ddof=1)
    target, shrinkage = _ledoit_wolf_target_correlation(sample_cov, n_samples)
    if n_samples < min_observations * 2:
        extra = 1.0 - (n_samples - min_observations) / min_observations
        extra = float(max(0.0, min(1.0, extra)))
        shrinkage = min(1.0, shrinkage + extra * (1.0 - shrinkage))

    np.multiply(target, shrinkage, out=target)
    np.multiply(sample_cov, 1.0 - shrinkage, out=sample_cov)
    np.add(target, sample_cov, out=target)
    return _estimate_from_covariance_matrix(
        target,
        tickers=tickers,
        shrinkage=shrinkage,
        n_observations=n_samples,
        use_trace_error_bound=use_trace_error_bound,
    )


def _estimate_from_covariance_matrix(
    matrix: npt.NDArray[np.float64],
    *,
    tickers: list[str],
    shrinkage: float,
    n_observations: int,
    method: str = "ledoit_wolf",
    use_trace_error_bound: bool = False,
) -> CovarianceEstimate:
    repaired, certified = _repair_covariance(
        matrix, PSD_MIN_EIGENVALUE, use_trace_error_bound=use_trace_error_bound,
    )
    estimate = CovarianceEstimate(repaired, tickers, shrinkage, n_observations, method)
    if certified:
        estimate._remember_positive_definite_certificate(repaired)
    return estimate


def _has_positive_definite_margin(
    matrix: npt.NDArray[np.float64], min_eigenvalue: float,
    *, use_trace_error_bound: bool = False,
) -> bool:
    """只确认最小特征值明显高于门槛。边界交给原特征值求解。"""
    size = matrix.shape[0]
    if size < 64 or matrix.dtype != np.float64:
        return False
    diagonal = matrix.diagonal()
    if not np.isfinite(diagonal).all() or float(diagonal.min()) <= min_eigenvalue:
        return False
    if use_trace_error_bound:
        return _verify_positive_definite(matrix, diagonal, min_eigenvalue)
    # 历史清单保留原来对移位、求和及谱分解舍入采用的余量。
    with np.errstate(over="ignore"):
        trace = float(diagonal.sum())
    shift = min_eigenvalue + 32 * np.finfo(np.float64).eps * (size + 1) * trace
    if not np.isfinite(shift) or float(diagonal.min()) <= shift:
        return False
    if not np.isfinite(matrix).all():
        return False

    shifted = matrix.copy(order="C")
    shifted.flat[::size + 1] -= shift
    return _cholesky_has_positive_pivots(shifted)


def _trace_shifted_diagonal(
    diagonal: npt.NDArray[np.float64], threshold: float | npt.NDArray[np.float64],
) -> npt.NDArray[np.float64]:
    # Rump (2006) 的推论 2.4 和第 3 节稠密界 I。单位舍入为 eps/2。
    # eps*(n+1)*trace 上界 gamma_(n+1)/(1-gamma_(n+1))*trace 与迹的舍入
    # (n*eps <= 1/8)。用最小正常数覆盖次正规数及设备下溢。
    float64 = np.finfo(np.float64)
    size = diagonal.size
    trace_roundoff = float64.eps * (size + 1)
    underflow = 6 * size * (2 * size + float(diagonal.max())) * float64.tiny
    with np.errstate(over="ignore"):
        margin = trace_roundoff * float(diagonal.sum()) + underflow
        shift = np.nextafter(threshold + margin, np.inf)
        return np.asarray(np.nextafter(diagonal - shift, -np.inf), dtype=np.float64)


def _verify_positive_definite(
    matrix: npt.NDArray[np.float64],
    diagonal: npt.NDArray[np.float64],
    threshold: float,
) -> bool:
    size = diagonal.size
    if np.finfo(np.float64).eps * (size + 1) > 0.125 or not np.isfinite(matrix).all():
        return False
    shifted_diagonal = _trace_shifted_diagonal(diagonal, threshold)
    shifted = matrix.copy(order="C")
    if np.all(shifted_diagonal > 0.0):
        shifted.flat[::size + 1] = shifted_diagonal
        if _cholesky_has_positive_pivots(shifted):
            return True

    # 正对角合同缩放保留正定性。用二的幂只放大低方差坐标以避免
    # 产生额外舍入或下溢。对角阈值也按每列的缩放平方变换。
    _, diagonal_exponents = np.frexp(diagonal)
    exponents = np.clip(-diagonal_exponents // 2, 0, 32)
    if not exponents.any():
        return False
    scales = np.ldexp(np.ones_like(diagonal), exponents)
    squared_scales = np.square(scales)
    with np.errstate(over="ignore", invalid="ignore"):
        scaled_diagonal = _trace_shifted_diagonal(
            diagonal * squared_scales, threshold * squared_scales,
        )
        if not np.all(scaled_diagonal > 0.0):
            return False
        np.multiply(matrix, scales, out=shifted)
        np.multiply(shifted, scales[:, np.newaxis], out=shifted)
    if not np.isfinite(shifted).all():
        return False
    shifted.flat[::size + 1] = scaled_diagonal
    from finboard_backtest.research_run.stage_timing import record_stage_timing

    started = perf_counter()
    verified = _cholesky_has_positive_pivots(shifted)
    stage = "covariance_scaled_certified" if verified else "covariance_scaled_inconclusive"
    record_stage_timing(stage, started)
    return verified


def _cholesky_has_positive_pivots(shifted: npt.NDArray[np.float64]) -> bool:
    device_result = cuda_cholesky_check(shifted)
    if device_result is not None:
        return device_result

    from finboard_backtest.research_run.stage_timing import record_stage_timing

    started = perf_counter()
    try:
        factor_diagonal = np.linalg.cholesky(shifted).diagonal()
    except np.linalg.LinAlgError:
        return False
    finally:
        record_stage_timing("covariance_cholesky_cpu", started)
    return bool(np.isfinite(factor_diagonal).all() and np.all(factor_diagonal > 0))


def _ensure_positive_definite(
    matrix: npt.NDArray[np.float64],
    *,
    min_eigenvalue: float = PSD_MIN_EIGENVALUE,
) -> npt.NDArray[np.float64]:
    """确保矩阵正定:对小特征值做 clipping。

    协方差矩阵在数值上可能因舍入误差而非正定(有微小负特征值),
    这里将所有 < min_eigenvalue 的特征值提升到 min_eigenvalue。
    """
    return _repair_covariance(matrix, min_eigenvalue)[0]


def _repair_covariance(
    matrix: npt.NDArray[np.float64], min_eigenvalue: float,
    *, use_trace_error_bound: bool = False,
) -> tuple[npt.NDArray[np.float64], bool]:
    """返回对称矩阵和可复用的保守正定证明。"""
    sym = (matrix + matrix.T) / 2.0
    if _has_positive_definite_margin(sym, min_eigenvalue, use_trace_error_bound=use_trace_error_bound):
        return sym, True
    from finboard_backtest.research_run.stage_timing import record_stage_timing

    started = perf_counter()
    try:
        eigenvalues, eigenvectors = np.linalg.eigh(sym)
    finally:
        record_stage_timing("covariance_eigh", started)

    if eigenvalues.min() >= min_eigenvalue:
        return sym, False

    started = perf_counter()
    try:
        clipped = np.maximum(eigenvalues, min_eigenvalue)
        # 乘对角矩阵只缩放各列。全为有限非零值时, 单个乘积加零
        # 与直接缩放逐位一致。零值保留原矩阵乘法的有符号零行为。
        scaled = eigenvectors * clipped
        if np.count_nonzero(scaled) == scaled.size and np.isfinite(scaled).all():
            result = scaled @ eigenvectors.T
        else:
            del scaled
            result = eigenvectors @ np.diag(clipped) @ eigenvectors.T
        return np.array((result + result.T) / 2.0, dtype=np.float64), False
    finally:
        record_stage_timing("covariance_clip", started)


__all__ = [
    "DEFAULT_LOOKBACK_DAYS",
    "MIN_OBS_FOR_FULL_COVARIANCE",
    "PSD_MIN_EIGENVALUE",
    "CovarianceError",
    "CovarianceEstimate",
    "estimate_covariance",
    "pairwise_aligned_returns",
]
