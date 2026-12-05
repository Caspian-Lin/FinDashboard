import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, ApiError, fetchJSON, isJobRecovering, isJobRunning, type JobOut } from "@/lib/api";
import { catalogApi, type CatalogEntry, type CatalogRelease } from "@/lib/data-catalog";
import { useT } from "@/i18n";

interface BundleRelease {
  release_id: string;
  release_checksum: string;
  dataset_name: string;
  version: string;
  source: string;
  adjustment: string;
  start_date: string;
  end_date: string;
  symbol_count: number;
}

interface BundlePreview {
  format: string;
  bundle_id: string;
  checksum: string;
  archive_bytes: number;
  unpacked_bytes: number;
  releases: BundleRelease[];
  release_conflicts: string[];
  calendar_conflict: boolean;
}

interface ImportDraft {
  key: number;
  name: string;
  source: File | "starter";
  selected: boolean;
  preview?: BundlePreview;
  duplicateOf?: string;
  percent?: number;
  error?: string;
}

interface SubmittedImport {
  jobId: string;
  name?: string;
  preview?: BundlePreview;
}

const importJobsKey = "finboard-release-bundle-import-jobs";
const previousImportJobKey = "finboard-release-bundle-import-job";
const portableKinds = new Set([
  "bars",
  "daily_metrics",
  "financial_indicators",
  "convertible_metrics",
  "income_statements",
  "balance_sheets",
  "cashflow_statements",
  "industry_memberships",
  "equity_execution_daily",
  "corporate_actions",
]);

function uploadForPreview(file: File, onProgress: (percent: number) => void): Promise<BundlePreview> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", "/api/data/bundles/preview");
    request.setRequestHeader("Content-Type", "application/zip");
    request.responseType = "json";
    request.upload.addEventListener("progress", (event) => {
      if (event.lengthComputable) onProgress(Math.floor((event.loaded / event.total) * 100));
    });
    request.addEventListener("load", () => {
      if (request.status >= 200 && request.status < 300 && request.response) {
        resolve(request.response as BundlePreview);
      } else {
        const detail = (request.response as { detail?: unknown } | null)?.detail;
        reject(new Error(typeof detail === "string" ? detail : `${request.status}`));
      }
    });
    request.addEventListener("error", () => reject(new Error("bundle_connection_lost")));
    request.addEventListener("abort", () => reject(new Error("bundle_upload_interrupted")));
    request.send(file);
  });
}

function prettySize(bytes: number): string {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GiB`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / 1024 ** 2).toFixed(2)} MiB`;
}

function useBundleJob(jobId: string | undefined) {
  return useQuery({
    queryKey: ["job", jobId],
    queryFn: () => api.getJob(jobId ?? ""),
    enabled: Boolean(jobId),
    refetchInterval: ({ state: { data, error } }) => {
      if (error instanceof ApiError && error.status === 404) return false;
      return !data || isJobRunning(data) || isJobRecovering(data) ? 1500 : false;
    },
  });
}

function useStoredExportJob() {
  const key = "finboard-release-bundle-export-job";
  const [id, setId] = React.useState(() => localStorage.getItem(key) ?? undefined);
  function remember(jobId: string | undefined) {
    if (jobId) localStorage.setItem(key, jobId);
    else localStorage.removeItem(key);
    setId(jobId);
  }
  return [id, remember] as const;
}

function readImportJobs(): SubmittedImport[] {
  let previous: string | null = null;
  try {
    previous = localStorage.getItem(previousImportJobKey);
    const saved: unknown = JSON.parse(localStorage.getItem(importJobsKey) ?? "null");
    if (Array.isArray(saved)) {
      return saved.filter((entry): entry is SubmittedImport => typeof entry?.jobId === "string");
    }
  } catch {
    // A damaged browser record must not hide the legacy job or block uploads.
  }
  return previous ? [{ jobId: previous }] : [];
}

function submitBundle(preview: BundlePreview) {
  return fetchJSON<JobOut>("/data/bundles/imports", {
    method: "POST",
    body: JSON.stringify({ bundle_id: preview.bundle_id, checksum: preview.checksum }),
  });
}

