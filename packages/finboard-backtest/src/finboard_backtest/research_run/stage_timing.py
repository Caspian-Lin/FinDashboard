"""研究运行决策装载与协方差的非产物计时。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from time import perf_counter, thread_time

from finboard_backtest.research_run.contracts import JsonValue


class _StageTimings:
    def __init__(self) -> None:
        self._data: dict[str, tuple[int, float]] = {}
        self._thread_cpu: dict[str, float] = {}
        self._lock = Lock()

    def record(
        self, stage: str, elapsed_seconds: float, thread_cpu_seconds: float | None,
    ) -> None:
        with self._lock:
            count, total = self._data.get(stage, (0, 0.0))
            self._data[stage] = (count + 1, total + elapsed_seconds)
            if thread_cpu_seconds is not None:
                self._thread_cpu[stage] = self._thread_cpu.get(stage, 0.0) + thread_cpu_seconds

    def as_dict(self) -> dict[str, JsonValue]:
        """汇总各调用的耗时,预取时多个调用可同时计时。"""
        with self._lock:
            result: dict[str, JsonValue] = {}
            for name, (count, seconds) in self._data.items():
                summary: dict[str, JsonValue] = {
                    "calls": count, "cumulative_seconds": round(seconds, 6),
                }
                if name in self._thread_cpu:
                    summary["cumulative_thread_cpu_seconds"] = round(self._thread_cpu[name], 6)
                result[name] = summary
            return result


_timings: ContextVar[_StageTimings | None] = ContextVar("research_stage_timings", default=None)
job_load_progress: ContextVar[Callable[[int, int | None, str | None], Awaitable[None]] | None] = (
    ContextVar("research_job_load_progress", default=None)
)


@contextmanager
def collect_stage_timings() -> Iterator[_StageTimings]:
    timings = _StageTimings()
    token = _timings.set(timings)
    try:
        yield timings
    finally:
        _timings.reset(token)


def record_stage_timing(stage: str, started: float, *, cpu_started: float | None = None) -> None:
    timings = _timings.get()
    if timings is not None:
        elapsed = perf_counter() - started
        cpu_elapsed = None if cpu_started is None else thread_time() - cpu_started
        timings.record(stage, elapsed, cpu_elapsed)


@contextmanager
def measure_stage(stage: str) -> Iterator[None]:
    """计时同步阶段,同时记录执行线程实际占用 CPU 的时间。"""
    if _timings.get() is None:
        yield
        return
    started, cpu_started = perf_counter(), thread_time()
    try:
        yield
    finally:
        record_stage_timing(stage, started, cpu_started=cpu_started)
