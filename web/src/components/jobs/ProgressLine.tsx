import { Progress } from "@/components/ui/progress";
import { isJobTerminal, jobProgressPercent, type JobOut } from "@/lib/api";
import { formatJobElapsed, JOB_STATUS_LABELS, parseJobPhase } from "@/lib/jobs";
import { useT, type LocalizedText } from "@/i18n";
import { cn, formatDateTime, timeAgo } from "@/lib/utils";

const bundlePhases: Record<string, LocalizedText> = {
  bundle_validate: { zh: "核对清单", en: "Checking manifests" },
  bundle_export: { zh: "正在导出", en: "Exporting" },
  bundle_import: { zh: "正在校验归档", en: "Verifying archive" },
  bundle_extract: { zh: "正在解包并校验文件", en: "Extracting and verifying files" },
  bundle_register: { zh: "正在登记发布", en: "Registering releases" },
  bundle_complete: { zh: "已完成", en: "Complete" },
};

function phaseTextOf(phase: string | null, { t, tl }: ReturnType<typeof useT>): string | null {
  if (phase && bundlePhases[phase]) return tl(bundlePhases[phase]);
  const info = parseJobPhase(phase);
  if (info?.load) return t("jobs.phaseLoad", info.load);
  if (info?.decision) return t("jobs.phaseDecision", { ...info.decision, stage: info.stage });
  return phase;
}

export interface ProgressLineProps {
  job: JobOut;
  variant?: "row" | "detail";
  phaseLabel?: string;
  ariaLabel?: string;
  showStatus?: boolean;
}

export function ProgressLine({ job, variant = "row", phaseLabel, ariaLabel, showStatus = false }: ProgressLineProps) {
  const i18n = useT();
  const { t, tl, lang } = i18n;
  const compact = variant === "row";
  const moving = job.status === "running" || job.status === "cancel_requested";
  const terminal = isJobTerminal(job);
  const percent = jobProgressPercent(job);
  const phaseText = phaseLabel ?? phaseTextOf(job.phase, i18n);
  // The server resets started_at on a new attempt. Freeze the prior attempt while waiting.
  const stoppedAt = job.finished_at ?? (job.status === "retry_waiting" ? job.updated_at : null);
  const endMs = moving ? Date.now() : stoppedAt ? Date.parse(stoppedAt) : null;
  const elapsed = endMs == null ? null : formatJobElapsed(job.started_at, lang, endMs);
  const updated = job.updated_at && !Number.isNaN(Date.parse(job.updated_at));
  const counts = percent === null
    ? t("jobs.progressCountUnknownTotal", { done: job.progress_done })
    : [job.progress_done, job.progress_total].join(" / ") + " · " + percent + "%";

  return (
    <div className={cn("min-w-0 space-y-1", compact && "min-w-36")} data-job-progress={job.status} data-variant={variant}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        {showStatus && <span className="text-xs font-medium">{tl(JOB_STATUS_LABELS[job.status])}</span>}
        {percent !== null && (
          <Progress
            value={percent}
            className={compact ? "w-20" : "w-56 max-w-full"}
            indicatorClassName={terminal ? "bg-muted-foreground/40" : undefined}
            aria-label={ariaLabel ?? t("jobs.progressAria")}
            aria-valuetext={counts}
          />
        )}
        <span className="font-mono text-xs tabular-nums text-muted-foreground">{counts}</span>
      </div>
      {phaseText && <p className="break-words text-xs text-muted-foreground" title={job.phase ?? undefined}>{phaseText}</p>}
      <p className="flex flex-wrap gap-x-2 text-xs text-muted-foreground">
        {elapsed && <span>{t(moving ? "jobs.elapsed" : "jobs.elapsedTerminal", { duration: elapsed })}</span>}
        {updated && <time dateTime={job.updated_at} title={formatDateTime(job.updated_at)}>
          {t("jobs.updatedAgo", { ago: timeAgo(job.updated_at, lang) })}
        </time>}
      </p>
      {!compact && job.status === "running" && <p className="text-xs text-muted-foreground">{t("jobs.etaUnavailable")}</p>}
    </div>
  );
}