function blockedPreview(preview: BundlePreview) {
  return preview.calendar_conflict || preview.release_conflicts.length > 0;
}

function conflictingSelections(rows: ImportDraft[]) {
  const releases = new Map<string, { key: number; id: string; checksum: string }>();
  const conflicts = new Set<number>();
  for (const row of rows) {
    for (const release of row.preview?.releases ?? []) {
      const identity = JSON.stringify([release.dataset_name, release.source, release.version]);
      for (const key of [release.release_id, identity]) {
        const previous = releases.get(key);
        if (previous && (previous.id !== release.release_id || previous.checksum !== release.release_checksum)) {
          conflicts.add(previous.key).add(row.key);
        } else {
          releases.set(key, { key: row.key, id: release.release_id, checksum: release.release_checksum });
        }
      }
    }
  }
  return conflicts;
}

function BundleActivity({ job, jobId, error }: { job?: JobOut; jobId: string; error: Error | null }) {
  const { tl } = useT();
  const queryClient = useQueryClient();
  const cancellation = useMutation({
    mutationFn: () => api.cancelJob(jobId),
    onSuccess: async (updated) => {
      await queryClient.cancelQueries({ queryKey: ["job", jobId] });
      queryClient.setQueryData(["job", jobId], updated);
      void queryClient.invalidateQueries({ queryKey: ["job", jobId] });
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });
    },
  });
  const phase = job?.phase;
  const labels = {
    bundle_validate: tl({ zh: "核对清单", en: "Checking manifests" }),
    bundle_export: tl({ zh: "正在导出", en: "Exporting" }),
    bundle_import: tl({ zh: "正在校验归档", en: "Verifying archive" }),
    bundle_extract: tl({ zh: "正在解包并校验文件", en: "Extracting and verifying files" }),
    bundle_register: tl({ zh: "正在登记发布", en: "Registering releases" }),
    bundle_complete: tl({ zh: "已完成", en: "Complete" }),
  };
  const status = job?.status;
  let message = tl({ zh: "已提交任务", en: "Job submitted" });
  if (error instanceof ApiError && error.status === 404)
    message = tl({ zh: "找不到该任务", en: "Job no longer available" });
  else if (error) message = tl({ zh: "无法读取任务状态", en: "Could not load job status" });
  else if (status === "succeeded") message = labels.bundle_complete;
  else if (status === "failed") message = tl({ zh: "任务失败", en: "Job failed" });
  else if (status === "cancelled") message = tl({ zh: "已取消", en: "Cancelled" });
  else if (status === "cancel_requested") message = tl({ zh: "正在取消", en: "Cancelling" });
  else if (status === "retry_waiting" || isJobRecovering(job))
    message = tl({ zh: "等待恢复", en: "Waiting to resume" });
  else if (status === "interrupted") message = tl({ zh: "任务已中断", en: "Job interrupted" });
  else if (status === "running" && phase && phase in labels) message = labels[phase as keyof typeof labels];
  return (
    <div role="status" className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
      <span>{message}</span>
      <span className="break-all font-mono text-xs text-muted-foreground">{jobId}</span>
      {status === "running" && !!job?.progress_total && (
        <progress aria-label={message} value={job.progress_done} max={job.progress_total} />
      )}
      {status === "failed" && job?.error_summary && (
        <span className="break-words text-destructive">{job.error_summary}</span>
      )}
      <Link className="underline" to={`/jobs?job=${encodeURIComponent(jobId)}`}>
        {tl({ zh: "查看任务", en: "View job" })}
      </Link>
      {!error && (isJobRunning(job) || isJobRecovering(job)) && status !== "cancel_requested" && (
        <Button type="button" size="sm" variant="outline" disabled={cancellation.isPending}
          onClick={() => cancellation.mutate()}>
          {tl({ zh: "取消", en: "Cancel" })}
        </Button>
      )}
      {cancellation.isError && <span className="text-destructive">{tl({ zh: "取消请求失败", en: "Cancel request failed" })}</span>}
    </div>
  );
}

