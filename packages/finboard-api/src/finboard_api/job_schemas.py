"""统一后台任务队列 API 契约(issue #117 / #142)。

命名约定:无 ``XxxCreate`` 后缀,用 ``XxxIn`` / ``XxxOut`` / ``XxxUpdate``。
API 只负责创建 / 查询 / 请求取消,不在 HTTP 请求内执行任务(由独立 worker 进程承接)。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from finboard_backtest.research_run.runner import DECISION_STAGE_COUNT, research_run_work_total

_DECISION_PHASE = re.compile(r"research_run:([a-z_]+)#(\d+)@(\d{4}-\d{2}-\d{2})")
_LOAD_PHASE = re.compile(r"research_run:decision_load \d+/(\d+)")


class JobIn(BaseModel):
    """提交一个后台任务。本期仅 ``echo`` kind 用于自检;业务 kind 由 #143/#144 启用。"""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1, max_length=32)
    queue: str = Field(default="default", min_length=1, max_length=32)
    idempotency_key: str = Field(min_length=8, max_length=128)
    payload: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(default=0, ge=-1000, le=1000)
    max_attempts: int = Field(default=3, ge=1, le=10)
    requested_by: str = Field(min_length=1, max_length=128)


class ResearchJobProgress(BaseModel):
    decisions_done: int
    decisions_total: int | None
    decision_index: int | None = None
    decision_date: str | None = None
    decision_stage: str | None = None
    stages_per_decision: int = DECISION_STAGE_COUNT


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    job_id: str
    kind: str
    queue: str
    status: str
    priority: int
    payload: dict[str, Any]
    payload_checksum: str
    idempotency_key: str
    progress_total: int | None
    progress_done: int
    phase: str | None
    result_ref: str | None
    error_code: str | None
    error_summary: str | None
    attempt: int
    max_attempts: int
    worker_id: str | None
    heartbeat_at: datetime | None
    lease_until: datetime | None
    requested_by: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    # 归档时间(issue #221);默认 None=未归档(兼容 archived_at 之前的行 / mock)。
    archived_at: datetime | None = None
    updated_at: datetime
    # job 级耗时/IO 聚合(issue #383):{"execute_elapsed_seconds", "parquet_reads"}
    # ,worker 收口时写入;NULL=旧行 / 未走到收口 / mock。默认 None 兼容无该列的
    # 测试桩(from_attributes 对缺失属性回退默认值)。
    timing: dict[str, Any] | None = None
    # 关联 research_runs 的状态(issue #306):kind=research_run 且单查
    # ``GET /api/jobs/{id}`` 时服务端填充(查不到关联 run 为 None);列表与写
    # 端点不 join,恒为 None。让「run interrupted 但 job 仍 running」的两表
    # 不一致一眼可见。
    run_status: str | None = None
    research_progress: ResearchJobProgress | None = None

    @model_validator(mode="after")
    def _attach_research_progress(self) -> JobOut:
        if self.kind != "research_run":
            return self
        units = self.progress_total or 0
        decisions, remainder = divmod(units, DECISION_STAGE_COUNT)
        current = self.phase or ""
        load = _LOAD_PHASE.fullmatch(current)
        # 旧任务的阶段总数随着执行增长,不能用来估计计划期数。已成功的旧报告
        # 总量为 13N+1。处于旧加载阶段的行仍可从完整日历的 N 恢复总量。
        decisions_total = None
        if units == research_run_work_total(decisions) or (self.status == "succeeded" and remainder == 1):
            decisions_total = decisions
        elif load is not None:
            decisions_total = int(load[1])
            units = research_run_work_total(decisions_total)
        self.progress_total = units if decisions_total is not None else None
        step = _DECISION_PHASE.fullmatch(current)
        self.research_progress = ResearchJobProgress(
            decisions_done=self.progress_done // DECISION_STAGE_COUNT,
            decisions_total=decisions_total,
            decision_index=int(step[2]) if step else None,
            decision_date=step[3] if step else None,
            decision_stage=step[1] if step else None,
        )
        return self


class JobUpdate(BaseModel):
    """保留给未来管理接口(重新入队 / 改优先级);本期 cancel 端点不使用 body。"""

    model_config = ConfigDict(extra="forbid")


class JobCancelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=256)


class JobArchiveIn(BaseModel):
    """批量归档过滤条件(issue #221)。全部可选;默认归档全部未归档终态任务中
    最旧的 ``limit`` 条。``statuses`` 只接受终态子集(路由层校验)。"""

    model_config = ConfigDict(extra="forbid")

    kinds: list[str] | None = None
    statuses: list[str] | None = None
    queues: list[str] | None = None
    finished_before: datetime | None = None
    limit: int = Field(default=100, ge=1, le=1000)


class JobArchiveResult(BaseModel):
    """批量归档回执(issue #206 精神:只回计数,不回全量任务列表)。"""

    archived_count: int


# ---- 诊断重放(火焰图)REST 服务化(issue #373;CLI 见 #383) ----


class FlamegraphReplayResultOut(BaseModel):
    """诊断重放终态(``job-replay-exec`` 落盘 ``result.json`` 的摘要)。"""

    status: str
    result_ref: str | None = None
    error_code: str | None = None
    error_summary: str | None = None


class FlamegraphSessionOut(BaseModel):
    """一个诊断会话(产物目录 ``<job_id>-<时间戳>`` 的服务端视图)。

    ``status``:``running`` = 本进程句柄存活;``done`` = flamegraph.svg 已生成;
    ``failed`` = 句柄已退出但无 svg(采样失败);``orphaned`` = 服务重启丢失
    句柄且尚无完整产物(重放为分离进程,完成后状态自愈为 done)。
    """

    session_id: str
    status: Literal["running", "done", "failed", "orphaned"]
    meta: dict[str, Any] | None = None
    timing: dict[str, Any] | None = None
    result: FlamegraphReplayResultOut | None = None


class FlamegraphStartOut(BaseModel):
    """触发诊断的 202 回执(前端拿 session_id 轮询)。"""

    session: FlamegraphSessionOut


class FlamegraphMetaOut(BaseModel):
    """诊断重放能力表:放行 kind → 重放副作用说明 / 拒绝 kind → 原因。

    前端用于按钮置灰 tooltip 与触发前确认弹窗的副作用明示文案。
    """

    replayable_kinds: dict[str, str]
    rejected_kinds: dict[str, str]


__all__ = [
    "FlamegraphMetaOut",
    "FlamegraphReplayResultOut",
    "FlamegraphSessionOut",
    "FlamegraphStartOut",
    "JobArchiveIn",
    "JobArchiveResult",
    "JobCancelIn",
    "JobIn",
    "JobOut",
    "JobUpdate",
]
