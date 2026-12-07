import { ProgressLine } from "@/components/jobs/ProgressLine";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { StatusBadge } from "@/components/ui/status-badge";
import { useT } from "@/i18n";
import type { JobOut } from "@/lib/api";
import { JOB_STATUS_LABELS } from "@/lib/jobs";

export function FeatureSnapshotProgress({ job }: { job: JobOut }) {
  const { t, tl } = useT();
  const failed = job.status === "failed" || job.status === "interrupted" || job.status === "cancelled";
  return (
    <div className="space-y-3 rounded-lg border border-border bg-muted/20 p-4" data-testid="feature-snapshot-progress">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-medium">{t("snapshotProgress.title")}</span>
        <StatusBadge status={job.status}>{tl(JOB_STATUS_LABELS[job.status])}</StatusBadge>
      </div>
      <ProgressLine job={job} variant="detail" ariaLabel={t("snapshotProgress.progressAria")} />
      {failed && (
        <Alert variant="destructive">
          <AlertTitle>{t("snapshotProgress.notSuccessful")}</AlertTitle>
          <AlertDescription>{job.error_summary ?? t("snapshotProgress.noErrorDetail")}</AlertDescription>
        </Alert>
      )}
    </div>
  );
}
