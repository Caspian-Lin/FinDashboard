"""离线 ResearchRun 状态机、血缘编排、恢复和确定性重放。"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import defaultdict, deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from datetime import time as clock_time
from decimal import Decimal
from typing import cast

import structlog

from finboard_backtest.portfolio.contracts import MAX_WEIGHT_EPSILON
from finboard_backtest.research_run.adapters import ResearchStrategyAdapter
from finboard_backtest.research_run.checkpoint_resume import (
    DecisionCheckpoint,
    ResumeCheckpointSpool,
    iter_decision_checkpoints,
)
from finboard_backtest.research_run.contracts import (
    REPLAYABLE_SOURCE_STATUSES,
    RESEARCH_PORTFOLIO_PIPELINE_VERSION,
    TURNOVER_PROJECTION_POLICY_VERSION,
    ConstraintOutcome,
    DecisionBundle,
    DecisionLedgerRecord,
    DecisionLedgerView,
    JsonValue,
    ResearchArtifact,
    ResearchConstraintViolationError,
    ResearchFillAction,
    ResearchOrder,
    ResearchOrderStatus,
    ResearchPositionSide,
    ResearchRunConflictError,
    ResearchRunInterruptedError,
    ResearchRunManifest,
    ResearchRunRecord,
    ResearchRunStage,
    ResearchRunStatus,
    UnsupportedResearchCapabilityError,
    canonical_json_normalized,
    canonical_json_text,
    decision_ledger_record,
    execution_mode_for,
    pipeline_output_checksum,
    replay_guard_error,
    stable_checksum,
    stable_checksum_normalized,
    stable_checksum_text,
    to_json_value,
)
from finboard_backtest.research_run.failure_context import (
    FailureContext,
    build_failure_summary,
)
from finboard_backtest.research_run.futures_policy import (
    FUTURES_INPUT_KEY,
    FUTURES_PIPELINE_VERSION,
)
from finboard_backtest.research_run.raw_execution import frozen_raw_open_calendar, raw_open_policy
from finboard_backtest.research_run.stage_timing import collect_stage_timings
from finboard_backtest.research_run.store import CheckpointChecksumStore, ResearchRunStore
from finboard_data.cache import ParquetReadJobStats, collect_parquet_read_stats

logger = structlog.get_logger(__name__)

_TRANSITIONS: dict[ResearchRunStatus, frozenset[ResearchRunStatus]] = {
    ResearchRunStatus.QUEUED: frozenset(
        {
            ResearchRunStatus.RUNNING,
            ResearchRunStatus.REJECTED,
            ResearchRunStatus.CANCELLED,
        }
    ),
    ResearchRunStatus.RUNNING: frozenset(
        {
            ResearchRunStatus.COMPLETED,
            ResearchRunStatus.FAILED,
            ResearchRunStatus.INTERRUPTED,
            ResearchRunStatus.REJECTED,
            ResearchRunStatus.CANCELLED,
        }
    ),
    ResearchRunStatus.INTERRUPTED: frozenset(
        {ResearchRunStatus.RUNNING, ResearchRunStatus.CANCELLED}
    ),
    ResearchRunStatus.FAILED: frozenset(
        {ResearchRunStatus.RUNNING, ResearchRunStatus.CANCELLED}
    ),
    ResearchRunStatus.COMPLETED: frozenset(),
    ResearchRunStatus.REJECTED: frozenset(),
    ResearchRunStatus.CANCELLED: frozenset(),
}

_DECISION_STAGES = (
    ResearchRunStage.UNIVERSE,
    ResearchRunStage.FEATURES,
    ResearchRunStage.SIGNALS,
    ResearchRunStage.TARGETS_BEFORE_CONSTRAINTS,
    ResearchRunStage.CONSTRAINTS,
    ResearchRunStage.TARGETS_AFTER_CONSTRAINTS,
    ResearchRunStage.RISK_EXITS,
    ResearchRunStage.TARGETS_AFTER_RISK,
    ResearchRunStage.CAPITAL_FEASIBILITY,
    ResearchRunStage.REBALANCE_PLAN,
    ResearchRunStage.ORDERS,
    ResearchRunStage.FILLS,
    ResearchRunStage.LEDGER,
)

#: 整次任务按已落库的决策工件、报告工件和任务成功收口计量。
DECISION_STAGE_COUNT = len(_DECISION_STAGES)
RESEARCH_RUN_COMPLETION_STEPS = 2


def research_run_work_total(decision_count: int) -> int:
    return decision_count * DECISION_STAGE_COUNT + RESEARCH_RUN_COMPLETION_STEPS

#: 进度回调钩子:(done, total, phase) → None,与 background_jobs 的
#: ``ProgressCallback`` 结构同构;None 表示不对外上报(内存 / 直连 REST 调用)。
ProgressHook = Callable[[int, int | None, str | None], Awaitable[None]]

#: run 属主探针(issue #306):给定 run 关联的 background_jobs.job_id,返回该
#: 任务是否仍被活跃 worker 持有(status=running/cancel_requested 且 lease /
#: heartbeat 新鲜)。True = 活跃属主在场,启动恢复必须跳过误标;False = 真孤儿
#: (job 已终态 / lease 过期 / 行不存在),照旧标 interrupted。None(默认不
#: 注入)保持旧行为:全部 RUNNING run 标 interrupted(仅供纯内存测试使用;
#: 生产 worker 启动路径必须注入,否则多进程下新 worker 启动会误标兄弟进程
#: 正在活跃执行的 run)。
JobOwnershipProbe = Callable[[str], Awaitable[bool]]


@dataclass(slots=True)
class _DecisionTiming:
    """逐决策 execute 耗时聚合(issue #285):min/avg/max + 最慢决策日定位。"""

    durations: list[float] = field(default_factory=list)
    #: 初值 -1.0:首条记录必写入(0.0 耗时也算),平局保持最早的慢决策日。
    slowest_seconds: float = -1.0
    slowest_date: str | None = None

    def record(self, business_date: object, elapsed_seconds: float) -> None:
        self.durations.append(elapsed_seconds)
        if elapsed_seconds > self.slowest_seconds:
            self.slowest_seconds = elapsed_seconds
            self.slowest_date = str(business_date)

    def as_dict(self) -> dict[str, JsonValue]:
        if not self.durations:
            return {
                "count": 0,
                "min_seconds": 0.0,
                "avg_seconds": 0.0,
                "max_seconds": 0.0,
                "slowest_decision_date": None,
            }
        count = len(self.durations)
        total = sum(self.durations)
        return {
            "count": count,
            "min_seconds": round(min(self.durations), 6),
            "avg_seconds": round(total / count, 6),
            "max_seconds": round(max(self.durations), 6),
            "slowest_decision_date": self.slowest_date,
        }


def _build_run_timing(
    *,
    run_started: float,
    decision_load_elapsed: float,
    decision_timing: _DecisionTiming,
    report_elapsed: float,
    parquet_stats: ParquetReadJobStats,
) -> dict[str, JsonValue]:
    """聚合 research_run 分段耗时(issue #285)。

    纯可观测性:不进 report、不进任何 artifact/checksum,只随 ``save_result``
    落到 ``research_runs.result`` JSON 的 ``timing`` 键与 structlog。
    """

    return {
        "total_elapsed_seconds": round(time.monotonic() - run_started, 3),
        "decision_load_elapsed_seconds": round(decision_load_elapsed, 3),
        "decision_execute": decision_timing.as_dict(),
        "report_elapsed_seconds": round(report_elapsed, 3),
        # ParquetReadJobStats.as_dict 的值只有 int/float/str/dict[str, int],
        # 本身就是 JsonValue;finboard-data 不反向依赖研究 contracts,此处收窄。
        "parquet_reads": cast(
            dict[str, JsonValue], parquet_stats.as_dict()
        ),
    }


class ResearchRunCoordinator:
    def __init__(self, store: ResearchRunStore) -> None:
        self._store = store

    async def execute(
        self,
        manifest: ResearchRunManifest,
        adapter: ResearchStrategyAdapter,
        *,
        expected_result_checksum: str | None = None,
        progress: ProgressHook | None = None,
    ) -> ResearchRunRecord:
        record, created = await self._store.create_or_get(manifest)
        await self._store.checkpoint()
        if not created and record.status is ResearchRunStatus.COMPLETED:
            return record
        if not created and record.status in {
            ResearchRunStatus.REJECTED,
            ResearchRunStatus.CANCELLED,
            ResearchRunStatus.RUNNING,
        }:
            return record

        start_states = frozenset(
            {
                ResearchRunStatus.QUEUED,
                ResearchRunStatus.INTERRUPTED,
                ResearchRunStatus.FAILED,
            }
        )
        # issue #263:执行期失败上下文,随循环进度逐点更新;通用收口拼入
        # error_summary 头部(专项错误分支不经此路径,保持 str(exc) 原样)。
        failure_ctx = FailureContext()
        # issue #304:在 try 外初始化 —— 组合阶段硬约束分支(#304)在异常
        # 处理器里仍要读已完成决策数,适配器 validate_manifest 若抛硬约束
        # 错误时该变量必须已绑定。
        # issue #473:落库后改存账本级记录(只携带消费面字段,见
        # DecisionLedgerView),candidates/features 不再被列表钉住。
        decisions: list[DecisionLedgerRecord] = []
        # issue #285:分段耗时(decision_load / 逐决策 execute / report),
        # 只观测,不改变 artifact/checkpoint/进度上报语义。
        run_started = time.monotonic()
        resume_progress = progress if record.status in {
            ResearchRunStatus.INTERRUPTED, ResearchRunStatus.FAILED,
        } else None
        resume_spool: ResumeCheckpointSpool | None = None
        try:
            adapter.validate_manifest(manifest)
            planned_decisions = getattr(adapter, "planned_decision_count", None)
            work_total = (
                research_run_work_total(planned_decisions)
                if isinstance(planned_decisions, int) else None
            )
            try:
                await self._transition(
                    manifest.run_id,
                    expected=start_states,
                    target=ResearchRunStatus.RUNNING,
                )
            except ResearchRunConflictError:
                current = await self._require_run(manifest.run_id)
                if current.status in {
                    ResearchRunStatus.RUNNING,
                    ResearchRunStatus.COMPLETED,
                }:
                    return current
                raise
            await self._store.checkpoint()
            # issue #314:断点续算 —— 读回已完整落库的决策前缀(每决策 13
            # artifact 且逐 artifact 校验和复验),交给支持 ``resume_from``
            # 的适配器跳过前缀重算(#304 getattr 探测先例;不支持 / 拒绝 /
            # 读回失败一律走既有全量重算路径 —— 幂等去重保证正确性,
            # 「宁重算不漂移」)。
            resume_started = time.monotonic()
            confirms_checkpoint = getattr(adapter, "is_accepted_checkpoint", None)
            checksum_store = self._store if isinstance(self._store, CheckpointChecksumStore) else None
            reuse_sections = callable(confirms_checkpoint) and checksum_store is not None
            retain_bundles = getattr(adapter, "supports_resume_checkpoints", True) is not False
            if retain_bundles and callable(getattr(adapter, "resume_from_checkpoint_spool", None)):
                can_defer_features = getattr(adapter, "can_defer_resume_features", None)
                resume_spool = ResumeCheckpointSpool(
                    compact_features=bool(
                        callable(can_defer_features)
                        # __getattr__ 透传种子能力无法保证包装器会原样产出决策。
                        and getattr(can_defer_features, "__self__", None) is adapter
                        and can_defer_features()
                    ),
                )
            resume_prefix, resume_count = await self._load_resume_prefix(
                manifest.run_id, reuse_sections=reuse_sections,
                progress=resume_progress if reuse_sections else None,
                spool=resume_spool, retain_bundles=retain_bundles,
            )
            offered_prefix = (
                resume_spool if resume_spool is not None
                else [item.decision for item in resume_prefix]
            )
            resume_seconds = time.monotonic() - resume_started if resume_count else None
            checkpoints: deque[DecisionCheckpoint] = deque()
            if resume_count and not retain_bundles:
                logger.info(
                    "research_run.resume_declined", run_id=manifest.run_id,
                    completed_decisions=resume_count,
                    message="适配器不接受断点种子,已完成决策将原路径重算",
                )
            if offered_prefix and self._offer_resume(manifest.run_id, adapter, offered_prefix):
                if reuse_sections:
                    checkpoints.extend(resume_prefix)
            elif resume_spool is not None:
                resume_spool.close()
            # 兼容旧种子协议,仅在线性复查期间保留其身份引用。
            del offered_prefix
            resume_prefix = []
            reused_checkpoints = 0
            position_quantities: dict[tuple[str, ResearchPositionSide], Decimal] = (
                defaultdict(Decimal)
            )
            seen_fill_ids: set[str] = set()
            decision_timing = _DecisionTiming()
            decision_load_elapsed = 0.0

            # 输入构建(含 multi_period 全部期次的一次性预构建,issue #170)
            # 发生在首次迭代内,失败时尚无任何决策 —— 决策日期由 signal_engine
            # 的加载期标记补全。async for 等价展开为 __anext__ 手工迭代,把
            # 「产出下一条决策」的耗时计入 decision_load(issue #285)。
            # issue #463:适配器决策迭代已生成器化(逐期拉取,任一时刻常驻
            # O(1) 个期次的重对象)—— 主循环外层 try/finally 在任意退出路径
            # (耗尽 / 正常 return / cancel return / 异常)上 aclose 决策迭代,
            # 经生成器 finally 链级联关闭输入流 → 加载生成器 → 常驻特征进程池
            # (不等 GC);计时块在 finally 之外,#285 计时语义不变。
            failure_ctx.stage = "decision_load"
            decision_iterator = adapter.decisions(manifest)
            try:
                with (
                    collect_parquet_read_stats() as parquet_stats,
                    collect_stage_timings() as stage_timings,
                ):
                    while True:
                        load_started = time.monotonic()
                        try:
                            raw_decision = await decision_iterator.__anext__()
                        except StopAsyncIteration:
                            break
                        finally:
                            decision_load_elapsed += time.monotonic() - load_started
                        execute_started = time.monotonic()
                        live_record = await self._store.get(manifest.run_id)
                        if live_record is None:
                            raise ResearchRunConflictError("运行记录在执行中消失")
                        if live_record.status is ResearchRunStatus.CANCELLED:
                            return live_record
                        if live_record.status is not ResearchRunStatus.RUNNING:
                            raise ResearchRunInterruptedError(
                                f"运行状态变为 {live_record.status.value}"
                            )
                        decision = self._with_decision_id(
                            manifest.run_id, len(decisions), raw_decision
                        )
                        failure_ctx.stage = "decision_execute"
                        failure_ctx.decision_date = decision.business_date
                        failure_ctx.decision_index = len(decisions) + 1
                        self._validate_decision(
                            decision,
                            manifest=manifest,
                            position_quantities=position_quantities,
                            seen_fill_ids=seen_fill_ids,
                        )
                        checkpoint = (
                            resume_spool.current if resume_spool is not None
                            else checkpoints.popleft() if checkpoints else None
                        )
                        if checkpoint is not None and (
                            checkpoint.decision is not raw_decision
                            or not callable(confirms_checkpoint)
                            or not confirms_checkpoint(raw_decision)
                        ):
                            # 外层登记成功仍可能在管线校验时拒绝。重算从原路径落库。
                            checkpoints.clear()
                            checkpoint = None
                        if (
                            checkpoint is not None
                            and checkpoint.stages is not None
                            and checksum_store is not None
                            and _checkpoint_matches(
                                manifest.run_id, len(decisions), decision, checkpoint,
                                failure_ctx=failure_ctx,
                            )
                            and await checksum_store.checkpoint_checksums_match(
                                manifest.run_id,
                                {row.artifact_id: row.checksum for row in checkpoint.stages.values()},
                            )
                        ):
                            reused_checkpoints += 1
                        else:
                            if resume_spool is not None:
                                # 普通前缀的账本校验不消费 features。若二次复查失败,
                                # 幂等写回必须先恢复该期原始输入截面。
                                restored = resume_spool.restore_current_features(raw_decision)
                                if restored is not raw_decision:
                                    decision = self._with_decision_id(
                                        manifest.run_id, len(decisions), restored,
                                    )
                            await self._persist_decision(
                                manifest.run_id,
                                len(decisions),
                                decision,
                                failure_ctx=failure_ctx,
                            )
                        await self._store.checkpoint()
                        await _report_decision_progress(progress, len(decisions), decision, work_total)
                        # issue #473(#463 下半场续):持久化完成后决策列表改存
                        # 账本级记录 —— 消费面(build_report / _validate_report /
                        # 权益曲线)只读 ledger/constraints/orders/fills/
                        # positions(消费审计见 contracts.DecisionLedgerView),
                        # candidates/features/截面缓存不再驻留,驻留与候选池
                        # 规模及期数解耦;yield / 持久化 / 校验拿到的仍是完整
                        # bundle,report / checksum 逐字节不变。
                        decisions.append(decision_ledger_record(decision))
                        decision_timing.record(
                            decision.business_date, time.monotonic() - execute_started
                        )
            finally:
                checkpoints.clear()
                if isinstance(decision_iterator, AsyncGenerator):
                    await decision_iterator.aclose()
                if reused_checkpoints:
                    logger.info(
                        "research_run.resume_checkpoints_reused",
                        run_id=manifest.run_id,
                        completed_decisions=reused_checkpoints,
                    )

            failure_ctx.stage = "report"
            report_started = time.monotonic()
            work_done = len(decisions) * DECISION_STAGE_COUNT
            work_total = research_run_work_total(len(decisions))
            if progress is not None:
                await _report_progress(progress, work_done, work_total, "research_run:report")
            # 报告构建是纯 CPU 段(指标聚合 / 会计恒等式前置计算),经
            # asyncio.to_thread 卸载(issue #286),不阻塞事件循环线程;
            # 协作式取消检查在随后的 DB 持久化路径上照常进行。
            report = await asyncio.to_thread(adapter.build_report, manifest, decisions)
            self._validate_report(manifest, decisions, report)
            await self._persist_report(
                manifest.run_id,
                len(decisions),
                report,
                failure_ctx=failure_ctx,
            )
            report_elapsed = time.monotonic() - report_started
            await self._store.checkpoint()
            if progress is not None:
                await _report_progress(progress, work_done + 1, work_total, "research_run:report")
            # #470 前半场:result_checksum 只消费 stage/decision_id/checksum,
            # 走瘦指纹读取 —— 不再把全量 artifact payload(556 期全历史 run
            # ≈5GB JSON)在 run 收尾物化一遍。指纹行序 = sequence 升序,与
            # 旧 list_artifacts 一致,checksum 逐字节不变。
            digests = await self._store.list_artifact_digests(manifest.run_id)
            result_checksum = stable_checksum(
                [
                    {
                        "stage": item.stage.value,
                        "decision_id": _stable_decision_suffix(item.decision_id),
                        "checksum": item.checksum,
                    }
                    for item in digests
                ]
            )
            if (
                expected_result_checksum is not None
                and result_checksum != expected_result_checksum
            ):
                return await self._safe_terminal_transition(
                    manifest.run_id,
                    target=ResearchRunStatus.FAILED,
                    error_code="non_deterministic_replay",
                    error_summary=(
                        f"重放结果 {result_checksum} 与源结果"
                        f" {expected_result_checksum} 不一致"
                    ),
                )
            timing = _build_run_timing(
                run_started=run_started,
                decision_load_elapsed=decision_load_elapsed,
                decision_timing=decision_timing,
                report_elapsed=report_elapsed,
                parquet_stats=parquet_stats,
            )
            stage_totals = stage_timings.as_dict()
            if stage_totals:
                timing["decision_load_stages"] = stage_totals
            if resume_seconds is not None:
                timing["resume_prefix_readback_seconds"] = round(resume_seconds, 3)
                timing["resume_checkpoints_reused"] = reused_checkpoints
            await self._store.save_result(
                manifest.run_id,
                report=report,
                result_checksum=result_checksum,
                timing=timing,
            )
            logger.info("research_run.timing", run_id=manifest.run_id, **timing)
            await self._store.checkpoint()
            completed = await self._transition(
                manifest.run_id,
                expected=frozenset({ResearchRunStatus.RUNNING}),
                target=ResearchRunStatus.COMPLETED,
            )
            await self._store.checkpoint()
            return completed
        except UnsupportedResearchCapabilityError as exc:
            return await self._safe_terminal_transition(
                manifest.run_id,
                target=ResearchRunStatus.REJECTED,
                error_code="unsupported_capability",
                error_summary=str(exc),
            )
        except ResearchConstraintViolationError as exc:
            # issue #304:组合阶段硬约束拒绝仍补算不依赖组合阶段的 screen 证据
            # (partial 标记 + 失败决策定位落 report/result),随后按原语义
            # REJECTED / hard_constraint_rejected 收尾。
            return await self._reject_with_partial_evidence(
                manifest,
                adapter,
                decisions,
                exc,
                progress=progress,
                failure_ctx=failure_ctx,
            )
        except ResearchRunInterruptedError as exc:
            return await self._safe_terminal_transition(
                manifest.run_id,
                target=ResearchRunStatus.INTERRUPTED,
                error_code="interrupted",
                error_summary=str(exc),
            )
        except Exception as exc:
            # issue #263:error_code 保持异常类型名不变;error_summary 头部
            # 拼结构化定位上下文(stage / 决策日期 / 发布绑定),加载期失败
            # 由 signal_engine 挂载的标记补全精确决策日。无上下文(循环前
            # 失败)时与既有行为一致,返回 str(exc) 原文。
            return await self._safe_terminal_transition(
                manifest.run_id,
                target=ResearchRunStatus.FAILED,
                error_code=type(exc).__name__,
                error_summary=build_failure_summary(exc, failure_ctx, manifest),
            )
        finally:
            if resume_spool is not None:
                resume_spool.close()

    async def cancel(self, run_id: str, *, commit: bool = True) -> ResearchRunRecord:
        """Cancel a queued/running/interrupted/failed run.

        ``commit=False`` is used by topic-initiated cancel (#515): the state
        transition must stay in the caller's transaction so the #518 audit event
        can be committed atomically with it. Existing REST/MCP cancel keeps the
        default commit behaviour.
        """

        record = await self._require_run(run_id)
        if record.status is ResearchRunStatus.CANCELLED:
            return record
        cancelled = await self._transition(
            run_id,
            expected=frozenset(
                {
                    ResearchRunStatus.QUEUED,
                    ResearchRunStatus.RUNNING,
                    ResearchRunStatus.INTERRUPTED,
                    ResearchRunStatus.FAILED,
                }
            ),
            target=ResearchRunStatus.CANCELLED,
        )
        await self._store.checkpoint(commit=commit)
        return cancelled

    async def mark_stale_running_as_interrupted(
        self, *, job_ownership: JobOwnershipProbe | None = None
    ) -> list[ResearchRunRecord]:
        """把残留 RUNNING run 收敛为 INTERRUPTED(进程重启恢复,issue #143)。

        issue #306:注入 ``job_ownership`` 探针时先做属主检查 —— 经
        ``run.job_id`` join background_jobs,job 仍 running/cancel_requested 且
        lease/heartbeat 活跃的 run 视为「兄弟 worker 正在活跃执行」,跳过并打
        具名 WARNING(``research_run.stale_skip_owned_job``),多 worker
        (issue #286)并发启动互不误伤;job 不存在 / 已终态 / lease 过期才是
        真孤儿,照旧标 interrupted(#305 的 replay 恢复通道保持不变)。
        """

        stale = await self._store.list_by_status({ResearchRunStatus.RUNNING})
        recovered: list[ResearchRunRecord] = []
        for record in stale:
            job_id = record.job_id
            if job_ownership is not None and job_id is not None:
                try:
                    owned = await job_ownership(job_id)
                except Exception:
                    # 探针故障(瞬时连接问题等)按孤儿处理会误标活跃 run ——
                    # fail-closed:跳过本轮,等下一次恢复窗口再收敛。
                    logger.warning(
                        "research_run.stale_ownership_probe_failed",
                        run_id=record.manifest.run_id,
                        job_id=job_id,
                        message="属主探针抛错,本轮跳过该 run 的误标收敛",
                        exc_info=True,
                    )
                    continue
                if owned:
                    logger.warning(
                        "research_run.stale_skip_owned_job",
                        run_id=record.manifest.run_id,
                        job_id=job_id,
                        message=(
                            "run 处于 RUNNING 但其后台任务仍被活跃 worker 持有"
                            "(lease/heartbeat 新鲜),跳过误标"
                        ),
                    )
                    continue
            recovered.append(
                await self._transition(
                    record.manifest.run_id,
                    expected=frozenset({ResearchRunStatus.RUNNING}),
                    target=ResearchRunStatus.INTERRUPTED,
                    error_code="process_restart",
                    # issue #305:恢复承诺落到真实通道 —— interrupted run 可经
                    # replay 按冻结输入恢复(此前文案承诺了不存在的入口)。
                    error_summary=(
                        "进程重启:已保留 checkpoint;可经 finboard_run_replay"
                        " 或 REST POST /api/research/runs/"
                        f"{record.manifest.run_id}/replay 按冻结输入恢复"
                        "(新 run 自动继承全部冻结输入)"
                    ),
                )
            )
            await self._store.checkpoint()
        return recovered

    async def replay(
        self,
        *,
        source_run_id: str,
        new_run_id: str,
        idempotency_key: str,
        requested_by: str,
        adapter: ResearchStrategyAdapter,
    ) -> ResearchRunRecord:
        source = await self._require_run(source_run_id)
        # issue #305:interrupted 放开为事故恢复通道(自动继承冻结输入);
        # cancelled 是显式用户意图,仍拒绝;completed 重放行为不变。
        if source.status not in REPLAYABLE_SOURCE_STATUSES:
            raise ResearchRunConflictError(replay_guard_error(source.status))
        # 调用方契约(issue #455):``adapter`` 必须以与本 replace 同身份的
        # manifest 预构造(run_id 等身份字段一致)—— #306 加载期打断探针按
        # 适配器构造期 manifest.run_id 轮询,源身份适配器会在加载期把重放
        # 误判为「外部打断」。唯一调用方 execute_replay 已按同构字段集预替换。
        manifest = replace(
            source.manifest,
            run_id=new_run_id,
            idempotency_key=idempotency_key,
            requested_by=requested_by,
            replay_of_run_id=source_run_id,
            replay_source_status=source.status.value,
        )
        if source.status is ResearchRunStatus.INTERRUPTED:
            # interrupted 源未产出终态结果(result_checksum=None),重放即
            # 全新执行;冻结输入已随 manifest 自动继承,不做确定性对照。
            return await self.execute(manifest, adapter)
        assert source.result_checksum is not None
        return await self.execute(
            manifest,
            adapter,
            expected_result_checksum=source.result_checksum,
        )

    async def lineage(
        self, run_id: str, trace_id: str
    ) -> list[ResearchArtifact]:
        artifacts = await self._store.list_artifacts(run_id)
        by_trace = {item.trace_id: item for item in artifacts}
        if trace_id not in by_trace:
            return []
        pending = [trace_id]
        found: dict[str, ResearchArtifact] = {}
        while pending:
            current = pending.pop()
            if current in found:
                continue
            artifact = by_trace.get(current)
            if artifact is None:
                continue
            found[current] = artifact
            pending.extend(artifact.parent_trace_ids)
        return sorted(found.values(), key=lambda item: item.sequence)

    async def _reject_with_partial_evidence(
        self,
        manifest: ResearchRunManifest,
        adapter: ResearchStrategyAdapter,
        decisions: Sequence[DecisionLedgerRecord],
        exc: ResearchConstraintViolationError,
        *,
        progress: ProgressHook | None = None,
        failure_ctx: FailureContext | None = None,
    ) -> ResearchRunRecord:
        """issue #304:组合阶段硬约束拒绝,保留不依赖组合阶段的 screen 证据。

        factor_screen / strategy_screen 只消费已构建的冻结决策输入,与组合
        阶段结果无关;这里尽力补算并把 report artifact / result JSON 落库
        (标注 ``partial: true`` 与 ``constraint_failure`` 失败决策定位),
        随后按原语义迁移 REJECTED / ``hard_constraint_rejected`` —— fail-closed
        状态机、error_code、成功路径 checksum 语义零改动。补算 / 落库任一步
        失败都不得掩盖原硬约束错误:具名 warning 记日志后直接按原语义收尾。
        """
        marker = await self._compute_partial_marker(manifest, adapter, len(decisions))
        if marker is not None:
            try:
                report = await asyncio.to_thread(adapter.build_report, manifest, decisions)
                self._validate_report(manifest, decisions, report, partial=True)
                await self._persist_report(
                    manifest.run_id,
                    len(decisions),
                    report,
                    failure_ctx=failure_ctx,
                    partial_failure=marker,
                )
                await self._store.checkpoint()
                if progress is not None:
                    await _report_progress(
                        progress, len(decisions) * DECISION_STAGE_COUNT, None, "research_run:report_partial"
                    )
                digests = await self._store.list_artifact_digests(manifest.run_id)
                # partial run 不参与确定性重放(重放只允许 completed 源),
                # 无 expected_result_checksum 可比,直接归档 artifact 指纹
                # (#470 前半场:瘦指纹读取,不物化全量 payload)。
                result_checksum = stable_checksum(
                    [
                        {
                            "stage": item.stage.value,
                            "decision_id": _stable_decision_suffix(item.decision_id),
                            "checksum": item.checksum,
                        }
                        for item in digests
                    ]
                )
                await self._store.save_result(
                    manifest.run_id,
                    report=report,
                    result_checksum=result_checksum,
                    partial_failure=marker,
                )
                await self._store.checkpoint()
            except Exception:
                logger.warning(
                    "research_run.partial_evidence_persist_failed",
                    run_id=manifest.run_id,
                    exc_info=True,
                )
        return await self._safe_terminal_transition(
            manifest.run_id,
            target=ResearchRunStatus.REJECTED,
            error_code="hard_constraint_rejected",
            error_summary=str(exc),
        )

    async def _compute_partial_marker(
        self,
        manifest: ResearchRunManifest,
        adapter: ResearchStrategyAdapter,
        completed_decisions: int,
    ) -> dict[str, JsonValue] | None:
        """向适配器要 partial 标记(可选钩子,issue #304)。

        只有实现了 ``compute_partial_evidence`` 的适配器(signal_engine /
        user_code)能基于已构建的冻结输入补算 screen;其余适配器
        (DecisionSequenceAdapter、裸组合管线)返回 None,REJECTED 路径与
        既有行为完全一致(零 artifact)。钩子异常吞掉并具名 warning,不
        掩盖原硬约束错误。
        """
        hook = getattr(adapter, "compute_partial_evidence", None)
        if not callable(hook):
            return None
        try:
            marker = await hook(manifest, completed_decisions=completed_decisions)
        except Exception:
            logger.warning(
                "research_run.partial_evidence_compute_failed",
                run_id=manifest.run_id,
                exc_info=True,
            )
            return None
        return marker if isinstance(marker, dict) else None

    async def _load_resume_prefix(
        self, run_id: str, *, reuse_sections: bool, progress: ProgressHook | None = None,
        spool: ResumeCheckpointSpool | None = None, retain_bundles: bool = True,
    ) -> tuple[list[DecisionCheckpoint], int]:
        """读回已完整落库的决策前缀(issue #314 入口;流式,#470 前半场)。

        前缀判定与重建见 ``checkpoint_resume.iter_decision_checkpoints``:
        从 0 开始的最长连续决策,artifact 按 sequence 流式读回(store 服务端
        游标 + 分块),逐决策「凑齐 13 stage → 复验 → 重建 → 释放载荷」——
        前缀 payload 不再全量物化(272 期前缀实测曾把 ≈8GB Python 对象钉进
        内存并残留到 run 结束)。任何缺失 / 不一致在该决策处截断,被截断的
        决策由适配器照常重算;读回流中途异常回退空前缀(全量重算,与旧
        ``list_artifacts`` 失败语义一致)。
        """

        prefix: list[DecisionCheckpoint] = []
        append = spool.append if spool is not None else prefix.append
        count = 0
        next_progress_at = time.monotonic()
        try:
            rows = self._store.iter_artifacts(run_id)
            bundles = iter_decision_checkpoints(
                run_id, rows, reuse_sections=reuse_sections,
                capture_feature_payload=(
                    reuse_sections and spool is not None and spool.compact_features
                ),
            )
            try:
                async for bundle in bundles:
                    if retain_bundles:
                        append(bundle)
                    count += 1
                    if progress is not None and time.monotonic() >= next_progress_at:
                        # 让 worker 从实际完成校验的组判断活性。已落库计数由原阶段上报。
                        # 读回游标可能占用连接池的唯一连接,上报不能等待完整的取连接超时。
                        with contextlib.suppress(TimeoutError):
                            async with asyncio.timeout(0.25):
                                await _report_progress(
                                    progress, 0, None, f"research_run:resume_readback {count}",
                                )
                        next_progress_at = time.monotonic() + 5.0
            finally:
                # 提前截断(不完整前缀)或中途异常时关闭上游流,释放服务端
                # 游标;对已耗尽 / 无 aclose 的迭代器为尽力而为。
                for stream in (bundles, rows):
                    close = getattr(stream, "aclose", None)
                    if close is not None:
                        await close()
        except Exception:
            if spool is not None:
                spool.close()
            logger.warning(
                "research_run.resume_artifacts_unreadable",
                run_id=run_id,
                exc_info=True,
            )
            return [], 0
        if count:
            logger.info(
                "research_run.resume_prefix_loaded",
                run_id=run_id,
                completed_decisions=count,
            )
        return prefix, count

    def _offer_resume(
        self,
        run_id: str,
        adapter: ResearchStrategyAdapter,
        prefix: list[DecisionBundle] | ResumeCheckpointSpool,
    ) -> bool:
        """把已完成决策前缀提议给适配器(可选协议,issue #304 getattr 先例)。

        实现了 ``resume_from`` 的适配器接受后对前缀零重算(原样产出);
        未实现 / 拒绝 / 抛错都走既有全量重算路径 —— resume_from 契约要求
        失败时零突变,重算路径与既有语义完全一致(幂等去重兜底)。
        """

        hook_name = (
            "resume_from_checkpoint_spool" if isinstance(prefix, ResumeCheckpointSpool)
            else "resume_from"
        )
        hook = getattr(adapter, hook_name, None)
        if not callable(hook):
            logger.info(
                "research_run.resume_unsupported",
                run_id=run_id,
                completed_decisions=len(prefix),
                message="适配器不支持断点续算,已完成决策将全量重算(幂等去重兜底)",
            )
            return False
        try:
            accepted = bool(hook(prefix))
        except Exception:
            logger.warning(
                "research_run.resume_offer_failed",
                run_id=run_id,
                completed_decisions=len(prefix),
                exc_info=True,
            )
            return False
        if accepted:
            logger.info(
                "research_run.resume_accepted",
                run_id=run_id,
                completed_decisions=len(prefix),
            )
        else:
            logger.info(
                "research_run.resume_declined",
                run_id=run_id,
                completed_decisions=len(prefix),
                message="适配器拒绝断点续算种子,已完成决策将全量重算",
            )
        return accepted

    async def _persist_decision(
        self,
        run_id: str,
        decision_index: int,
        decision: DecisionBundle,
        *,
        failure_ctx: FailureContext | None = None,
    ) -> None:
        # 2026-09-14 决策段性能(py-spy 实证:序列化占决策墙钟 ~45%,其中
        # 「checksum 二次 to_json_value 遍历」≈20 个百分点;逐 artifact 一次
        # session+commit ≈10 个百分点)。两处收敛:每 stage 只走一遍
        # to_json_value,checksum 走已规范化变体(输出逐字节一致);13 个
        # artifact 经 ``append_artifacts`` 批量落库(store 侧单 session 单
        # commit)。持久化粒度从「artifact」变为「决策」:中断时该决策要么
        # 13 artifact 全在、要么全不在 —— #314 续算以「逐决策 13 artifact
        # 全齐 + checksum 复验」为界,半截决策本来就会被截断,可观测语义
        # 不变。
        #
        # issue #472:同一 payload 一期编码一次 ——
        # ① features/candidates 截面走 ``decision.canonical_fragments``
        #    (输入 checksum 组装时已编码的 canonical 文本,直接拼接);
        # ② 其余键/其余 stage 走 ``canonical_json_text`` 流式组装(截面分块
        #    编码,小键一次 dumps),checksum = 同一份文本的 sha256;
        # ③ 文本经 ``payload_json`` 直写 JSON 列,驱动不再对 dict 二次
        #    ``json.dumps``(``payload`` 置空占位,需要 dict 的存储实现按需
        #    物化)。checksum / 落库字节逐字节与历史一致(#472 回归测试)。
        stage_payloads = _decision_stage_payloads(decision)
        parent: tuple[str, ...] = ()
        artifacts: list[ResearchArtifact] = []
        for offset, stage in enumerate(_DECISION_STAGES):
            if failure_ctx is not None:
                failure_ctx.stage = stage.value
            payload_text = _decision_stage_text(decision, stage_payloads[stage])
            payload_checksum = stable_checksum_text(payload_text)
            artifact_id, trace_id = _decision_artifact_identity(run_id, decision_index, stage)
            artifact = ResearchArtifact(
                artifact_id=artifact_id,
                run_id=run_id,
                decision_id=decision.decision_id,
                sequence=decision_index * len(_DECISION_STAGES) + offset,
                stage=stage,
                trace_id=trace_id,
                parent_trace_ids=parent,
                payload={},
                payload_json=payload_text,
                checksum=payload_checksum,
            )
            artifacts.append(artifact)
            parent = (trace_id,)
        await self._store.append_artifacts(artifacts)

    async def _persist_report(
        self,
        run_id: str,
        decision_count: int,
        report: object,
        *,
        failure_ctx: FailureContext | None = None,
        partial_failure: dict[str, JsonValue] | None = None,
    ) -> None:
        if failure_ctx is not None:
            failure_ctx.stage = ResearchRunStage.REPORT.value
        payload = to_json_value({"report": report})
        assert isinstance(payload, dict)
        report_checksum = stable_checksum_normalized(payload)
        if partial_failure is not None:
            # issue #304:report JSON 内标注 partial 与失败决策定位。成功路径
            # 不注入任何键,report artifact 的 checksum 逐字节零漂移。
            report_payload = payload["report"]
            assert isinstance(report_payload, dict)
            report_payload["partial"] = True
            report_payload["constraint_failure"] = partial_failure
        # issue #472:payload_json 直写 JSON 列(driver 不再对 dict 二次
        # json.dumps);文本取自注入 partial 之后的最终 payload,与 payload
        # 语义一致;checksum 仍按 #304 口径取自注入之前(既有语义不变)。
        report_text = canonical_json_normalized(payload)
        await self._store.append_artifact(
            ResearchArtifact(
                artifact_id=f"{run_id}:A:report",
                run_id=run_id,
                decision_id=None,
                sequence=decision_count * DECISION_STAGE_COUNT,
                stage=ResearchRunStage.REPORT,
                trace_id=f"RRT-{stable_checksum('report')[:24]}",
                parent_trace_ids=(),
                payload=payload,
                payload_json=report_text,
                checksum=report_checksum,
            )
        )

    @staticmethod
    def _with_decision_id(
        run_id: str, index: int, decision: DecisionBundle
    ) -> DecisionBundle:
        expected = f"{run_id}:D:{index:08d}"
        if decision.decision_id and decision.decision_id != expected:
            raise ResearchRunConflictError(
                f"decision_id 应为 {expected},收到 {decision.decision_id}"
            )
        return replace(decision, decision_id=expected)

    @staticmethod
    def _validate_decision(
        decision: DecisionBundle,
        *,
        manifest: ResearchRunManifest,
        position_quantities: dict[tuple[str, ResearchPositionSide], Decimal],
        seen_fill_ids: set[str],
    ) -> None:
        evidence = decision.pipeline_evidence
        if evidence is None:
            raise ResearchConstraintViolationError(
                "缺少正式组合流水线证据,禁止跳过目标/约束/退出/sizing 阶段"
            )
        expected_pipeline = (
            FUTURES_PIPELINE_VERSION
            if manifest.strategy_kind == "futures_tsmom" and FUTURES_INPUT_KEY in manifest.parameters
            else RESEARCH_PORTFOLIO_PIPELINE_VERSION
        )
        if evidence.pipeline_version != expected_pipeline:
            raise ResearchConstraintViolationError(
                f"不支持的组合流水线版本: {evidence.pipeline_version}"
            )
        if evidence.manifest_input_checksum != manifest.input_checksum:
            raise ResearchConstraintViolationError(
                "组合流水线证据未绑定当前冻结 manifest"
            )
        if evidence.output_checksum != pipeline_output_checksum(decision):
            raise ResearchConstraintViolationError("组合流水线产物校验和不一致")
        if not decision.constraints:
            raise ResearchConstraintViolationError("缺少组合约束阶段")
        failed_hard = [
            item.constraint
            for item in decision.constraints
            if item.hard and not item.passed
        ]
        if evidence.hard_constraints_passed != (not failed_hard):
            raise ResearchConstraintViolationError(
                "流水线证据的硬约束状态与约束产物不一致"
            )
        if failed_hard:
            raise ResearchConstraintViolationError(
                f"硬约束未通过,禁止生成研究订单或晋级: {failed_hard}"
            )
        tiers = {item.tier for item in decision.capital_feasibility}
        if tiers != {"100k", "200k", "500k"}:
            raise ResearchConstraintViolationError(
                f"资金可行性必须覆盖 100k/200k/500k,实际为 {sorted(tiers)}"
            )
        feasibility_checksums = {
            item.input_checksum for item in decision.capital_feasibility
        }
        if len(feasibility_checksums) != 1:
            raise ResearchConstraintViolationError(
                "三个资金档位必须引用同一冻结可行性输入"
            )
        candidate_symbols = {
            item.symbol for item in decision.candidates if item.included
        }
        signal_symbols = {item.symbol for item in decision.signals}
        if not signal_symbols <= candidate_symbols:
            raise ResearchConstraintViolationError(
                "信号包含未通过候选池筛选的标的"
            )
        target_symbols = {
            item.symbol
            for item in (
                *decision.targets_before_constraints,
                *decision.targets_after_constraints,
                *decision.targets_after_risk,
            )
        }
        # issue #452:再平衡带保留的无信号持仓是设计意图(控制换手、维持已
        # 成交持仓),不算「来历不明」—— 校验放宽为 targets ⊆ signals 与
        # band_retained 的并集;既无信号又无带保留记录的目标仍 fail-closed
        # 拒绝(防线收窄而非取消)。
        unexplained = target_symbols - signal_symbols
        band_retained = unexplained & _band_retained_symbols(decision.constraints)
        turnover_retained = (
            _turnover_retained_symbols(decision, position_quantities)
            if unexplained and manifest.parameters.get("turnover_projection_policy_version")
            == TURNOVER_PROJECTION_POLICY_VERSION else frozenset()
        )
        if unexplained - band_retained - turnover_retained:
            raise ResearchConstraintViolationError(
                "目标仓位包含没有标准化信号的标的"
            )
        if band_retained:
            logger.warning(
                "research_run.band_retained_without_signal",
                run_id=manifest.run_id,
                business_date=decision.business_date.isoformat(),
                symbols=sorted(band_retained),
                message="目标仓位含再平衡带保留的无信号持仓,校验按 #452 豁免",
            )

        instruction_by_id = {
            item.instruction_id: item for item in decision.rebalance_plan
        }
        if len(instruction_by_id) != len(decision.rebalance_plan):
            raise ResearchRunConflictError("研究调仓指令不允许重复")
        order_by_id = {item.research_order_id: item for item in decision.orders}
        open_policy = raw_open_policy(manifest.parameters)
        orders_by_instruction: dict[str, list[ResearchOrder]] = defaultdict(list)
        for order in decision.orders:
            instruction = instruction_by_id.get(order.instruction_id)
            if instruction is None:
                raise ResearchRunConflictError(
                    f"研究订单 {order.research_order_id} 找不到调仓指令"
                )
            if order.symbol != instruction.symbol or order.action is not instruction.action:
                raise ResearchRunConflictError("研究订单与调仓指令方向/标的不一致")
            if order.quantity > abs(instruction.delta_quantity):
                raise ResearchRunConflictError("研究订单数量超过调仓指令数量")
            if (order.raw_open is None) != (open_policy is None):
                raise ResearchRunConflictError("开盘订单证据与冻结执行规则不一致")
            orders_by_instruction[order.instruction_id].append(order)
        missing_orders = sorted(set(instruction_by_id) - set(orders_by_instruction))
        if missing_orders:
            raise ResearchRunConflictError(
                f"调仓指令缺少研究订单证据: {missing_orders}"
            )
        if open_policy is None and any(len(items) != 1 for items in orders_by_instruction.values()):
            raise ResearchRunConflictError("第一阶段每条调仓指令必须对应唯一研究订单")
        for symbol, credited in decision.ledger.corporate_action_share_credits.items():
            key = (symbol, ResearchPositionSide.LONG)
            established_this_period = open_policy is not None and any(
                fill.symbol == symbol and fill.action is ResearchFillAction.OPEN_LONG
                for fill in decision.fills
            )
            if (
                manifest.parameters.get("execution_price_mode") != "verified_raw"
                or (key not in position_quantities and not established_this_period)
            ):
                raise ResearchRunConflictError(f"{symbol} 公司行动到账缺少历史研究持仓")
            position_quantities[key] += credited
        fill_quantities: dict[str, Decimal] = defaultdict(Decimal)
        for fill in decision.fills:
            if expected_pipeline == FUTURES_PIPELINE_VERSION and (
                fill.trading_date is None or fill.trading_date <= decision.business_date
                or fill.filled_at <= decision.decision_at
                or fill.quantity != fill.quantity.to_integral_value()
            ):
                raise ResearchRunConflictError("期货成交必须由后续交易日的可见行情和整手数量驱动")
            if fill.research_fill_id in seen_fill_ids:
                raise ResearchRunConflictError(f"重复成交: {fill.research_fill_id}")
            seen_fill_ids.add(fill.research_fill_id)
            matched_order = order_by_id.get(fill.research_order_id)
            if matched_order is None:
                raise ResearchRunConflictError(
                    f"成交 {fill.research_fill_id} 找不到研究订单"
                )
            if (
                fill.action is not matched_order.action
                or fill.symbol != matched_order.symbol
            ):
                raise ResearchRunConflictError("成交与订单方向/标的不一致")
            order_evidence = matched_order.raw_open
            if order_evidence is not None and (
                order_evidence.submitted_at is None or fill.filled_at != order_evidence.attempted_at
            ):
                raise ResearchRunConflictError("原价成交必须对应已申报订单及其冻结尝试时点")
            fill_quantities[matched_order.research_order_id] += fill.quantity
            side, delta = _position_delta(fill.action, fill.quantity)
            key = (fill.symbol, side)
            position_quantities[key] += delta
            if position_quantities[key] < 0:
                raise ResearchRunConflictError(f"{fill.symbol} 成交导致负持仓")
        for order_id, quantity in fill_quantities.items():
            if quantity > order_by_id[order_id].quantity:
                raise ResearchRunConflictError(f"订单 {order_id} 超量成交")
        for order in decision.orders:
            filled = fill_quantities.get(order.research_order_id, Decimal())
            if order.status is ResearchOrderStatus.FILLED and filled != order.quantity:
                raise ResearchRunConflictError("FILLED 研究订单的成交数量必须等于委托数量")
            if order.status is ResearchOrderStatus.PARTIALLY_FILLED and not (
                Decimal() < filled < order.quantity
            ):
                raise ResearchRunConflictError(
                    "PARTIALLY_FILLED 研究订单必须存在小于委托量的正成交"
                )
            if order.status in (ResearchOrderStatus.REJECTED, ResearchOrderStatus.EXPIRED) and filled:
                raise ResearchRunConflictError("被拒绝或已到期的研究订单不能存在成交")
        if open_policy is not None:
            calendar = frozen_raw_open_calendar(manifest.parameters)
            if calendar is None:
                raise ResearchRunConflictError("原价开盘订单缺少冻结交易日历")
            sessions = open_policy.sessions(calendar, decision.business_date)
            expected_times = tuple(datetime.combine(day, clock_time(1, 30), UTC) for day in sessions)
            for instruction_id, attempts in orders_by_instruction.items():
                if len(attempts) > 2:
                    raise ResearchRunConflictError("原价研究订单只允许一次续单")
                remaining = abs(instruction_by_id[instruction_id].delta_quantity)
                parent = None
                for attempt_index, order in enumerate(attempts):
                    order_evidence = order.raw_open
                    assert order_evidence is not None
                    if (
                        order_evidence.requested_quantity != remaining
                        or order_evidence.parent_order_id != (parent.research_order_id if parent else None)
                        or order_evidence.attempted_at != expected_times[attempt_index]
                        or order_evidence.attempted_at <= decision.decision_at
                        or (attempt_index < len(attempts) - 1 and order_evidence.expired_quantity != 0)
                    ):
                        raise ResearchRunConflictError("原价续单数量、时点或原单引用不一致")
                    remaining -= fill_quantities.get(order.research_order_id, Decimal())
                    parent = order
                assert parent is not None
                assert parent.raw_open is not None
                if parent.raw_open.expired_quantity != remaining:
                    raise ResearchRunConflictError("原价订单最终到期数量与成交不一致")

        reported = {
            (item.symbol, item.position_side): item.quantity
            for item in decision.positions
            if item.quantity != 0
        }
        expected = {
            key: quantity for key, quantity in position_quantities.items() if quantity != 0
        }
        if reported != expected:
            raise ResearchRunConflictError(
                "持仓必须由成交驱动。已验证到账的公司行动可以更新股份: "
                f"expected={expected}, reported={reported}"
            )
        market_value = sum((item.market_value for item in decision.positions), Decimal())
        if abs(market_value - decision.ledger.market_value) > Decimal("0.01"):
            raise ResearchRunConflictError("ledger.market_value 与持仓市值不一致")
        if decision.ledger.realized_pnl != sum(
            (item.realized_pnl for item in decision.positions), Decimal()
        ):
            raise ResearchRunConflictError("已实现盈亏与持仓归集不一致")
        if decision.ledger.unrealized_pnl != sum(
            (item.unrealized_pnl for item in decision.positions), Decimal()
        ):
            raise ResearchRunConflictError("未实现盈亏与持仓归集不一致")

    @staticmethod
    def _validate_report(
        manifest: ResearchRunManifest,
        decisions: Sequence[DecisionLedgerView],
        report: object,
        *,
        partial: bool = False,
    ) -> None:
        from finboard_backtest.research_run.contracts import ResearchRunReport

        if not isinstance(report, ResearchRunReport):
            raise ResearchRunConflictError("适配器必须返回 ResearchRunReport")
        if report.strategy_kind != manifest.strategy_kind:
            raise ResearchRunConflictError("报告策略类型与 manifest 不一致")
        if report.decision_count != len(decisions):
            raise ResearchRunConflictError("报告决策数量不一致")
        if report.order_count != sum(len(item.orders) for item in decisions):
            raise ResearchRunConflictError("报告订单数量不一致")
        if report.fill_count != sum(len(item.fills) for item in decisions):
            raise ResearchRunConflictError("报告成交数量不一致")
        if report.execution_mode is not execution_mode_for(manifest.parameters):
            raise ResearchRunConflictError("报告执行模式与 manifest 参数不一致")
        if decisions:
            last = decisions[-1].ledger
            if report.equity_curve:
                # 多期回放:期末权益按全区间每日权益曲线最后一个交易日计值
                # (行情会持续到发布末端,可能晚于最后一次成交执行日)。
                if report.final_equity != report.equity_curve[-1].equity:
                    raise ResearchRunConflictError("报告期末权益与权益曲线不一致")
            elif report.final_equity != last.equity:
                raise ResearchRunConflictError("报告期末权益与账本不一致")
            expected_cash = last.cash
            if manifest.parameters.get("execution_price_mode") == "verified_raw":
                if report.equity_curve and report.equity_curve[-1].cash is not None:
                    expected_cash = report.equity_curve[-1].cash
                elif not partial or report.equity_curve:
                    raise ResearchRunConflictError("未复权账本缺少期末现金证据")
            if report.final_cash != expected_cash:
                raise ResearchRunConflictError("报告期末现金与账本不一致")
            if report.commission_paid != last.fees_paid:
                raise ResearchRunConflictError("报告佣金与账本不一致")
            if report.tax_paid != last.tax_paid:
                raise ResearchRunConflictError("报告税费与账本不一致")
            if report.slippage_paid != last.slippage_paid:
                raise ResearchRunConflictError("报告滑点与账本不一致")
            if report.fill_shortfall != last.fill_shortfall:
                raise ResearchRunConflictError("报告未成交缺口与账本不一致")
        if not report.accounting_invariants_passed:
            raise ResearchRunConflictError("会计恒等式未通过")

    async def _safe_terminal_transition(
        self,
        run_id: str,
        *,
        target: ResearchRunStatus,
        error_code: str,
        error_summary: str,
    ) -> ResearchRunRecord:
        record = await self._require_run(run_id)
        if record.status is ResearchRunStatus.CANCELLED:
            return record
        expected = frozenset(
            status
            for status, targets in _TRANSITIONS.items()
            if target in targets
        )
        if record.status not in expected:
            return record
        transitioned = await self._transition(
            run_id,
            expected=expected,
            target=target,
            error_code=error_code,
            error_summary=error_summary,
        )
        await self._store.checkpoint()
        return transitioned

    async def _transition(
        self,
        run_id: str,
        *,
        expected: frozenset[ResearchRunStatus],
        target: ResearchRunStatus,
        error_code: str | None = None,
        error_summary: str | None = None,
    ) -> ResearchRunRecord:
        for source in expected:
            if target not in _TRANSITIONS[source]:
                raise ResearchRunConflictError(
                    f"非法状态迁移: {source.value} -> {target.value}"
                )
        return await self._store.transition(
            run_id,
            expected=expected,
            target=target,
            error_code=error_code,
            error_summary=error_summary,
        )

    async def _require_run(self, run_id: str) -> ResearchRunRecord:
        record = await self._store.get(run_id)
        if record is None:
            raise ResearchRunConflictError(f"研究运行不存在: {run_id}")
        return record


def _decision_artifact_identity(
    run_id: str, decision_index: int, stage: ResearchRunStage
) -> tuple[str, str]:
    suffix = f"{decision_index:08d}:{stage.value}"
    return f"{run_id}:A:{suffix}", f"RRT-{stable_checksum(suffix)[:24]}"


def _decision_stage_text(decision: DecisionBundle, payload: dict[str, object]) -> str:
    return canonical_json_text(
        {
            "business_date": decision.business_date,
            "decision_at": decision.decision_at,
            **payload,
        },
        fragments=decision.canonical_fragments,
    )


def _checkpoint_matches(
    run_id: str,
    decision_index: int,
    decision: DecisionBundle,
    checkpoint: DecisionCheckpoint,
    *,
    failure_ctx: FailureContext,
) -> bool:
    """核对已复验的源行和当前决策产物,任一差异沿用幂等写入的判定。"""

    if checkpoint.stages is None or decision.canonical_fragments:
        return False
    payloads = _decision_stage_payloads(decision)
    parent: tuple[str, ...] = ()
    for offset, stage in enumerate(_DECISION_STAGES):
        failure_ctx.stage = stage.value
        artifact_id, trace_id = _decision_artifact_identity(run_id, decision_index, stage)
        saved = checkpoint.stages[stage]
        if (
            saved.artifact_id != artifact_id
            or saved.decision_id != decision.decision_id
            or saved.sequence != decision_index * DECISION_STAGE_COUNT + offset
            or saved.trace_id != trace_id
            or saved.parent_trace_ids != parent
        ):
            return False
        if (
            stage not in (ResearchRunStage.UNIVERSE, ResearchRunStage.FEATURES)
            and stable_checksum_text(_decision_stage_text(decision, payloads[stage])) != saved.checksum
        ):
            return False
        parent = (trace_id,)
    return True


async def _report_decision_progress(
    progress: ProgressHook | None, decision_index: int, decision: DecisionBundle,
    work_total: int | None,
) -> None:
    if progress is None:
        return
    for offset, stage in enumerate(_DECISION_STAGES):
        done = decision_index * DECISION_STAGE_COUNT + offset + 1
        phase = _decision_phase(stage.value, decision_index, decision.business_date)
        await _report_progress(progress, done, work_total, phase)


def _decision_stage_payloads(
    decision: DecisionBundle,
) -> dict[ResearchRunStage, dict[str, object]]:
    """单个决策按 13 stage 的 artifact 载荷映射(persist 与测试共用)。

    模块级纯函数:``_persist_decision`` 逐 stage 落库与
    ``test_issue_463_shedding`` 的「瘦身 vs 全量」逐字节对照消费同一映射,
    避免测试镜像 runner 内部结构形成双份漂移源。
    """
    return {
        ResearchRunStage.UNIVERSE: {"candidates": decision.candidates},
        ResearchRunStage.FEATURES: {"features": decision.features},
        ResearchRunStage.SIGNALS: {"signals": decision.signals},
        ResearchRunStage.TARGETS_BEFORE_CONSTRAINTS: {
            "targets": decision.targets_before_constraints
        },
        ResearchRunStage.CONSTRAINTS: {"constraints": decision.constraints},
        ResearchRunStage.TARGETS_AFTER_CONSTRAINTS: {
            "targets": decision.targets_after_constraints
        },
        ResearchRunStage.RISK_EXITS: {
            "outcomes": decision.risk_exits,
            "state": decision.risk_state,
        },
        ResearchRunStage.TARGETS_AFTER_RISK: {
            "targets": decision.targets_after_risk
        },
        ResearchRunStage.CAPITAL_FEASIBILITY: {
            "tiers": decision.capital_feasibility
        },
        ResearchRunStage.REBALANCE_PLAN: {"instructions": decision.rebalance_plan},
        ResearchRunStage.ORDERS: {"orders": decision.orders},
        ResearchRunStage.FILLS: {"fills": decision.fills},
        ResearchRunStage.LEDGER: {
            "positions": decision.positions,
            "ledger": decision.ledger,
            "pipeline_evidence": decision.pipeline_evidence,
        },
    }


def _band_retained_symbols(
    constraints: tuple[ConstraintOutcome, ...],
) -> frozenset[str]:
    """从已持久化的约束审计导出「再平衡带保留且有权重」的标的(issue #452)。

    口径依据 ``build_portfolio`` 带块:真正保留的充要条件是
    ``hold ∧ abs(current) <= max_weight_per_asset ∧ abs(current) > eps``
    —— 对应 outcome ``passed=True ∧ after_value > MAX_WEIGHT_EPSILON``;
    被否决(超 max_weight 或近零持仓)时 ``banded`` 不写入 current,
    ``after_value`` 保持 desired(通常 0),不会进入豁免集。
    不引入新的数据通道,全部读 ``decision.constraints`` 既有审计结构。
    """
    return frozenset(
        outcome.symbol
        for outcome in constraints
        if outcome.constraint == "rebalance_band"
        and outcome.passed
        and outcome.symbol is not None
        and (outcome.after_value or 0.0) > MAX_WEIGHT_EPSILON
    )


def _turnover_retained_symbols(
    decision: DecisionBundle,
    positions: dict[tuple[str, ResearchPositionSide], Decimal],
) -> frozenset[str]:
    caps = {
        outcome.symbol: outcome.before_value
        for outcome in decision.constraints
        if outcome.constraint == "turnover_retained_position" and outcome.passed
        and outcome.symbol is not None and outcome.before_value is not None
        and 0 < (outcome.after_value or 0) <= outcome.before_value + MAX_WEIGHT_EPSILON
        and positions.get((outcome.symbol, ResearchPositionSide.LONG), Decimal()) > 0
    }
    unverified = {target.symbol for target in decision.targets_before_constraints}
    unverified.update(
        target.symbol
        for target in (*decision.targets_after_constraints, *decision.targets_after_risk)
        if target.weight > caps.get(target.symbol, 0.0) + MAX_WEIGHT_EPSILON
    )
    unverified.update(
        item.symbol for item in decision.rebalance_plan
        if item.action is ResearchFillAction.OPEN_LONG
    )
    unverified.update(
        item.symbol for item in decision.orders
        if item.action is ResearchFillAction.OPEN_LONG
    )
    return frozenset(caps.keys() - unverified)


def _decision_phase(stage_value: str, decision_index: int, business_date: object) -> str:
    """决策执行期 phase 编码(issue #308):``research_run:<stage>#<序号>@<日期>``。

    序号 1-based;``business_date`` 为 :class:`datetime.date`(isoformat 即
    ``YYYY-MM-DD``)。job 视图与前端任务中心按此格式解析出「当前第几个决策 /
    哪个决策日」,不再只能靠 ``(done-1)//13`` 反推序号。
    """

    date_text = (
        business_date.isoformat()
        if hasattr(business_date, "isoformat")
        else str(business_date)
    )
    return f"research_run:{stage_value}#{decision_index + 1}@{date_text}"


async def _report_progress(
    progress: ProgressHook,
    done: int,
    total: int | None,
    phase: str,
) -> None:
    """尽力而为上报进度;上报失败不得影响运行状态机(仅可观测性,issue #188)。

    ``asyncio.CancelledError``(BaseException)不被 suppress 捕获,协作式取消仍能
    透传;其余错误(如任务行被并发删除)静默忽略。
    """

    with contextlib.suppress(Exception):
        await progress(done, total, phase)


def _position_delta(
    action: ResearchFillAction, quantity: Decimal
) -> tuple[ResearchPositionSide, Decimal]:
    if action is ResearchFillAction.OPEN_LONG:
        return ResearchPositionSide.LONG, quantity
    if action is ResearchFillAction.CLOSE_LONG:
        return ResearchPositionSide.LONG, -quantity
    if action is ResearchFillAction.OPEN_SHORT:
        return ResearchPositionSide.SHORT, quantity
    return ResearchPositionSide.SHORT, -quantity


def _stable_decision_suffix(decision_id: str | None) -> str | None:
    if decision_id is None:
        return None
    marker = ":D:"
    return decision_id.split(marker, 1)[1] if marker in decision_id else decision_id


__all__ = ["ResearchRunCoordinator"]