function BundlePreviewDetails({ preview }: { preview: BundlePreview }) {
  const { tl } = useT();
  return (
    <div className="space-y-2">
      <dl className="flex flex-wrap gap-x-5 gap-y-2 text-sm">
        <div><dt className="text-muted-foreground">{tl({ zh: "包格式", en: "Bundle format" })}</dt><dd className="break-all">{preview.format}</dd></div>
        <div><dt className="text-muted-foreground">{tl({ zh: "文件体积", en: "Archive size" })}</dt><dd>{prettySize(preview.archive_bytes)}</dd></div>
        <div><dt className="text-muted-foreground">{tl({ zh: "解包体积", en: "Unpacked size" })}</dt><dd>{prettySize(preview.unpacked_bytes)}</dd></div>
      </dl>
      <ul className="divide-y divide-border border-y">
        {preview.releases.map((item) => (
          <li key={item.release_id} className="py-2 text-sm">
            <div className="break-all font-medium">{item.release_id}</div>
            <div className="break-words text-muted-foreground">{item.dataset_name} · {item.version}</div>
            <div className="break-words text-muted-foreground">{item.source} · {item.adjustment} · {item.start_date} – {item.end_date} · {item.symbol_count} {tl({ zh: "标的", en: "instruments" })}</div>
            <div className="break-all font-mono text-xs text-muted-foreground">SHA-256 {item.release_checksum}</div>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ImportActivity({ item, onImported, onRetry }: {
  item: SubmittedImport;
  onImported: () => void;
  onRetry: (next: SubmittedImport) => void;
}) {
  const { tl } = useT();
  const job = useBundleJob(item.jobId);
  const notified = React.useRef(false);
  React.useEffect(() => {
    if (job.data?.status === "succeeded" && !notified.current) {
      notified.current = true;
      onImported();
    }
  }, [job.data?.status, onImported]);
  const retry = useMutation({
    mutationFn: submitBundle,
    onSuccess: (next) => onRetry({ ...item, jobId: next.job_id }),
  });
  const status = job.data?.status;
  const retryable = status === "failed" || status === "cancelled"
    || (status === "interrupted" && !isJobRecovering(job.data));
  const preview = item.preview;
  return (
    <li className="space-y-2 rounded-md border p-3">
      {item.name && <p className="break-all text-sm font-medium">{item.name}</p>}
      <BundleActivity job={job.data} jobId={item.jobId} error={job.error} />
      {preview && (
        <details className="space-y-2">
          <summary className="cursor-pointer text-sm">{tl({ zh: "发布与校验和", en: "Releases and checksums" })}</summary>
          <BundlePreviewDetails preview={preview} />
        </details>
      )}
      {retryable && preview && (
        <Button size="sm" variant="outline" disabled={retry.isPending} onClick={() => retry.mutate(preview)}>
          {tl({ zh: "重试导入", en: "Retry import" })}
        </Button>
      )}
      {retry.isError && <p role="alert" className="break-words text-sm text-destructive">{tl({ zh: "重试提交失败。", en: "Could not submit the retry." })} {retry.error.message}</p>}
    </li>
  );
}

function BundleImports({ onImported }: { onImported: () => void }) {
  const { tl } = useT();
  const [drafts, setDrafts] = React.useState<ImportDraft[]>([]);
  const [imports, setImports] = React.useState(readImportJobs);
  React.useEffect(() => {
    try {
      localStorage.setItem(importJobsKey, JSON.stringify(imports));
      localStorage.removeItem(previousImportJobKey);
    } catch {
      // The submitted jobs remain available in the task center if browser storage is unavailable.
    }
  }, [imports]);

  function updateDraft(key: number, update: Partial<ImportDraft>) {
    setDrafts((rows) => rows.map((row) => row.key === key ? { ...row, ...update } : row));
  }

  const starter = useQuery({
    queryKey: ["data-bundles", "starter"],
    queryFn: () => fetchJSON<{ available: boolean }>("/data/bundles/starter"),
    retry: false,
  });
  const inspect = useMutation({
    mutationFn: async (rows: ImportDraft[]) => {
      const seen = new Map<string, string>();
      for (const row of rows) {
        if (row.preview && !row.duplicateOf) seen.set(row.preview.checksum, row.name);
      }
      for (const row of rows.filter((entry) => !entry.preview)) {
        updateDraft(row.key, { percent: 0, error: undefined });
        try {
          // The server serializes previews through a shared staging budget.
          const preview = row.source === "starter"
            ? await fetchJSON<BundlePreview>("/data/bundles/starter/preview", { method: "POST" })
            : await uploadForPreview(row.source, (percent) => updateDraft(row.key, { percent }));
          const duplicateOf = seen.get(preview.checksum);
          if (!duplicateOf) seen.set(preview.checksum, row.name);
          updateDraft(row.key, { preview, duplicateOf, selected: !duplicateOf && !blockedPreview(preview), percent: undefined });
        } catch (error) {
          updateDraft(row.key, { error: (error as Error).message, percent: undefined });
        }
      }
    },
  });
  const submit = useMutation({
    mutationFn: async (rows: ImportDraft[]) => {
      for (const row of rows) {
        const preview = row.preview;
        if (!preview || row.duplicateOf || blockedPreview(preview)) continue;
        updateDraft(row.key, { error: undefined });
        try {
          const job = await submitBundle(preview);
          setImports((previous) => [
            ...previous.filter((item) => item.jobId !== job.job_id),
            { jobId: job.job_id, name: row.name, preview },
          ]);
          setDrafts((previous) => previous.filter((draft) => draft.key !== row.key));
        } catch (error) {
          updateDraft(row.key, { error: (error as Error).message });
        }
      }
    },
  });
  const busy = inspect.isPending || submit.isPending;
  const selected = drafts.filter((row) => row.selected);
  const conflicts = conflictingSelections(selected);

  function previewStarter() {
    const name = tl({ zh: "随包合成样例", en: "Bundled synthetic sample" });
    const rows: ImportDraft[] = [{ key: 0, name, source: "starter", selected: false }];
    setDrafts(rows);
    inspect.mutate(rows);
  }

  return (
    <div className="space-y-3">
      <h3 className="text-sm font-semibold">{tl({ zh: "导入发布", en: "Import releases" })}</h3>
      {starter.data?.available && (
        <Button size="sm" className="h-11 sm:h-8" variant="outline" disabled={busy} onClick={previewStarter}>
          {tl({ zh: "预览随包合成样例", en: "Preview bundled synthetic sample" })}
        </Button>
      )}
      <Label htmlFor="bundle-import-file">{tl({ zh: "本机 ZIP 发布包", en: "Local ZIP bundle" })}</Label>
      <Input id="bundle-import-file" type="file" multiple className="h-11 sm:h-9" accept=".zip,application/zip" disabled={busy}
        onChange={(event) => {
          const files = Array.from(event.target.files ?? []);
          if (files.length) setDrafts(files.map((file, key) => ({ key, name: file.name, source: file, selected: false })));
          event.target.value = "";
        }} />
      {drafts.some((row) => row.source !== "starter") && (
        <Button size="sm" className="h-11 sm:h-8" variant="outline" disabled={busy || drafts.every((row) => row.preview)} onClick={() => inspect.mutate(drafts)}>
          {tl({ zh: "上传并预览", en: "Upload and preview" })}
        </Button>
      )}
      {drafts.length > 0 && (
        <ul className="space-y-2">
          {drafts.map((row) => (
            <li key={row.key} className="space-y-2 rounded-md border p-3">
              <p className="break-all text-sm font-medium">{row.name}</p>
              {row.percent !== undefined && (
                <div role="status" className="space-y-1 text-sm">
                  <span>{row.source === "starter" || row.percent === 100 ? tl({ zh: "正在核对清单", en: "Checking manifests" }) : `${row.percent}%`}</span>
                  {row.source !== "starter" && <progress aria-label={tl({ zh: "上传进度", en: "Upload progress" })} value={row.percent} max={100} className="block w-full" />}
                </div>
              )}
              {row.preview && <BundlePreviewDetails preview={row.preview} />}
              {row.preview && blockedPreview(row.preview) && <p role="alert" className="break-words text-sm text-destructive">{tl({ zh: "发布身份或交易日历存在冲突。", en: "Release identity or trading calendar conflicts." })} {row.preview.release_conflicts.join(", ")}</p>}
              {conflicts.has(row.key) && <p role="alert" className="text-sm text-destructive">{tl({ zh: "与其他已选包的发布身份冲突。每个身份只选一份。", en: "Release identity conflicts with another selection. Choose one bundle per identity." })}</p>}
              {row.duplicateOf && <p className="break-words text-sm text-muted-foreground">{tl({ zh: "与同批发布包重复", en: "Duplicates another bundle" })} · {row.duplicateOf}</p>}
              {row.preview && !blockedPreview(row.preview) && !row.duplicateOf && (
                <label className="flex items-center gap-2 break-all text-sm">
                  <input type="checkbox" className="accent-primary" checked={row.selected} disabled={busy}
                    onChange={(event) => updateDraft(row.key, { selected: event.target.checked })} />
                  {tl({ zh: "清单已校验，可导入", en: "Manifest checked, ready to import" })} · {row.name}
                </label>
              )}
              {row.error && <p role="alert" className="break-words text-sm text-destructive">
                {row.preview ? tl({ zh: "导入提交失败。", en: "Import submission failed." }) : tl({ zh: "预览失败。", en: "Preview failed." })} {row.error}
              </p>}
            </li>
          ))}
        </ul>
      )}
      {drafts.some((row) => row.preview) && (
        <Button size="sm" className="h-11 sm:h-8" onClick={() => submit.mutate(selected)} disabled={busy || !selected.length || conflicts.size > 0}>
          {tl({ zh: "确认导入", en: "Confirm import" })}
        </Button>
      )}
      {imports.length > 0 && (
        <ul className="space-y-2">
          {imports.map((item) => <ImportActivity key={item.jobId} item={item} onImported={onImported}
            onRetry={(next) => setImports((previous) => previous.map((job) => job.jobId === item.jobId ? next : job))} />)}
        </ul>
      )}
    </div>
  );
}

export function ReleaseBundlePanel({
  entries, onImported,
}: {
  entries: CatalogEntry[];
  onImported: () => void;
}) {
  const { tl, lang } = useT();
  const section = React.useRef<HTMLElement>(null);
  const [dataset, setDataset] = React.useState("");
  const [chosen, setChosen] = React.useState<CatalogRelease[]>([]);
  const [exportId, setExportId] = useStoredExportJob();

  React.useEffect(() => {
    if (window.location.hash === "#release-bundles") section.current?.scrollIntoView?.();
  }, []);

  const options = entries.filter(
    (entry) => entry.release && portableKinds.has(entry.release.dataset_kind),
  );
  const releases = useQuery({
    queryKey: ["data-catalog", "release-bundle-options", dataset],
    queryFn: () => catalogApi.dataset(dataset),
    enabled: !!dataset,
  });
  const exportJob = useBundleJob(exportId);
  const submitExport = useMutation({
    mutationFn: (releaseIds: string[]) => fetchJSON<{ job_id: string }>("/data/bundles/exports", {
      method: "POST",
      body: JSON.stringify({ release_ids: releaseIds }),
    }),
    onSuccess: (job) => setExportId(job.job_id),
  });
  const busyExport = Boolean(exportId && !exportJob.isError
    && (!exportJob.data || isJobRunning(exportJob.data) || isJobRecovering(exportJob.data)));
  const verifiedExport = exportJob.data?.status === "succeeded" ? exportJob.data.result_ref : null;

  function toggle(release: CatalogRelease) {
    setChosen((previous) => previous.some((item) => item.release_id === release.release_id)
      ? previous.filter((item) => item.release_id !== release.release_id)
      : previous.length < 32 ? [...previous, release] : previous);
  }

  return (
    <section ref={section} id="release-bundles" aria-labelledby="release-bundle-heading" className="scroll-mt-5 space-y-4 border-b pb-4">
      <h2 id="release-bundle-heading" className="text-base font-semibold">
        {tl({ zh: "冻结发布包", en: "Frozen release bundles" })}
      </h2>
      <div className="grid gap-6 xl:grid-cols-2">
        <div className="space-y-3">
          <h3 className="text-sm font-semibold">{tl({ zh: "导出发布", en: "Export releases" })}</h3>
          <Label htmlFor="bundle-export-dataset">{tl({ zh: "数据集", en: "Dataset" })}</Label>
          <select id="bundle-export-dataset" value={dataset} onChange={(event) => setDataset(event.target.value)} className="block min-h-11 w-full max-w-md rounded-md border border-input bg-background px-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring sm:min-h-9">
            <option value="">{tl({ zh: "选择数据集", en: "Select a dataset" })}</option>
            {options.map((entry) => <option key={entry.key} value={entry.key}>{lang === "zh" ? entry.title : entry.title_en}</option>)}
          </select>
          {releases.isFetching && dataset && <p role="status" className="text-sm">{tl({ zh: "正在查询发布", en: "Loading releases" })}</p>}
          {releases.isError && <Button variant="outline" size="sm" onClick={() => void releases.refetch()}>{tl({ zh: "重试查询发布", en: "Retry loading releases" })}</Button>}
          {releases.data && (
            <fieldset className="max-h-52 space-y-1 overflow-auto">
              <legend className="text-sm text-muted-foreground">{tl({ zh: "选择冻结版本", en: "Choose frozen releases" })}</legend>
              {releases.data.releases.filter((release) => portableKinds.has(release.dataset_kind) && ["passed", "warnings"].includes(release.quality_status)).map((release) => (
                <label className="flex items-start gap-2 break-all text-sm" key={release.release_id}>
                  <input className="mt-1 accent-primary" type="checkbox" checked={chosen.some((item) => item.release_id === release.release_id)} onChange={() => toggle(release)} />
                  <span>{release.version} · {release.source} · {release.start_date} – {release.end_date}</span>
                </label>
              ))}
            </fieldset>
          )}
          {chosen.length > 0 && (
            <ul className="space-y-1 text-sm">
              {chosen.map((release) => (
                <li className="flex flex-wrap items-center gap-2 break-all" key={release.release_id}>
                  <span>{release.dataset_name} · {release.version}</span>
                  <Button type="button" variant="ghost" size="sm" onClick={() => toggle(release)}>
                    {tl({ zh: "移除", en: "Remove" })}
                  </Button>
                </li>
              ))}
            </ul>
          )}
          <p className="text-sm text-muted-foreground">
            {tl({ zh: "导出前请核对原数据源的使用与再分发条款。", en: "Check the source terms for use and redistribution before exporting." })}
          </p>
          <Button size="sm" className="h-11 sm:h-8" onClick={() => submitExport.mutate(chosen.map((item) => item.release_id))} disabled={chosen.length === 0 || submitExport.isPending || busyExport}>
            {tl({ zh: "提交导出", en: "Export bundle" })}
          </Button>
          {submitExport.isError && <p role="alert" className="text-sm text-destructive">{tl({ zh: "导出提交失败，请重试。", en: "Export submission failed. Try again." })}</p>}
          {exportId && <BundleActivity job={exportJob.data} jobId={exportId} error={exportJob.error} />}
          {verifiedExport && <Button asChild size="sm" className="h-11 sm:h-8" variant="outline"><a href={`/api/data/bundles/${encodeURIComponent(verifiedExport)}/download`} download>{tl({ zh: "下载发布包", en: "Download bundle" })}</a></Button>}
        </div>
        <BundleImports onImported={onImported} />
      </div>
    </section>
  );
}
