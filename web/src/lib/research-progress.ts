import type { JobOut } from "./api";
import type { Language } from "@/i18n";

export interface ProgressFacts {
  state: string;
  run?: string | null;
  job?: string | null;
  attempt?: number | null;
  limit?: number | null;
  code?: string | null;
  unavailable?: boolean;
  finalUsed?: boolean;
  validation?: boolean;
}

export function jobFacts(job: JobOut): ProgressFacts {
  return {
    state: job.status, job: job.status, run: job.run_status,
    attempt: job.archived_at ? null : job.attempt, limit: job.max_attempts,
    code: job.error_code, validation: job.kind === "validation_experiment",
  };
}

export function guidance(facts: ProgressFacts, lang: Language) {
  const t = (zh: string, en: string) => lang === "zh" ? zh : en;
  const result = (title: string, hint: string, finished = false, replay = false) => ({
    title, hint, finished, replay,
  });
  const status = facts.run && ["completed", "cancelled", "failed", "rejected"].includes(facts.run)
    ? facts.run : facts.job ?? facts.state;
  const unknown = result(t("暂时无法确认状态", "Status unconfirmed"),
    t("重新查询原记录，确认前请勿重复提交。", "Reload the original record before submitting anything else."));
  // A consumed window stays consumed across disconnections, worker retries and failed jobs.
  if (facts.finalUsed || /^(already_unsealed|test_window_already_used)$/.test(facts.code ?? "")) {
    return result(t("最终窗口已使用", "Final window consumed"),
      t("即使任务中断，也不能再次揭盲。请查看原验证记录和执行证据。",
        "Even after an interruption, the final window cannot be reopened. Inspect the original experiment and execution records."), true);
  }
  if (facts.unavailable) return unknown;
  if (facts.run === "completed" && facts.job && ["retry_waiting", "queued", "running", "cancel_requested", "interrupted"].includes(facts.job)) return unknown;
  if (status === "cancel_requested") return result(t("正在取消", "Cancellation requested"),
    t("等待后台确认，暂时保留原任务。", "Keep the original job until cancellation is confirmed."));
  if (status === "retry_waiting" || (status === "interrupted" && facts.attempt != null && facts.limit != null
      && facts.attempt < facts.limit) || (facts.run === "interrupted" && (status === "running" || status === "queued"))) {
    return result(t("正在等待恢复", "Waiting for recovery"),
      t("系统会沿原任务继续检查。可以离开，稍后查看原记录，请勿重复提交。",
        "Recovery uses the same job. You may leave and check it later. Avoid submitting again."));
  }
  if (status === "queued") return result(t("已排队", "Queued"),
    t("正在等待执行，可以离开。回来时从原任务查看进度。", "Waiting to start. You can leave and return to this job later."));
  if (status === "running") return result(t("正在执行", "In progress"),
    t("可以离开页面。研究服务需保持运行，进度以原任务为准。", "You can leave the page. Keep the research service running and check this job for progress."));
  if (status === "succeeded" || status === "completed") {
    if (facts.run && facts.run !== "completed") return unknown;
    if (facts.validation) return result(t("验证流程已结束", "Validation finished"),
      t("请在对应实验中查看假设是否获得支持。", "Open the matching experiment to check whether the hypothesis was supported."), true);
    return result(t("计算已结束", "Processing finished"),
      facts.run === "completed" ? t("打开原报告，核对基准和费用。", "Open the original report to check the benchmark and costs.")
        : t("查看原任务的结果记录。", "Review the result in the original job."), true, facts.run === "completed");
  }
  if (status === "cancelled") return result(t("任务已取消", "Cancelled"),
    t("保留原记录。再次执行前请核对输入。", "The original record is retained. Review inputs before starting a new task."), true);
  if (/scope|drift|manifest_mismatch|release_mismatch|preflight|stale_preview/i.test(facts.code ?? "")) {
    return result(t("数据或预览需要重新核对", "Review data and preview again"),
      t("返回原输入，检查数据范围和版本后重新预览。不会沿用旧预览。", "Check the original data range and versions, then generate a fresh preview."), true);
  }
  if (status === "interrupted") {
    if (!facts.job || facts.attempt == null || facts.limit == null) {
      return result(t("运行中断，恢复状态待确认", "Interrupted. Recovery unconfirmed"),
        t("请先重新查询原任务，确认是否仍在恢复。", "Check the original job to see whether recovery is pending."));
    }
    return result(t("自动恢复已停止", "Automatic recovery stopped"),
      t("保留原任务与诊断。核实原因后再决定下一步。", "Review the original job and diagnostics before deciding how to proceed."), true,
      facts.run === "interrupted" && !facts.validation);
  }
  if (status === "failed" || status === "rejected") return result(t("任务未完成", "Task incomplete"),
    facts.validation ? t("查看原实验的揭盲记录，已使用的窗口不得重开。", "Check the original experiment. A consumed window cannot be reopened.")
      : t("未确认有完整结果。查看失败原因，回到原输入修正后再预览。", "A complete result is unconfirmed. Check the cause, correct the original inputs and preview again."), true);
  return unknown;
}
