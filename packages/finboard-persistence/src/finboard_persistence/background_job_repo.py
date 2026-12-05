"""统一后台任务队列仓储(issue #117 / #142)。

仿 :mod:`finboard_persistence.research_run_repo` 的状态机 + 幂等模式,
核心扩展是 ``claim_next`` —— 用 PostgreSQL ``FOR UPDATE SKIP LOCKED`` 让
多个 worker 进程安全地从同一队列领取任务而不重复执行。

仓储管理独立调度表,并对账关联的研究运行。实盘订单、成交、持仓和审计表在研究域之外。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, case, desc, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_persistence.models import (
    BackgroundJobModel,
    ResearchAuditEventModel,
    ResearchRunArtifactModel,
    ResearchRunModel,
    ResearchTopicLinkModel,
)
from finboard_shared.background_jobs import (
    ARCHIVE_FILTER_VALUES,
    TERMINAL_STATUSES,
    BackgroundJobStatus,
)

#: claim_next 事务级 advisory lock 的固定 key(issue #286)。任意 int64 常量,
#: 只要求全库唯一语义 —— 所有 claimer 在「running 计数 + SKIP LOCKED 领取」
#: 临界区前先取同一把锁,把 max_per_kind 的跨进程全局性从「计数快照」升级为
#: 「临界区串行化」,堵住并发 claimer 双双通过计数检查的 TOCTOU 竞态。
_CLAIM_ADVISORY_LOCK_KEY = 0x46696E44  # "FinD"

#: phase 写入上限(issue #348):与 ``background_jobs.phase`` 列宽(迁移
#: d4e5f6a7b8c9 加宽至 256)一致。超长完成语在收尾写 phase 时曾触发
#: ``StringDataRightTruncation``,把实际已完成的任务误报 failed —— 列加宽
#: 之外,``update_progress`` 写入前再按此上限硬截兜底,防未来更长的文案
#: 复发。phase 是短标签,就地截断即可;error_summary 的保头保尾截断见
#: ``finboard_backtest.background_jobs.contracts.truncate_summary``(#263,
#: persistence 不反向依赖 backtest,故不共用)。
_PHASE_MAX_LENGTH = 256
_ACTIVE_RUN_STATUSES = ("queued", "running", "interrupted")
_MAX_ATTEMPT_HISTORY = 20


def _record_research_attempt(
    row: BackgroundJobModel, now: datetime, *, timing: dict[str, object] | None = None,
) -> None:
    if row.kind != "research_run" or row.attempt < 1:
        return
    previous = (row.timing or {}).get("attempt_history")
    history = [
        item for item in previous if isinstance(item, dict) and item.get("attempt") != row.attempt
    ] if isinstance(previous, list) else []
    history.append({
        "attempt": row.attempt,
        "status": row.status,
        "error_code": row.error_code,
        "error_summary": row.error_summary,
        "phase": row.phase,
        "progress_done": row.progress_done,
        "finished_at": now.isoformat(),
        "timing": timing,
    })
    row.timing = {**(timing or row.timing or {}), "attempt_history": history[-_MAX_ATTEMPT_HISTORY:]}


class BackgroundJobPersistenceConflictError(RuntimeError):
    """数据库中的幂等内容或状态与请求冲突。"""


#: 幂等键「可被同键新建取代」的死状态(issue #371)。failed/cancelled 是状态机
#: 永不回访的终态:同 payload 重试不再返回尸体,而是新建 job(此前同参数重试
#: 被失败记录以 conflict 挡死,修复后的任务无法重新入队)。succeeded 仍返回旧
#: 记录(幂等命中;对内容寻址的 factor_series_build 即缓存命中);interrupted
#: 保留单行语义(lease 回收自动重排与 #305 replay 通道依赖它)。
_RECREATABLE_STATUSES = frozenset(
    {BackgroundJobStatus.FAILED.value, BackgroundJobStatus.CANCELLED.value}
)


def _activity_filters(
    topic_id: str | None, request_source: str | None,
    created_from: datetime | None, created_before: datetime | None,
) -> list[ColumnElement[bool]]:
    """按已登记课题关联及声明的请求来源筛选。"""
    conditions: list[ColumnElement[bool]] = []
    job = BackgroundJobModel
    link = ResearchTopicLinkModel
    if topic_id is not None:
        conditions.append(select(link.id).where(
            link.topic_id == topic_id,
            or_(
                link.job_id == job.job_id,
                (link.entity_type == "research_run")
                & (link.entity_id == job.payload["run_id"].as_string()),
            ),
        ).exists())
    if request_source is not None:
        actor = job.requested_by
        sources = {
            "web": or_(actor.in_(["api", "user:api"]), actor.ilike("api:%"), actor.ilike("web:%")),
            "mcp": or_(actor.in_(["mcp", "agent"]), actor.ilike("agent:%"), actor.ilike("mcp:%")),
            "worker": actor.ilike("worker:%"),
        }
        conditions.append(~or_(*sources.values()) if request_source == "other" else sources[request_source])
    if created_from is not None:
        conditions.append(job.created_at >= created_from)
    if created_before is not None:
        conditions.append(job.created_at < created_before)
    return conditions


class BackgroundJobRepository:
    """``background_jobs`` 表的读写入口;``__init__`` 只持有 session,不自己 commit。

    遵循现有约定(见 ``research_run_repo.py``):调用方负责 commit / rollback,
    本仓储只在事务内 ``flush`` 让行可见并占据行锁。``checkpoint()`` 提供给
    worker 在每轮领取 / 心跳后显式提交。
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def checkpoint(self) -> None:
        await self._session.commit()

    # ------------------------------------------------------------------ create
    async def create_or_get(
        self,
        *,
        job_id: str,
        idempotency_key: str,
        kind: str,
        queue: str,
        status: str,
        priority: int,
        payload: dict[str, object],
        payload_checksum: str,
        max_attempts: int,
        requested_by: str,
    ) -> tuple[BackgroundJobModel, bool]:
        """幂等创建。同 idempotency_key 的活跃任务已存在则返回旧记录
        (created=False);旧记录为 failed/cancelled 死行时放行同键新建
        (issue #371,同参数重试不再被失败尸体挡死)。"""

        existing = await self.get_by_idempotency_key(idempotency_key)
        if existing is None:
            existing = await self.get(job_id)
        if existing is not None:
            if existing.payload_checksum != payload_checksum:
                raise BackgroundJobPersistenceConflictError(
                    "相同 job_id/idempotency_key 对应不同 payload"
                )
            if existing.status not in _RECREATABLE_STATUSES:
                return existing, False
            # failed/cancelled 死行:部分唯一索引只约束活跃行,落新行。
        row = BackgroundJobModel(
            job_id=job_id,
            idempotency_key=idempotency_key,
            kind=kind,
            queue=queue,
            status=status,
            priority=priority,
            payload=payload,
            payload_checksum=payload_checksum,
            max_attempts=max_attempts,
            requested_by=requested_by,
        )
        try:
            async with self._session.begin_nested():
                self._session.add(row)
                await self._session.flush()
            return row, True
        except IntegrityError:
            existing = await self.get_by_idempotency_key(idempotency_key)
            if existing is None:
                existing = await self.get(job_id)
            if (
                existing is None
                or existing.status in _RECREATABLE_STATUSES
            ):
                # 部分唯一索引只可能撞活跃行;查不到活跃行说明是 job_id
                # 冲突等异常,原样上抛。
                raise
            if existing.payload_checksum != payload_checksum:
                raise BackgroundJobPersistenceConflictError(
                    "并发创建命中相同身份但 payload 不同"
                ) from None
            return existing, False

    # -------------------------------------------------------------------- read
    async def get(
        self, job_id: str, *, for_update: bool = False
    ) -> BackgroundJobModel | None:
        stmt = select(BackgroundJobModel).where(BackgroundJobModel.job_id == job_id)
        if for_update:
            # 调用方可能先读过同一行以建立审计上下文。获得锁后须用数据库
            # 当前状态更新 ORM 快照, 避免覆盖并发终态。
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def read_execution_state(
        self, job_id: str, *, for_update: bool = False
    ) -> tuple[str | None, int, str] | None:
        """查询 worker 观察取消和核对属主所需的列。"""
        stmt = select(
            BackgroundJobModel.worker_id,
            BackgroundJobModel.attempt,
            BackgroundJobModel.status,
        ).where(BackgroundJobModel.job_id == job_id)
        if for_update:
            stmt = stmt.with_for_update()
        row = (await self._session.execute(stmt)).one_or_none()
        return None if row is None else row._tuple()

    async def get_by_idempotency_key(
        self, idempotency_key: str
    ) -> BackgroundJobModel | None:
        """按幂等键取「当前」任务(#371):活跃行优先,其余取创建时间最新。

        死行(failed/cancelled)放行同键新建后,同键可能有多行 —— 查询语义
        固定为:活跃行(含 succeeded/interrupted)优先,无活跃行时取最新的
        死行。
        """
        stmt = (
            select(BackgroundJobModel)
            .where(BackgroundJobModel.idempotency_key == idempotency_key)
            .order_by(
                case(
                    (BackgroundJobModel.status.in_(_RECREATABLE_STATUSES), 1),
                    else_=0,
                ),
                desc(BackgroundJobModel.created_at),
            )
            .limit(1)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_recent(
        self,
        *,
        kinds: Iterable[str] | None = None,
        statuses: Iterable[str] | None = None,
        queues: Iterable[str] | None = None,
        limit: int = 100,
        offset: int = 0,
        archived: str = "exclude",
        topic_id: str | None = None,
        request_source: str | None = None,
        created_from: datetime | None = None,
        created_before: datetime | None = None,
    ) -> list[BackgroundJobModel]:
        """最近任务列表(issue #221:``archived`` 维度过滤)。

        ``archived`` 取值见 ``ARCHIVE_FILTER_VALUES``:``exclude``(默认)只看
        未归档;``only`` 只看已归档;``all`` 不区分。归档行数据不删除,
        单查 ``get`` 不受此参数影响。``offset`` 供 REST 分页(issue #373):
        与 ``count_recent`` 同过滤条件配对使用。
        """

        if archived not in ARCHIVE_FILTER_VALUES:
            raise BackgroundJobPersistenceConflictError(
                f"未知归档过滤值: {archived}(合法 {sorted(ARCHIVE_FILTER_VALUES)})"
            )
        stmt = select(BackgroundJobModel)
        if archived == "only":
            stmt = stmt.where(BackgroundJobModel.archived_at.is_not(None))
        elif archived == "exclude":
            stmt = stmt.where(BackgroundJobModel.archived_at.is_(None))
        if kinds is not None:
            stmt = stmt.where(BackgroundJobModel.kind.in_(tuple(kinds)))
        if statuses is not None:
            stmt = stmt.where(BackgroundJobModel.status.in_(tuple(statuses)))
        if queues is not None:
            stmt = stmt.where(BackgroundJobModel.queue.in_(tuple(queues)))
        stmt = stmt.where(*_activity_filters(topic_id, request_source, created_from, created_before))
        stmt = stmt.order_by(
            BackgroundJobModel.created_at.desc(), BackgroundJobModel.id.desc()
        ).limit(limit)
        if offset:
            stmt = stmt.offset(offset)
        return list((await self._session.execute(stmt)).scalars().all())

    async def count_recent(
        self,
        *,
        kinds: Iterable[str] | None = None,
        statuses: Iterable[str] | None = None,
        queues: Iterable[str] | None = None,
        archived: str = "exclude",
        topic_id: str | None = None,
        request_source: str | None = None,
        created_from: datetime | None = None,
        created_before: datetime | None = None,
    ) -> int:
        """与 :meth:`list_recent` 同过滤条件的总行数(issue #373 分页 total)。"""

        if archived not in ARCHIVE_FILTER_VALUES:
            raise BackgroundJobPersistenceConflictError(
                f"未知归档过滤值: {archived}(合法 {sorted(ARCHIVE_FILTER_VALUES)})"
            )
        stmt = select(func.count()).select_from(BackgroundJobModel)
        if archived == "only":
            stmt = stmt.where(BackgroundJobModel.archived_at.is_not(None))
        elif archived == "exclude":
            stmt = stmt.where(BackgroundJobModel.archived_at.is_(None))
        if kinds is not None:
            stmt = stmt.where(BackgroundJobModel.kind.in_(tuple(kinds)))
        if statuses is not None:
            stmt = stmt.where(BackgroundJobModel.status.in_(tuple(statuses)))
        if queues is not None:
            stmt = stmt.where(BackgroundJobModel.queue.in_(tuple(queues)))
        stmt = stmt.where(*_activity_filters(topic_id, request_source, created_from, created_before))
        return int((await self._session.execute(stmt)).scalar_one())

    # --------------------------------------------------------------- transition
    async def transition(
        self,
        job_id: str,
        *,
        expected: frozenset[str],
        target: str,
        error_code: str | None = None,
        error_summary: str | None = None,
    ) -> BackgroundJobModel:
        """状态机转移。``expected`` 守卫当前状态;副作用设置 started_at / finished_at。

        ``expected`` 传空 frozenset 表示不校验当前状态(仅在 reclaim / recover 等
        强制回收场景使用,正常业务路径不要这么写)。
        """

        row = await self.get(job_id, for_update=True)
        if row is None:
            raise BackgroundJobPersistenceConflictError(f"后台任务不存在: {job_id}")
        if expected and row.status not in expected:
            raise BackgroundJobPersistenceConflictError(
                f"任务 {job_id} 当前状态 {row.status} 不在 {sorted(expected)}"
            )
        now = datetime.now(UTC)
        was_executing = row.status in (BackgroundJobStatus.RUNNING.value, BackgroundJobStatus.CANCEL_REQUESTED.value)
        row.status = target
        row.error_code = error_code
        row.error_summary = error_summary
        row.updated_at = now
        if target == BackgroundJobStatus.RUNNING.value and row.started_at is None:
            row.started_at = now
        if target in {
            BackgroundJobStatus.SUCCEEDED.value,
            BackgroundJobStatus.FAILED.value,
            BackgroundJobStatus.CANCELLED.value,
            BackgroundJobStatus.INTERRUPTED.value,
        }:
            row.finished_at = now
        if was_executing and target not in (BackgroundJobStatus.RUNNING.value, BackgroundJobStatus.CANCEL_REQUESTED.value):
            _record_research_attempt(row, now)
        await self._session.flush()
        return row

    # --------------------------------------------------------------- claim_next
    async def claim_next(
        self,
        *,
        worker_id: str,
        lease_until: datetime,
        queues: Sequence[str] | None = None,
        limit: int = 1,
        max_per_kind: Mapping[str, int] | None = None,
    ) -> list[BackgroundJobModel]:
        """用 ``FOR UPDATE SKIP LOCKED`` 领取 queued 任务,置 running + 写租约。

        多 worker 并发调用时,被其他事务锁住的行会被 ``SKIP LOCKED`` 跳过,
        因此同一任务不会被两个 worker 同时领取。``limit`` 允许一次领取多个
        以摊薄轮询成本(单 worker 主循环目前用 limit=1)。

        ``max_per_kind``(issue #144)按 ``kind`` 限制全局并发:统计当前
        ``running`` 任务按 kind 分组的计数,已达 / 超过上限的 kind 不领取。
        限额在两处生效(issue #286):(1) SQL 层 ``NOT IN`` 排除已超限 kind;
        (2) 逐行准入 —— 同一次 ``limit>1`` 领取内,某 kind 已领数 + 既有
        running 数达到上限时,该 kind 的后续行留在队列(不置 running),
        否则单次批量即可击穿上限(同批多行在同一次计数之后被领取)。
        空映射或 ``None`` 表示不限制。多 worker 全局一致(不依赖内存信号量)。

        并发正确性(issue #286):计数查询与行锁定是两条语句,并发 claimer
        在彼此提交前互相看不到对方的 running 行 —— 不加串行化时两个 claimer
        可各自通过计数检查并各领一个同 kind 任务(实测复现)。故在临界区前
        取事务级 ``pg_advisory_xact_lock``,把所有 claimer 的「计数 + 领取」
        串行化;锁随事务提交 / 回滚自动释放,claim→checkpoint 窗口为毫秒级,
        无可感知吞吐影响。非 PostgreSQL 方言(如测试用 sqlite)跳过。
        """

        bind = self._session.get_bind()
        if bind.dialect.name == "postgresql":
            await self._session.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": _CLAIM_ADVISORY_LOCK_KEY},
            )
        capped = {k: cap for k, cap in (max_per_kind or {}).items() if cap > 0}
        stmt = (
            select(BackgroundJobModel)
            .where(BackgroundJobModel.status == BackgroundJobStatus.QUEUED.value)
            .order_by(
                BackgroundJobModel.priority.desc(),
                BackgroundJobModel.created_at.asc(),
                BackgroundJobModel.id.asc(),
            )
            .with_for_update(skip_locked=True)
        )
        if queues:
            stmt = stmt.where(BackgroundJobModel.queue.in_(tuple(queues)))
        running_counts = await self._running_counts_by_kind(tuple(capped))
        over_limit_kinds = tuple(
            kind for kind, cap in capped.items() if running_counts.get(kind, 0) >= cap
        )
        if over_limit_kinds:
            stmt = stmt.where(BackgroundJobModel.kind.not_in(over_limit_kinds))
        stmt = stmt.limit(limit)
        rows = list((await self._session.execute(stmt)).scalars().all())
        now = datetime.now(UTC)
        admitted: dict[str, int] = {}
        claimed_rows: list[BackgroundJobModel] = []
        for row in rows:
            cap = capped.get(row.kind)
            if (
                cap is not None
                and running_counts.get(row.kind, 0) + admitted.get(row.kind, 0) >= cap
            ):
                # 同批内该 kind 已达上限:留在队列,不置 running(锁随事务释放)。
                continue
            admitted[row.kind] = admitted.get(row.kind, 0) + 1
            claimed_rows.append(row)
        for row in claimed_rows:
            row.status = BackgroundJobStatus.RUNNING.value
            row.worker_id = worker_id
            row.lease_until = lease_until
            row.heartbeat_at = now
            row.attempt += 1
            row.updated_at = now
            row.finished_at = None
            row.error_code = None
            row.error_summary = None
            if row.started_at is None:
                row.started_at = now
        await self._session.flush()
        return claimed_rows

    async def _running_counts_by_kind(self, kinds: tuple[str, ...]) -> dict[str, int]:
        """按 kind 统计当前 running 任务数(只统计传入的 kind)。

        用一条 ``GROUP BY kind`` 聚合查询,避免逐 kind 轮询。
        """

        if not kinds:
            return {}
        count_stmt = (
            select(
                BackgroundJobModel.kind,
                func.count(BackgroundJobModel.id),
            )
            .where(BackgroundJobModel.status.in_((
                BackgroundJobStatus.RUNNING.value, BackgroundJobStatus.CANCEL_REQUESTED.value,
            )))
            .where(BackgroundJobModel.kind.in_(kinds))
            .group_by(BackgroundJobModel.kind)
        )
        count_rows = (await self._session.execute(count_stmt)).all()
        return {row[0]: int(row[1]) for row in count_rows}

    # ---------------------------------------------------------------- progress
    async def update_progress(
        self,
        job_id: str,
        *,
        done: int,
        total: int | None = None,
        phase: str | None = None,
    ) -> BackgroundJobModel:
        """更新进度,强制 ``done`` 单调递增、不超 ``total``(复刻 FeatureSnapshotJob)。"""

        row = await self.get(job_id, for_update=True)
        if row is None:
            raise BackgroundJobPersistenceConflictError(f"后台任务不存在: {job_id}")
        if total is not None and total >= 0:
            row.progress_total = max(row.progress_total, total)
        ceiling = row.progress_total if row.progress_total else done
        row.progress_done = min(max(row.progress_done, done), ceiling) if ceiling else max(
            row.progress_done, done
        )
        if phase is not None:
            # issue #348:超长 phase 截断兜底,宁截标签不炸写库(任务被误报
            # failed 比丢一段展示文案严重得多)。
            row.phase = phase[:_PHASE_MAX_LENGTH]
        row.heartbeat_at = datetime.now(UTC)
        row.updated_at = row.heartbeat_at
        await self._session.flush()
        return row

    async def update_heartbeat(
        self,
        job_id: str,
        *,
        worker_id: str,
        lease_until: datetime,
    ) -> BackgroundJobModel | None:
        """worker 在执行期间周期性续约;返回 None 表示任务已不在 running。"""

        row = await self.get(job_id, for_update=True)
        if row is None:
            return None
        now = datetime.now(UTC)
        row.heartbeat_at = now
        row.lease_until = lease_until
        row.worker_id = worker_id
        row.updated_at = now
        await self._session.flush()
        return row

    # ---------------------------------------------------------- reclaim / cancel
    async def reclaim_stale(
        self, now: datetime, *, private_database_startup: bool = False,
        lease_active_seconds: float = 600.0,
    ) -> list[BackgroundJobModel]:
        """回收停止的 worker。已请求取消的任务进入取消终态。

        宿主确认原进程树已退出后, 可在私有数据库的网关开放前回收所有遗留
        租约。其他部署只回收已经过期的租约。旧记录缺少租约时以心跳判断。
        """

        stmt = (
            select(BackgroundJobModel)
            .where(
                BackgroundJobModel.status.in_(
                    (
                        BackgroundJobStatus.RUNNING.value,
                        BackgroundJobStatus.CANCEL_REQUESTED.value,
                    )
                ),
            )
            .with_for_update(skip_locked=True)
        )
        if not private_database_startup:
            heartbeat_cutoff = now - timedelta(seconds=max(lease_active_seconds, 0.0))
            stmt = stmt.where(or_(
                BackgroundJobModel.lease_until < now,
                and_(
                    BackgroundJobModel.lease_until.is_(None),
                    or_(
                        BackgroundJobModel.heartbeat_at.is_(None),
                        BackgroundJobModel.heartbeat_at < heartbeat_cutoff,
                    ),
                ),
            ))
        rows = list((await self._session.execute(stmt)).scalars().all())
        for row in rows:
            cancelled = row.status == BackgroundJobStatus.CANCEL_REQUESTED.value
            row.status = (
                BackgroundJobStatus.CANCELLED.value if cancelled
                else BackgroundJobStatus.INTERRUPTED.value
            )
            row.error_code = None if cancelled else "worker_interrupted"
            row.error_summary = None if cancelled else "工作进程已退出。等待恢复"
            if row.kind == "research_run":
                completed = await self._completed_run_id(row.job_id)
                if completed is not None:
                    row.status = BackgroundJobStatus.SUCCEEDED.value
                    row.result_ref = completed
                    row.progress_done = row.progress_total
                    row.phase = "research_run:completed"
                    row.error_code = row.error_summary = None
            if row.kind == "release_bundle" and row.payload.get("action") == "import":
                audit = ResearchAuditEventModel
                bundle_id = row.payload.get("bundle_id")
                committed = await self._session.scalar(
                    select(audit.id).where(
                        audit.operation == "bundle.import",
                        audit.outcome == "succeeded",
                        audit.trust == "server_observed",
                        audit.entity_type == "release_bundle",
                        audit.entity_id == bundle_id,
                        audit.correlation["job_id"].as_string() == row.job_id,
                    ).limit(1)
                )
                if committed is not None and isinstance(bundle_id, str):
                    # 较早版本的导入成功审计已和发布同事务提交, 补此前独立的任务收口。
                    row.status = BackgroundJobStatus.SUCCEEDED.value
                    row.result_ref = bundle_id
                    row.progress_done = row.progress_total = 2
                    row.phase = "bundle_complete"
                    row.error_code = row.error_summary = None
            row.lease_until = None
            row.finished_at = now
            row.updated_at = now
            _record_research_attempt(row, now)
        await self._session.flush()
        return rows

    async def _completed_run_id(self, job_id: str) -> str | None:
        result = await self._session.execute(
            select(ResearchRunModel.run_id)
            .where(ResearchRunModel.job_id == job_id, ResearchRunModel.status == "completed")
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def reconcile_cancelled_research_runs(self, job_id: str | None = None) -> None:
        """在独立于任务状态写入的事务中收敛已取消任务关联的研究运行。"""
        cancelled = (
            select(BackgroundJobModel.job_id)
            .where(
                BackgroundJobModel.kind == "research_run",
                BackgroundJobModel.status == BackgroundJobStatus.CANCELLED.value,
            )
        )
        if job_id is not None:
            cancelled = cancelled.where(BackgroundJobModel.job_id == job_id)
        now = datetime.now(UTC)
        await self._session.execute(
            update(ResearchRunModel)
            .where(
                ResearchRunModel.job_id.in_(cancelled),
                ResearchRunModel.status.in_(_ACTIVE_RUN_STATUSES),
            )
            .values(status="cancelled", completed_at=now, updated_at=now,
                    error_code=None, error_summary=None)
        )

    async def request_cancel(self, job_id: str) -> BackgroundJobModel:
        """协作式取消请求。

        - running → cancel_requested(executor checkpoint 时退出);
        - queued / retry_waiting / interrupted → cancelled(无主执行,直接置终态);
        - 其余状态返回冲突并由接口回读当前状态。
        """

        row = await self.get(job_id, for_update=True)
        if row is None:
            raise BackgroundJobPersistenceConflictError(f"后台任务不存在: {job_id}")
        if row.archived_at is not None:
            raise BackgroundJobPersistenceConflictError(f"任务 {job_id} 已归档")
        if row.status == BackgroundJobStatus.RUNNING.value:
            return await self.transition(
                job_id,
                expected=frozenset({BackgroundJobStatus.RUNNING.value}),
                target=BackgroundJobStatus.CANCEL_REQUESTED.value,
            )
        if row.status in {
            BackgroundJobStatus.QUEUED.value,
            BackgroundJobStatus.RETRY_WAITING.value,
            BackgroundJobStatus.INTERRUPTED.value,
        }:
            return await self.transition(
                job_id,
                expected=frozenset(
                    {
                        BackgroundJobStatus.QUEUED.value,
                        BackgroundJobStatus.RETRY_WAITING.value,
                        BackgroundJobStatus.INTERRUPTED.value,
                    }
                ),
                target=BackgroundJobStatus.CANCELLED.value,
            )
        raise BackgroundJobPersistenceConflictError(
            f"任务 {job_id} 当前状态 {row.status} 不支持取消"
        )

    # ------------------------------------------------------------------ archive
    async def archive(self, job_id: str) -> BackgroundJobModel:
        """归档终态任务(issue #221):``archived_at`` 置当前时间,从默认列表隐藏。

        - 仅 ``TERMINAL_STATUSES`` 可归档 —— 排队 / 运行中的任务被藏起来没人看见
          是事故温床,fail-closed 拒绝;
        - 幂等:已归档任务重复归档直接返回当前行;
        - 归档不删除任何数据,单查 ``get`` / ``archived=only|all`` 列表始终可达,
          ``unarchive`` 可恢复展示。
        """

        row = await self.get(job_id, for_update=True)
        if row is None:
            raise BackgroundJobPersistenceConflictError(f"后台任务不存在: {job_id}")
        if row.status not in TERMINAL_STATUSES:
            raise BackgroundJobPersistenceConflictError(
                f"任务 {job_id} 当前状态 {row.status} 不是终态,不支持归档"
            )
        if row.archived_at is None:
            now = datetime.now(UTC)
            row.archived_at = now
            row.updated_at = now
            await self._session.flush()
        return row

    async def unarchive(self, job_id: str) -> BackgroundJobModel:
        """取消归档(幂等):清空 ``archived_at``,任务重新出现在默认列表。"""

        row = await self.get(job_id, for_update=True)
        if row is None:
            raise BackgroundJobPersistenceConflictError(f"后台任务不存在: {job_id}")
        if row.archived_at is not None:
            row.archived_at = None
            row.updated_at = datetime.now(UTC)
            await self._session.flush()
        return row

    async def archive_bulk(
        self,
        *,
        kinds: Iterable[str] | None = None,
        statuses: Iterable[str] | None = None,
        queues: Iterable[str] | None = None,
        finished_before: datetime | None = None,
        limit: int = 100,
    ) -> int:
        """批量归档未归档的终态任务,返回实际归档条数(issue #221)。

        - ``statuses`` 须为 ``TERMINAL_STATUSES`` 子集,空 / None 表示全部终态;
        - ``finished_before`` 只归档 ``finished_at`` 早于该时刻的行(终态行
          ``finished_at`` 由 ``transition`` 保证写入);
        - 按 ``created_at`` 从旧到新归档,单次 ``limit`` 夹紧 1..1000;
        - ``FOR UPDATE SKIP LOCKED`` 与 worker 维护路径并发安全。
        """

        final_statuses = set(statuses or TERMINAL_STATUSES)
        invalid = final_statuses - TERMINAL_STATUSES
        if invalid:
            raise BackgroundJobPersistenceConflictError(
                f"非终态状态不支持归档: {sorted(invalid)}"
            )
        stmt = (
            select(BackgroundJobModel)
            .where(
                BackgroundJobModel.status.in_(tuple(final_statuses)),
                BackgroundJobModel.archived_at.is_(None),
            )
            .order_by(BackgroundJobModel.created_at.asc())
            .with_for_update(skip_locked=True)
            .limit(max(1, min(1000, limit)))
        )
        if kinds is not None:
            stmt = stmt.where(BackgroundJobModel.kind.in_(tuple(kinds)))
        if queues is not None:
            stmt = stmt.where(BackgroundJobModel.queue.in_(tuple(queues)))
        if finished_before is not None:
            stmt = stmt.where(
                BackgroundJobModel.finished_at.is_not(None),
                BackgroundJobModel.finished_at <= finished_before,
            )
        rows = list((await self._session.execute(stmt)).scalars().all())
        now = datetime.now(UTC)
        for row in rows:
            row.archived_at = now
            row.updated_at = now
        await self._session.flush()
        return len(rows)

    async def finish(
        self,
        job_id: str,
        *,
        target: str,
        result_ref: str | None = None,
        error_code: str | None = None,
        error_summary: str | None = None,
        timing: dict[str, object] | None = None,
        owner: tuple[str, int] | None = None,
        require_running: bool = False,
    ) -> BackgroundJobModel:
        """worker 在 executor 返回后统一收口(running → succeeded/failed/cancelled)。"""

        row = await self.get(job_id, for_update=True)
        if row is None or (owner is not None and (row.worker_id, row.attempt) != owner):
            raise BackgroundJobPersistenceConflictError(f"任务 {job_id} 执行租约已转移")
        if (
            owner is not None and not require_running and row.status == target
            and target == BackgroundJobStatus.SUCCEEDED.value and row.result_ref == result_ref
        ):
            # 导入已与业务同事务收口。执行体退出后只补测量结果。
            row.timing = timing
            await self._session.flush()
            return row
        if (
            row.status == BackgroundJobStatus.CANCEL_REQUESTED.value
            and not require_running and target != BackgroundJobStatus.SUCCEEDED.value
        ):
            completed = await self._completed_run_id(job_id) if row.kind == "research_run" else None
            if completed is not None:
                target = BackgroundJobStatus.SUCCEEDED.value
                result_ref = completed
            else:
                target = BackgroundJobStatus.CANCELLED.value
            error_code = error_summary = None
        expected = {BackgroundJobStatus.RUNNING.value}
        if not require_running:
            expected.add(BackgroundJobStatus.CANCEL_REQUESTED.value)
        row = await self.transition(
            job_id,
            expected=frozenset(expected),
            target=target,
            error_code=error_code,
            error_summary=error_summary,
        )
        if result_ref is not None:
            row.result_ref = result_ref
        if row.kind == "research_run" and target == BackgroundJobStatus.SUCCEEDED.value:
            row.progress_done = row.progress_total
            row.phase = "research_run:completed"
        if target == BackgroundJobStatus.CANCELLED.value:
            row.lease_until = None
        if timing is not None:
            if row.kind == "research_run":
                _record_research_attempt(row, row.updated_at, timing=timing)
            else:
                row.timing = timing
        await self._session.flush()
        return row

    async def requeue_interrupted(self, job_id: str) -> BackgroundJobModel:
        """把 interrupted 任务重置为 queued(供 recover 命令或重试策略使用)。"""

        return await self.transition(
            job_id,
            expected=frozenset(
                {
                    BackgroundJobStatus.INTERRUPTED.value,
                    BackgroundJobStatus.RETRY_WAITING.value,
                }
            ),
            target=BackgroundJobStatus.QUEUED.value,
        )

    async def _converge_exhausted_research_run(self, row: BackgroundJobModel, now: datetime) -> bool:
        run = ResearchRunModel
        updated = await self._session.execute(
            update(run)
            .where(
                run.job_id == row.job_id,
                or_(
                    run.status.in_(("queued", "running")),
                    (run.status == "interrupted") & run.error_code.is_distinct_from(row.error_code),
                ),
            )
            .values(status="interrupted", error_code=row.error_code, error_summary=row.error_summary,
                    updated_at=now)
            .returning(run.run_id)
        )
        run_ids = updated.scalars().all()
        if not run_ids:
            completed = await self._completed_run_id(row.job_id)
            if completed is not None:
                row.status = BackgroundJobStatus.SUCCEEDED.value
                row.result_ref = completed
                row.progress_done = row.progress_total
                row.phase = "research_run:completed"
                row.error_code = row.error_summary = None
                return True
            return False
        artifact = ResearchRunArtifactModel
        checkpoint = (await self._session.execute(
            select(artifact.run_id, artifact.decision_id, artifact.checksum)
            .where(artifact.run_id.in_(run_ids), artifact.stage == "ledger", artifact.decision_id.is_not(None))
            .order_by(artifact.created_at.desc(), artifact.sequence.desc(), artifact.run_id)
            .limit(1)
        )).first()
        row.timing = {
            **(row.timing or {}),
            "checkpoint": (
                {"run_id": checkpoint.run_id, "decision_id": checkpoint.decision_id,
                 "ledger_checksum": checkpoint.checksum}
                if checkpoint is not None else None
            ),
        }
        return False

    async def reconcile_exhausted_research_runs(self, now: datetime, *, limit: int = 50) -> None:
        """补齐旧版已耗尽任务留下的活跃运行,每轮限定对账数量。"""
        job = BackgroundJobModel
        run = ResearchRunModel
        rows = (await self._session.scalars(
            select(job).where(
                job.kind == "research_run",
                job.status == BackgroundJobStatus.FAILED.value,
                job.error_code == "max_retries_exceeded",
                select(run.id).where(
                    run.job_id == job.job_id, run.status.in_(("queued", "running")),
                ).exists(),
            ).order_by(job.updated_at, job.job_id).with_for_update(skip_locked=True).limit(limit)
        )).all()
        for row in rows:
            await self._converge_exhausted_research_run(row, now)

    async def requeue_due(
        self,
        now: datetime,
        *,
        backoff_seconds: float,
        limit: int = 50,
        interrupted_only: bool = False,
    ) -> tuple[list[BackgroundJobModel], list[BackgroundJobModel]]:
        """自动重排进入重试态已超过退避窗口的任务(issue #161)。

        - ``interrupted`` / ``retry_waiting`` 且 ``updated_at <= now - backoff``
          (即进入该状态已超过退避窗口)参与本轮;``updated_at`` 在进入这两个
          状态时由 ``transition`` 更新,天然就是状态进入时间;
        - 已归档(``archived_at`` 非空)的行不参与(issue #221 归档即冻结:
          不重排回队列、不强制失败,保持归档时的状态原样);
        - 还有剩余 attempt 的 → ``queued`` 重新入队(attempt 在下次领取时递增);
        - attempt 已耗尽 → ``failed``(终态,error_code=max_retries_exceeded)。

        ``FOR UPDATE SKIP LOCKED`` 保证多 worker 并发维护时同一行只被处理一次。
        返回 ``(requeued, exhausted)`` 两批行;调用方负责 commit。
        """

        cutoff = now - timedelta(seconds=max(backoff_seconds, 0.0))
        statuses = [BackgroundJobStatus.INTERRUPTED.value]
        if not interrupted_only:
            statuses.append(BackgroundJobStatus.RETRY_WAITING.value)
        stmt = (
            select(BackgroundJobModel)
            .where(
                BackgroundJobModel.status.in_(statuses),
                BackgroundJobModel.archived_at.is_(None),
                or_(
                    BackgroundJobModel.updated_at <= cutoff,
                    (BackgroundJobModel.kind == "research_run")
                    & (BackgroundJobModel.attempt >= BackgroundJobModel.max_attempts),
                ),
            )
            .order_by(BackgroundJobModel.updated_at.asc())
            .with_for_update(skip_locked=True)
            .limit(limit)
        )
        rows = list((await self._session.execute(stmt)).scalars().all())
        requeued: list[BackgroundJobModel] = []
        exhausted: list[BackgroundJobModel] = []
        for row in rows:
            row.updated_at = now
            if row.attempt >= row.max_attempts:
                cause = row.error_code
                row.status = BackgroundJobStatus.FAILED.value
                row.error_code = "max_retries_exceeded"
                row.error_summary = f"重试次数已达上限({row.max_attempts})"
                row.finished_at = now
                row.lease_until = None
                if row.kind == "research_run":
                    if cause:
                        row.error_summary += f",末次原因 {cause}"
                    if await self._converge_exhausted_research_run(row, now):
                        continue
                exhausted.append(row)
            else:
                row.status = BackgroundJobStatus.QUEUED.value
                row.finished_at = None
                if row.kind != "research_run":
                    row.progress_done = 0
                    row.phase = None
                requeued.append(row)
        await self._session.flush()
        return requeued, exhausted

    @staticmethod
    def model_payload(row: BackgroundJobModel) -> dict[str, Any]:
        return {
            "job_id": row.job_id,
            "kind": row.kind,
            "queue": row.queue,
            "status": row.status,
            "priority": row.priority,
            "payload": row.payload,
            "progress_total": row.progress_total,
            "progress_done": row.progress_done,
            "phase": row.phase,
            "result_ref": row.result_ref,
            "error_code": row.error_code,
            "error_summary": row.error_summary,
            "attempt": row.attempt,
            "max_attempts": row.max_attempts,
            "worker_id": row.worker_id,
            "requested_by": row.requested_by,
        }


__all__ = [
    "BackgroundJobPersistenceConflictError",
    "BackgroundJobRepository",
]
