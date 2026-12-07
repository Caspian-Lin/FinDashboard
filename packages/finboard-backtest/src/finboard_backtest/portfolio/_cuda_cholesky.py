"""可选 CUDA Cholesky。设备只返回正定证明, 不产生组合输入数据。"""

from __future__ import annotations

import ctypes
import os
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import perf_counter

import numpy as np
import numpy.typing as npt
import structlog

_logger = structlog.get_logger(__name__)
_MIN_CUDA_ASSETS = 2048
_CUDA_ENV = "FINBOARD_COVARIANCE_CUDA_BIN"
_cuda_lock = Lock()
_unavailable: set[str] = set()

_HOST_TO_DEVICE = 1
_DEVICE_TO_HOST = 2
_CUBLAS_UPPER = 1

_Pointer = ctypes.c_void_p
_Int = ctypes.c_int
_Size = ctypes.c_size_t
_DOUBLE_BYTES = ctypes.sizeof(ctypes.c_double)


class _CudaError(RuntimeError):
    pass


def _checked(
    library: ctypes.CDLL, name: str, *argtypes: type,
) -> Callable[..., None]:
    function = getattr(library, name)
    function.argtypes = list(argtypes)
    function.restype = _Int

    def call(*args: object) -> None:
        status = function(*args)
        if status:
            raise _CudaError(f"{name} returned {status}")

    return call


class _CudaCholesky:
    def __init__(self, bin_dir: str) -> None:
        self._bin_dir = Path(bin_dir)
        if not self._bin_dir.is_absolute():
            raise _CudaError(f"{_CUDA_ENV} requires an absolute CUDA bin directory")

        # 在 Windows 上仅从显式配置的 CUDA 安装目录装载运行库。
        add_directory = getattr(os, "add_dll_directory", None)
        if add_directory is None:
            raise _CudaError("CUDA DLL loading requires Windows")
        self._add_directory: Callable[[str], AbstractContextManager[object]] = add_directory
        with self._add_directory(str(self._bin_dir)):
            runtime = ctypes.CDLL(str(self._bin_dir / "cudart64_12.dll"))
            solver = ctypes.CDLL(str(self._bin_dir / "cusolver64_11.dll"))

        self._malloc = _checked(runtime, "cudaMalloc", ctypes.POINTER(_Pointer), _Size)
        self._free = _checked(runtime, "cudaFree", _Pointer)
        self._copy = _checked(runtime, "cudaMemcpy", _Pointer, _Pointer, _Size, _Int)
        self._copy_2d = _checked(
            runtime, "cudaMemcpy2D", _Pointer, _Size, _Pointer, _Size, _Size, _Size, _Int,
        )
        self._create = _checked(solver, "cusolverDnCreate", ctypes.POINTER(_Pointer))
        self._destroy = _checked(solver, "cusolverDnDestroy", _Pointer)
        self._potrf_buffer = _checked(
            solver, "cusolverDnDpotrf_bufferSize", _Pointer, _Int, _Int, _Pointer, _Int,
            ctypes.POINTER(_Int),
        )
        self._potrf = _checked(
            solver, "cusolverDnDpotrf",
            _Pointer, _Int, _Int, _Pointer, _Int, _Pointer, _Int, _Pointer,
        )

    def _device_buffer(self, resources: ExitStack, size: int) -> ctypes.c_void_p:
        buffer = _Pointer()
        self._malloc(ctypes.byref(buffer), size)
        resources.callback(self._free, buffer)
        return buffer

    def check(self, shifted: npt.NDArray[np.float64]) -> bool:
        size = shifted.shape[0]
        handle, workspace_size, info = _Pointer(), _Int(), _Int()
        diagonal = np.empty(size, dtype=np.float64)

        with ExitStack() as resources:
            resources.enter_context(self._add_directory(str(self._bin_dir)))
            self._create(ctypes.byref(handle))
            resources.callback(self._destroy, handle)
            matrix = self._device_buffer(resources, shifted.nbytes)
            self._copy(matrix, shifted.ctypes.data, shifted.nbytes, _HOST_TO_DEVICE)

            # cuSOLVER 按列读取 C-order 输入时, 转置矩阵的上三角
            # 正好是 NumPy 按默认约定使用的原矩阵下三角。
            self._potrf_buffer(
                handle, _CUBLAS_UPPER, size, matrix, size, ctypes.byref(workspace_size),
            )
            workspace = self._device_buffer(resources, workspace_size.value * _DOUBLE_BYTES)
            device_info = self._device_buffer(resources, ctypes.sizeof(_Int))
            self._potrf(
                handle, _CUBLAS_UPPER, size, matrix, size, workspace,
                workspace_size.value, device_info,
            )
            self._copy(ctypes.byref(info), device_info, ctypes.sizeof(_Int), _DEVICE_TO_HOST)
            if info.value < 0:
                raise _CudaError(f"cusolverDnDpotrf invalid argument {-info.value}")
            if info.value > 0:
                return False
            self._copy_2d(
                diagonal.ctypes.data, _DOUBLE_BYTES,
                matrix, (size + 1) * _DOUBLE_BYTES, _DOUBLE_BYTES, size, _DEVICE_TO_HOST,
            )
            return bool(np.isfinite(diagonal).all() and np.all(diagonal > 0.0))


@lru_cache(maxsize=1)
def _backend(bin_dir: str) -> _CudaCholesky:
    return _CudaCholesky(bin_dir)


def cuda_cholesky_check(shifted: npt.NDArray[np.float64]) -> bool | None:
    """受信任 Worker 的快速证明。None 表示设备不可用或未启用。"""
    bin_dir = os.environ.get(_CUDA_ENV)
    if not bin_dir or sys.platform != "win32":
        return None
    if (
        shifted.ndim != 2
        or len(shifted) < _MIN_CUDA_ASSETS
        or shifted.shape[0] != shifted.shape[1]
        or shifted.dtype != np.float64
        or not shifted.flags.c_contiguous
    ):
        return None

    from finboard_backtest.research_run.stage_timing import record_stage_timing

    started = perf_counter()
    with _cuda_lock:
        if bin_dir in _unavailable:
            record_stage_timing("covariance_cuda_unavailable", started)
            return None
        try:
            certified = _backend(bin_dir).check(shifted)
        except (AttributeError, OSError, _CudaError) as exc:
            _unavailable.add(bin_dir)
            _logger.warning("portfolio.cuda_cholesky_unavailable", error=str(exc))
            record_stage_timing("covariance_cuda_unavailable", started)
            return None
    phase = "covariance_cuda_certified" if certified else "covariance_cuda_inconclusive"
    record_stage_timing(phase, started)
    return certified
