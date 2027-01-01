import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowRightLeft } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ErrorState, LoadingState } from "@/components/ui/states";
import { useT } from "@/i18n";
import { researchRunApi } from "@/lib/research";
import { topicRunApi, type TopicRunLink } from "@/lib/research-workspace";
import { archivedMetrics, compareInputs, type ReviewRecord } from "@/lib/run-comparison";
import { topicRunLink } from "@/lib/topic-navigation";
import { formatDateTime, formatPercent } from "@/lib/utils";

const validId = (id: string) => /^RR-[A-Za-z0-9_-]{1,96}$/.test(id);

async function readPair(topic: string, first: string, second: string) {
  const ids = [first, second];
  const links = await Promise.all(ids.map((id) => topicRunApi.get(topic, id)));
  if (links.some((link, index) => !link || link.topic_id !== topic || link.run_id !== ids[index] || link.run_status !== "completed")) {
    throw new Error("unverified_topic_links");
  }
  // Request only the two selected records, after confirming both belong to this topic.
  const runs = await Promise.all(ids.map((id) => researchRunApi.get(id)));
  return runs.map((run, i) => {
    const link = links[i];
    if (run.run_id !== link.run_id || run.status !== "completed"
      || (run.manifest?.run_id != null && run.manifest.run_id !== run.run_id)
      || (link.manifest_checksum && run.manifest_checksum !== link.manifest_checksum)
      || (link.result_checksum && run.result_checksum !== link.result_checksum)) {
      throw new Error("changed_report_reference");
    }
    return { link, run };
  });
}

export default function TopicComparison({ topic, rows }: { topic: string; rows: TopicRunLink[] }) {
  const { lang } = useT();
  const t = (zh: string, en: string) => lang === "zh" ? zh : en;
  const [params, setParams] = useSearchParams();
  const a = params.get("compareA") ?? "";
  const b = params.get("compareB") ?? "";
  const [left, setLeft] = useState(a);
  const [right, setRight] = useState(b);
  const [choosing, setChoosing] = useState(false);
  const active = params.has("compareA") || params.has("compareB");
  const safe = validId(a) && validId(b) && a !== b && params.get("topic") === topic
    && ["topic", "compareA", "compareB"].every((key) => params.getAll(key).length === 1);
  const completed = rows.filter((item) => item.topic_id === topic && item.run_status === "completed" && validId(item.run_id));
  const review = useQuery({
    queryKey: ["compare-reports", topic, a, b],
    queryFn: () => readPair(topic, a, b),
    enabled: active && safe, retry: false, gcTime: 0,
  });

  function navigate(show: boolean) {
    const next = new URLSearchParams(params);
    next.set("section", "runs");
    if (show) {
      next.set("compareA", left);
      next.set("compareB", right);
    } else {
      next.delete("compareA");
      next.delete("compareB");
    }
    setParams(next);
    setChoosing(false);
  }

  if (!active && completed.length < 2) return null;
  if (!active && !choosing) return (
    <Button variant="outline" className="min-h-11 sm:min-h-9" onClick={() => setChoosing(true)}>
      <ArrowRightLeft className="mr-1 size-4" aria-hidden />
      {t("对照两次运行", "Compare two runs")}
    </Button>
  );

  function select(label: string, value: string, other: string, change: (s: string) => void) {
    return (
      <label className="grid min-w-0 gap-1">
        {label}
        <select className="h-11 min-w-0 max-w-full rounded-md border bg-background px-2" value={value}
          onChange={(event) => change(event.target.value)}>
          <option value="">{t("选择已完成的运行", "Choose a completed run")}</option>
          {completed.map((run) => (
            <option key={run.run_id} value={run.run_id} disabled={other === run.run_id}>
              {run.goal_version} · {run.run_completed_at ? formatDateTime(run.run_completed_at) + " · " : ""}{run.run_id}
            </option>
          ))}
        </select>
      </label>
    );
  }

  return (
    <section className="min-w-0 scroll-mt-16 space-y-3 border-y py-3 text-sm [overflow-wrap:anywhere]" aria-labelledby="compare-heading">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 id="compare-heading" className="font-semibold">{t("同课题报告对照", "Compare reports in this topic")}</h4>
        <Button variant="outline" size="sm" className="min-h-11 sm:min-h-8" onClick={() => active ? navigate(false) : setChoosing(false)}>
          {t("关闭对照", "Close comparison")}
        </Button>
      </div>
      {!active ? (
        <>
          <p className="text-muted-foreground">{t("从已加载的记录中选择两次。需要更早的报告时，先在下方加载更多。这里只读取历史报告。", "Choose two loaded runs. Load older entries below if needed. Comparing reads archived reports only.")}</p>
          <div className="grid gap-3 md:grid-cols-2">
            {select(t("报告 A", "Report A"), left, right, setLeft)}
            {select(t("报告 B", "Report B"), right, left, setRight)}
          </div>
          <Button disabled={left === right || ![left, right].every((id) => completed.some((r) => r.run_id === id))} onClick={() => navigate(true)}>
            {t("核对两份报告", "Check both reports")}
          </Button>
        </>
      ) : !safe ? <p role="alert">{t("链接不完整或重复。请关闭对照并重新选择。", "The link is incomplete or duplicated. Close and select two distinct reports.")}</p>
        : review.isLoading ? <LoadingState rows={3} />
          : review.isError || !review.data ? <ErrorState title={t("无法核实这两份原报告", "Could not verify both original reports")}
            message={t("请检查关联、状态与权限。不会替换成其他运行。", "Check links, status and access. No substitute run will be used.")}
            onRetry={() => void review.refetch()} />
            : <Review topic={topic} records={review.data} />}
    </section>
  );
}

function Review({ topic, records }: { topic: string; records: ReviewRecord[] }) {
  const { lang } = useT();
  const t = (zh: string, en: string) => lang === "zh" ? zh : en;
  const comparison = compareInputs(records[0], records[1], lang);
  const metrics = records.map((item) => archivedMetrics(item.run));
  const grid = "grid min-w-0 grid-cols-2 gap-2 py-2 lg:grid-cols-[11rem_minmax(0,1fr)_minmax(0,1fr)]";
  const label = "col-span-2 font-medium lg:col-span-1";
  const metricRows = [
    { key: "portfolio", name: t("策略收益", "Strategy return") },
    { key: "benchmark", name: t("基准收益", "Benchmark return") },
    { key: "relative", name: t("相对基准", "Excess return") },
    { key: "drawdown", name: t("最大回撤", "Maximum drawdown") },
  ] as const;
  const equalRows = comparison.rows.filter((row) => row.state === "same");
  const unresolved = [...comparison.differences, ...comparison.missing];
  const renderInput = (row: typeof comparison.rows[number]) => (
    <div key={row.name} className={grid}>
      <div className={label}>{row.name}
        {row.state !== "same" && <span className="ml-2 text-xs text-warning">
          {row.state === "different" ? t("不同", "Different") : t("待核实", "Unverified")}
        </span>}
      </div>
      {[row.first, row.second].map((value, index) => (
        <div key={index} className="min-w-0 whitespace-pre-line text-sm leading-6 tabular-nums">
          <span className="mr-1 text-xs text-muted-foreground lg:sr-only">{index ? "B" : "A"}</span>{value ?? "—"}
        </div>
      ))}
      {row.note && <p className="col-span-full text-xs text-muted-foreground">{row.note}</p>}
    </div>
  );
  const partial = metricRows.some((row) => metrics.some((result) => result[row.key] == null));
  return (
    <>
      <div role="status" className="space-y-1 rounded-md bg-muted/50 p-3 leading-relaxed">
        <h5 className="font-semibold">{comparison.matched
          ? t("列出的输入一致", "Listed inputs match")
          : t("不能直接按收益排名", "Returns alone are not comparable")}</h5>
        {!!comparison.differences.length && <p>{t("存在差异", "Different")} · {comparison.differences.map((r) => r.name).join(" / ")}</p>}
        {!!comparison.missing.length && <p>{t("证据不足", "Missing evidence")} · {comparison.missing.map((r) => r.name).join(" / ")}</p>}
        {!comparison.verified && <p>{t("课题关联或报告缺少可核对的归档校验和。请先复核原记录。", "Archive checksums could not be verified against topic references. Review the original records.")}</p>}
        {partial && <p>{t("部分结果缺失或口径冲突，用 — 标出。", "Missing or conflicting results appear as —.")}</p>}
        <p className="text-muted-foreground">{t("下列数值来自各自的冻结报告。差异本身不能证明原因，正式结论需回到对应实验。", "Values come from each archived report. Differences cannot establish cause. Check the corresponding experiment for formal conclusions.")}</p>
      </div>
      <div className="divide-y">
        <div className={grid}>
          <p className={label}>{t("原始报告", "Originals")}</p>
          {records.map(({ run }, index) => (
            <Link key={run.run_id} className="min-w-0 text-primary underline" to={topicRunLink(topic, run.run_id, true)}>
              <strong>{index === 0 ? t("报告 A", "Report A") : t("报告 B", "Report B")}</strong>
              <span className="mt-1 block font-mono text-xs">{run.run_id}</span>
            </Link>
          ))}
        </div>
        {metricRows.map((row) => (
          <div key={row.key} className={grid}>
            <span className={label}>{row.name}</span>
            {metrics.map((item, i) => (
              <span className="tabular-nums" key={i}>
                <span className="mr-1 text-xs text-muted-foreground lg:sr-only">{i ? "B" : "A"}</span>
                {row.key === "drawdown" && item.drawdown != null
                  ? (Math.abs(item.drawdown) * 100).toFixed(2) + "%" : formatPercent(item[row.key])}
              </span>
            ))}
          </div>
        ))}
      </div>
      {!!unresolved.length && <>
        <h5 className="font-semibold">{t("不同或待核实的输入", "Different or unverified inputs")}</h5>
        <div className="divide-y">{unresolved.map(renderInput)}</div>
      </>}
      {!!equalRows.length && <details className="border-y py-1">
        <summary className="min-h-11 cursor-pointer py-3 font-medium text-primary">
          {t("查看一致的输入", "Review matching inputs")} ({equalRows.length})
        </summary>
        <div className="divide-y">{equalRows.map(renderInput)}</div>
      </details>}
      <Link to={"/research/topics?" + new URLSearchParams({ topic, section: "timeline" })}
        className="inline-flex min-h-11 items-center font-medium text-primary underline">
        {t("回到课题工作记录", "Back to topic notes")}
      </Link>
    </>
  );
}
