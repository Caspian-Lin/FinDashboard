import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { DataLink as Link } from "@/components/data/DataLink";
import { useReviewState } from "@/lib/data-navigation";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ErrorState, LoadingState } from "@/components/ui/states";
import { StatusBadge } from "@/components/ui/status-badge";
import { useT, type LocalizedText } from "@/i18n";
import { ApiError, api, type InstrumentItem } from "@/lib/api";
import { backfillApi, type BackfillCoverage, type BackfillReceipt, type BackfillSpec } from "@/lib/data-backfill";
import { researchRunApi } from "@/lib/research";
import { topicRunApi } from "@/lib/research-workspace";
import {
  clearReleaseView, dataHref, dataOrigin, normalizeLookupCode, opportunityWindow, validLookupCode, validLookupDate,
} from "@/lib/data-links";

const datasetLabels: Record<string, LocalizedText> = {
  bars: { zh: "日线行情", en: "Daily bars" },
  daily_metrics: { zh: "每日指标", en: "Daily metrics" },
  financial_indicators: { zh: "财务指标", en: "Financial indicators" },
  convertible_metrics: { zh: "可转债指标", en: "Convertible-bond metrics" },
};

const actions: Record<string, LocalizedText> = {
  noop: { zh: "已覆盖", en: "Already covered" },
  reuse: { zh: "复用在途任务", en: "Reuse pending work" },
  sync: { zh: "补齐数据", en: "Fill gaps" },
  sync_publish: { zh: "补齐并生成新发布", en: "Fill gaps and publish a new release" },
  repair: { zh: "按缺口修复", en: "Repair gaps" },
};

function object(value: unknown) {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((entry) => typeof entry === "string") : [];
}

type SelectedInstrument = Pick<InstrumentItem, "code" | "market" | "name" | "instrument_type">;

function ExistingCoverage({ records }: { records: BackfillCoverage[] }) {
  const { tl } = useT();
  const [params] = useSearchParams();
  // Keep the preview mounted when inspecting one of its frozen inputs.
  function releaseSearch(id: string) {
    const next = clearReleaseView(params);
    next.set("release", id);
    return { search: next.toString() };
  }
  return (
    <details className="my-1">
      <summary className="cursor-pointer py-1 text-primary">
        {tl({ zh: "核对已有覆盖来源", en: "Check existing coverage" })} ({records.length})
      </summary>
      <p className="text-xs text-muted-foreground">
        {tl({
          zh: "按来源列出已有区间。单份发布可能只覆盖部分日期或标的。",
          en: "Ranges are listed by source. A release may cover only some dates or symbols.",
        })}
      </p>
      <ul className="mt-1 max-h-56 divide-y overflow-auto text-xs">
        {records.map((record) => (
          <li key={record.kind + ":" + record.id} className="space-y-1 py-2">
            <div className="flex flex-wrap items-center gap-2">
              {record.kind === "release"
                ? <Link className="break-all text-primary underline" to={releaseSearch(record.id)}>{record.id}</Link>
                : <span className="break-all">{record.kind === "batch"
                  ? tl({ zh: "同步批次", en: "Sync batch" })
                  : tl({ zh: "补数请求", en: "Backfill request" })} {record.id}</span>}
              {record.status && <StatusBadge status={record.status} />}
              {record.symbols != null && <span>{tl({ zh: "标的数", en: "Symbols" })} {record.symbols}</span>}
            </div>
            <p className="tabular-nums">{record.ranges.map(([from, to]) => `${from} – ${to}`).join(" / ")}</p>
          </li>
        ))}
      </ul>
    </details>
  );
}

async function findTopicScope({ topicId, fromRun }: { topicId: string | null; fromRun: string | null }) {
  let runId = fromRun;
  if (!runId && topicId) {
    const page = await topicRunApi.list(topicId);
    runId = page.items.find((item) => item.run_status === "completed")?.run_id ?? null;
  }
  if (!runId || !/^RR-[a-zA-Z0-9_.-]{1,127}$/.test(runId)) return null;
  const run = await researchRunApi.get(runId);
  if (run.run_id !== runId || run.status !== "completed") return null;
  const manifest = run.manifest;
  const scope = object(object(manifest.data_scope).scope);
  const spec = object(manifest.strategy_spec);
  const universe = object(scope.universe ?? spec.universe);
  const window = object(scope.decision ?? object(manifest.parameters).research_window);
  const plan = object(spec.validation_plan);
  const benchmarks = strings(scope.benchmarks);
  if (benchmarks.length > 1) return null;
  const benchmark = benchmarks[0] ?? object(manifest.benchmark_config).symbol ?? plan.benchmark_symbol;
  const symbols = strings(universe.explicit_symbols);
  const start = window.decision_start ?? window.start ?? plan.test_start;
  const end = window.decision_end ?? window.end ?? plan.test_end;
  if (!symbols.length || typeof start !== "string" || typeof end !== "string"
    || !validLookupDate(start) || !validLookupDate(end) || start > end) return null;
  const adjustment = scope.bars_adjustment;
  if (adjustment !== "qfq" && adjustment !== "none") return null;
  const datasets = strings(object(scope.datasets).required);
  if (datasets.some((name) => !(name in datasetLabels))) return null;
  return {
    runId, symbols, start, end, benchmark, datasets, adjustment,
    warmup: typeof scope.warmup_sessions === "number" ? scope.warmup_sessions : undefined,
    tail: typeof scope.tail_sessions === "number" ? scope.tail_sessions : undefined,
  };
}

export function BackfillRequestCard({ topicId }: { topicId: string | null }) {
  const { tl } = useT();
  const [params, setParams] = useSearchParams();
  const review = useReviewState();
  const requestId = params.get("backfill");
  const fromRun = params.get("fromRun");
  const lookup = normalizeLookupCode(params.get("lookup") ?? "");
  const suggestedCode = validLookupCode(lookup) ? lookup : "";
  const lookupStart = params.get("lookupStart") ?? "";
  const lookupEnd = params.get("lookupEnd") ?? "";
  const opportunity = opportunityWindow(params);
  // This stock-only request cannot produce the full input set or replace a mixed bars release.
  // Leave publication off and require explicit instrument selection and preview.
  const presetStart = opportunity?.historyYear ? `${String(opportunity.historyYear).padStart(4, "0")}-01-01` : opportunity?.day;
  const [search, setSearch] = useState(suggestedCode);
  const [selected, setSelected] = useState<SelectedInstrument[]>([]);
  const [benchmark, setBenchmark] = useState<SelectedInstrument | null>(null);
  const [start, setStart] = useState(presetStart ?? (suggestedCode && validLookupDate(lookupStart) ? lookupStart : ""));
  const [end, setEnd] = useState(opportunity?.day ?? (suggestedCode && validLookupDate(lookupEnd) ? lookupEnd : ""));
  const [warmup, setWarmup] = useState(opportunity?.mode === "screen" ? 20 : 0);
  const [tail, setTail] = useState(opportunity ? 0 : 1);
  const [source, setSource] = useState("");
  const [adjustment, setAdjustment] = useState<BackfillSpec["scope"]["bars_adjustment"]>(opportunity ? "none" : "qfq");
  const raw = adjustment === "none";
  const [datasets, setDatasets] = useState(["bars"]);
  const [publish, setPublish] = useState(!opportunity);
  const [strict, setStrict] = useState(false);
  const reuseScope = useMutation({
    mutationFn: findTopicScope,
    onSuccess: (scope) => {
      if (!scope) return;
      setSearch("");
      setSelected(scope.symbols.map((code) => ({ code, name: code, market: "", instrument_type: "" })));
      setStart(scope.start);
      setEnd(scope.end);
      setWarmup(scope.warmup ?? 0);
      setTail(scope.tail ?? 1);
      setAdjustment(scope.adjustment === "none" ? "none" : "qfq");
      setDatasets([...new Set(["bars", ...scope.datasets])]);
      setBenchmark(typeof scope.benchmark === "string"
        ? { code: scope.benchmark, market: "", name: scope.benchmark, instrument_type: "" }
        : null);
    },
  });
  const choices = useQuery({
    queryKey: ["backfill-symbol-search", search.trim()],
    queryFn: () => api.getInstruments({ q: search.trim(), limit: 12 }),
    enabled: search.trim().length > 0,
  });
  const preview = useMutation({ mutationFn: backfillApi.preview });
  const [receipt, setReceipt] = useState<BackfillReceipt | null>(null);
  const [confirmRetry, setConfirmRetry] = useState(false);
  function rememberReceipt(nextReceipt: BackfillReceipt) {
    setReceipt(nextReceipt);
    const next = new URLSearchParams(params);
    next.set("backfill", nextReceipt.request_id);
    setParams(next, { state: review });
  }
  const startRequest = useMutation({
    mutationFn: ({ spec, checksum, key }: { spec: BackfillSpec; checksum: string; key: string }) =>
      backfillApi.submit(spec, checksum, key),
    onSuccess: rememberReceipt,
  });
  const retry = useMutation({
    mutationFn: backfillApi.retry,
    onSuccess: (next) => {
      rememberReceipt(next);
      setConfirmRetry(false);
    },
  });
  const savedReceipt = receipt?.request_id === requestId ? receipt : null;
  const detail = useQuery({
    queryKey: ["backfill-receipt", requestId],
    queryFn: () => backfillApi.get(requestId!),
    enabled: !!requestId,
    refetchInterval: (query) => ["queued", "running"].includes(query.state.data?.status ?? savedReceipt?.status ?? "") ? 3000 : false,
  });
  const lastReceipt = detail.data ?? savedReceipt;
  const spec: BackfillSpec = {
    scope: {
      universe: { explicit_symbols: selected.map((item) => item.code),
        markets: selected.every((item) => item.market) ? [...new Set(selected.map((item) => item.market))] : [] },
      decision: { start, end }, benchmarks: benchmark ? [benchmark.code] : [],
      datasets: { required: datasets }, warmup_sessions: warmup, tail_sessions: tail, bars_adjustment: adjustment,
    },
    datasets: datasets.map((dataset) => ({
      dataset, source: dataset === "bars" && !raw ? source || null : "tushare",
      adjustment: dataset === "bars" ? adjustment : "none", publish,
    })),
    quality_profile: strict ? "strict" : "standard",
  };
  const unsupportedStock = raw && selected.some((item) =>
    !/\.(SH|SZ|BJ)$/.test(item.code) || (item.instrument_type && item.instrument_type !== "stock"));
  const valid = selected.length > 0 && !unsupportedStock && validLookupDate(start) && validLookupDate(end) && start <= end
    && Number.isInteger(warmup) && warmup >= 0 && warmup <= 5000
    && Number.isInteger(tail) && tail >= 0 && tail <= 250;
  const matching = JSON.stringify(spec) === JSON.stringify(preview.variables);
  const plan = matching ? preview.data : undefined;
  const blocked = !!plan?.blockers.length || plan?.items.some((item) => item.blockers.length > 0);
  const expired = startRequest.error instanceof ApiError && startRequest.error.status === 409;
  const canRetry = lastReceipt && ["failed", "partial", "cancelled"].includes(detail.data?.status ?? lastReceipt.status);
  const idempotencyKey = plan && `web-${plan.plan_checksum}`;
  const canSubmit = Boolean(valid && plan?.plan_checksum && !blocked && !expired
    && !reuseScope.isPending && !startRequest.isPending && !startRequest.isSuccess);

  return (
    <Card aria-label={tl({ zh: "共享数据补数", en: "Shared data backfill" })} role="region">
      <CardHeader className="pb-3">
        <CardTitle className="text-base">{tl({ zh: "共享数据补数", en: "Shared data backfill" })}</CardTitle>
        {topicId && <Link className="text-sm text-primary underline" to={dataHref({ tab: "overview", ...dataOrigin(params) })}>
          {tl({ zh: "查看来源课题数据范围", en: "Review originating topic scope" })}
        </Link>}
      </CardHeader>
      <CardContent>
        <form className="space-y-4" onSubmit={(event) => event.preventDefault()}>
          {opportunity && (
            <section className="space-y-2 border-l-2 border-warning pl-3 text-sm leading-6">
              <h3 className="font-medium">{opportunity.mode === "carry"
                ? tl({ zh: "方案 D 只能补齐部分输入", en: "Partial backfill for D" })
                : tl({ zh: "规则 C 只能补齐部分输入", en: "Partial backfill for C" })}</h3>
              <p>{tl({
                zh: "默认只补个股未复权日线。含 000300.SH 的行情主发布和执行输入仍需单独核对或导入。",
                en: "Raw stock bars only by default. Check or import bars with 000300.SH and the execution inputs separately.",
              })}</p>
              <p>{opportunity.mode === "carry" ? tl({
                zh: "复排需前三个完整年度的股息记录。请核对长区间的预计请求数和可用配额。",
                en: "Ranking requires three previous years of dividend history. Check the request estimate and quota for long windows.",
              }) : tl({
                zh: "默认在观察日前预热 20 个交易日。请先检查区间和配额。",
                en: "The default adds 20 trading sessions before the observation date. Check the range and quota.",
              })}{" "}{publish ? tl({
                zh: "已启用新发布，个股发布不能替代含指数的原价行情。",
                en: "Publication enabled. Stock-only releases cannot replace raw bars containing the index.",
              }) : tl({
                zh: "当前仅同步，不生成新发布。",
                en: "Sync only. No new release will be created.",
              })}</p>
              {!raw && <p className="font-medium text-warning">{tl({
                zh: "前复权日线无法用于本次复盘。",
                en: "Forward-adjusted bars cannot be used in this review.",
              })}</p>}
              <label className="flex min-h-10 items-center gap-2 font-medium">
                <input type="checkbox" checked={datasets.includes("daily_metrics")}
                  disabled={reuseScope.isPending || startRequest.isPending}
                  onChange={(event) => setDatasets(event.target.checked
                    ? [...datasets, "daily_metrics"] : datasets.filter((item) => item !== "daily_metrics"))} />
                {tl({ zh: "同时补每日指标（全市场）", en: "Include market-wide daily metrics" })}
              </label>
              <p className="text-xs leading-5 text-muted-foreground">{tl({
                zh: "即使只选一只股票，每日指标也按日期请求全市场数据。请先核对已有发布和预估用量。",
                en: "Daily metrics fetch the whole market by date even for a single stock. Check existing releases and estimated usage first.",
              })}</p>
              <div className="flex flex-wrap gap-x-4 gap-y-1">
                <Link className="inline-flex min-h-10 items-center text-primary underline"
                  to={dataHref({ ...dataOrigin(params), tab: "datasets", view: "instruments" })}>
                  {tl({ zh: "返回核对所需发布", en: "Back to required releases" })}
                </Link>
                <a className="inline-flex min-h-10 items-center text-primary underline" href="#release-bundles">
                  {tl({ zh: "前往冻结发布包", en: "Go to frozen release bundles" })}
                </a>
              </div>
            </section>
          )}
          {(topicId || fromRun) && (
            <div className="space-y-2">
              <Button type="button" variant="outline" disabled={reuseScope.isPending || startRequest.isPending}
                onClick={() => { preview.reset(); startRequest.reset(); reuseScope.mutate({ topicId, fromRun }); }}>
                {fromRun
                  ? tl({ zh: "预填来源运行的范围", en: "Use scope from this run" })
                  : tl({ zh: "预填最近研究的范围字段", en: "Prefill Latest Research Scope" })}
              </Button>
              {reuseScope.isSuccess && !reuseScope.data && <p className="text-sm text-muted-foreground">
                {tl({ zh: "没有可直接预填的已完成运行。请核对逐标的范围、复权方式与日期。", en: "No completed run with a reusable scope. Check symbols, adjustment and dates." })}
              </p>}
              {reuseScope.data && <p className="text-sm text-muted-foreground">
                <span className="break-all">{reuseScope.data.runId}</span> · {tl({ zh: "已预填范围，请核对标的、日期、来源和发布选项。", en: "Scope prefilled. Check symbols, dates, source and publishing options." })}
              </p>}
              {reuseScope.error && <p role="alert" className="break-words text-sm text-destructive">{reuseScope.error.message}</p>}
            </div>
          )}
          <fieldset className="space-y-2" disabled={startRequest.isPending || reuseScope.isPending}>
            {suggestedCode && search === suggestedCode && !selected.length && (
              <p className="text-sm text-muted-foreground">
                {tl({ zh: "已带入查询条件。请在搜索结果中选择标的，再核对日期和价格口径。", en: "Search criteria carried over. Select an instrument, then check dates and price adjustment." })}
              </p>
            )}
            <label className="grid gap-1 text-sm">
              {tl({ zh: "搜索标的或基准", en: "Search instruments or benchmarks" })}
              <Input value={search} onChange={(event) => setSearch(event.target.value)} placeholder={tl({ zh: "输入名称或代码", en: "Enter a name or symbol" })} />
            </label>
            {choices.isLoading && <LoadingState rows={1} />}
            {choices.isError && <ErrorState message={choices.error.message} onRetry={() => void choices.refetch()} />}
            {choices.data?.items.length === 0 && <p className="text-sm text-muted-foreground">{tl({ zh: "没有符合的标的", en: "No matching instruments" })}</p>}
            <ul className="max-h-52 space-y-1 overflow-auto">
              {choices.data?.items.map((item) => (
                <li key={item.code} className="flex flex-wrap items-center justify-between gap-1 border-b pb-1 text-sm">
                  <span className="break-words">{item.name} · {item.code}</span>
                  <div className="flex flex-wrap gap-1">
                    {item.instrument_type !== "index" && (
                      <Button type="button" variant="outline" size="sm" disabled={selected.some((row) => row.code === item.code)}
                        onClick={() => setSelected([...selected, item])} aria-label={`${tl({ zh: "选择标的", en: "Select instrument" })} ${item.name}`}>
                        {tl({ zh: "加入标的", en: "Add instrument" })}
                      </Button>
                    )}
                    <Button type="button" variant="ghost" size="sm" onClick={() => setBenchmark(item)}
                      aria-label={`${tl({ zh: "设定基准", en: "Set benchmark" })} ${item.name}`}>
                      {tl({ zh: "用作基准", en: "Use as benchmark" })}
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
            <div className="flex flex-wrap gap-2">
              {selected.map((item) => <Button key={item.code} type="button" variant="secondary" size="sm" onClick={() => setSelected(selected.filter((row) => row.code !== item.code))}>
                {item.name} · {tl({ zh: "移除", en: "Remove" })}
              </Button>)}
              {benchmark && <Button type="button" variant="secondary" size="sm" onClick={() => setBenchmark(null)}>
                {tl({ zh: "基准", en: "Benchmark" })} · {benchmark.name} · {tl({ zh: "移除", en: "Remove" })}
              </Button>}
            </div>
          </fieldset>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="grid gap-1 text-sm">{tl({ zh: "补数决策开始", en: "Backfill decision start" })}<Input type="date" value={start} onChange={(event) => setStart(event.target.value)} /></label>
            <label className="grid gap-1 text-sm">{tl({ zh: "补数决策结束", en: "Backfill decision end" })}<Input type="date" value={end} onChange={(event) => setEnd(event.target.value)} /></label>
          </div>
          {start && end && start > end && <p role="alert" className="text-sm text-destructive">
            {tl({ zh: "补数开始日期不能晚于结束日期。", en: "The start date cannot follow the end date." })}
          </p>}
          <label className="grid gap-1 text-sm">
            {tl({ zh: "日线价格口径", en: "Daily bar adjustment" })}
            <select className="h-11 min-w-0 rounded-md border bg-background px-2" value={adjustment}
              disabled={reuseScope.isPending || startRequest.isPending}
              onChange={(event) => setAdjustment(event.target.value === "none" ? "none" : "qfq")}>
              <option value="qfq">{tl({ zh: "前复权", en: "Forward adjusted" })}</option>
              <option value="none">{tl({ zh: "不复权原价 · Tushare", en: "Unadjusted · Tushare" })}</option>
            </select>
          </label>
          {raw && <p className={unsupportedStock ? "text-sm text-destructive" : "text-sm text-muted-foreground"}>
            {tl({ zh: "原价日线仅支持已登记的沪深北股票。请检查所选标的，预检会再次核对。", en: "Unadjusted bars require registered Shanghai, Shenzhen or Beijing stocks. Preview verifies eligibility." })}
          </p>}
          <details className="space-y-3 rounded-md border p-3 text-sm">
            <summary className="min-h-8 cursor-pointer font-medium">{tl({ zh: "数据集、来源与覆盖选项", en: "Dataset, source, and coverage options" })}</summary>
            <p className="text-muted-foreground">{tl({ zh: "研究指标使用 Tushare 原始口径。", en: "Research metrics use their original Tushare values." })}</p>
            <label className="grid gap-1">
              {tl({ zh: "行情数据源", en: "Market data provider" })}
              <select className="h-11 rounded-md border bg-background px-2" disabled={raw} value={raw ? "tushare" : source} onChange={(event) => setSource(event.target.value)}>
                <option value="">{tl({ zh: "实例默认", en: "Instance default" })}</option>
                <option value="tushare">Tushare</option><option value="akshare">AkShare</option><option value="yfinance">yfinance</option>
              </select>
            </label>
            <div className="grid gap-2 sm:grid-cols-2">
              <label className="grid gap-1">{tl({ zh: "预热交易日数", en: "Warmup sessions" })}<Input type="number" min={0} max={5000} value={warmup} onChange={(event) => setWarmup(Number(event.target.value))} /></label>
              <label className="grid gap-1">{tl({ zh: "估值尾部交易日数", en: "Valuation tail sessions" })}<Input type="number" min={0} max={250} value={tail} onChange={(event) => setTail(Number(event.target.value))} /></label>
            </div>
            <div className="flex flex-wrap gap-4">
              {Object.entries(datasetLabels).filter(([name]) => !opportunity || name !== "daily_metrics").map(([name, label]) => (
                <label key={name} className="flex items-center gap-1.5">
                  <input type="checkbox" disabled={name === "bars"} checked={datasets.includes(name)}
                    onChange={(event) => setDatasets(event.target.checked ? [...datasets, name] : datasets.filter((item) => item !== name))} />
                  {tl(label)}
                </label>
              ))}
            </div>
            <label className="flex items-center gap-1.5"><input type="checkbox" checked={publish} onChange={(event) => setPublish(event.target.checked)} />
              {tl({ zh: "通过质量门后生成新发布", en: "Publish a new release after quality checks" })}
            </label>
            <label className="flex items-center gap-1.5"><input type="checkbox" checked={strict} onChange={(event) => setStrict(event.target.checked)} />
              {tl({ zh: "使用严格质量档", en: "Use strict quality checks" })}
            </label>
          </details>
          {plan && (
            <div className="space-y-2 rounded-md border p-3 text-sm" aria-live="polite">
              <p className="font-medium">{tl({ zh: "预检结果", en: "Preflight result" })}</p>
              <p className="text-muted-foreground">
                {tl({ zh: "预计请求 / 今日余量", en: "Estimated requests / remaining today" })} · {plan.quota.estimated_total} / {plan.quota.remaining_today ?? "—"}
                {" · "}{tl({ zh: "预计新增发布", en: "Planned new releases" })} {plan.publish_impact.new_releases}
              </p>
              {plan.quota.status === "defer" && <p className="text-warning">{tl({ zh: "配额不足时任务等待并重试", en: "The job waits and retries when quota is low" })}</p>}
              {!blocked && plan.items.length > 0 && plan.items.every((item) => item.action === "noop") && (
                <p className="font-medium">{tl({
                  zh: "当前范围已有覆盖，无需补数。请先核对已有来源和质量状态。",
                  en: "The requested range is already covered. Check existing sources and quality before proceeding.",
                })}</p>
              )}
              <ul className="space-y-1">{plan.items.map((item) => (
                <li key={`${item.dataset}:${item.source}:${item.adjustment}`} className="break-words">
                  {tl(datasetLabels[item.dataset] ?? { zh: item.dataset, en: item.dataset })} · {item.source} · {item.adjustment} · {tl(actions[item.action] ?? { zh: item.action, en: item.action })}
                  {item.covered_by && item.covered_by.length > 0 && <ExistingCoverage records={item.covered_by} />}
                  {item.missing_ranges.length > 0 && <span className="block text-muted-foreground">
                    {tl({ zh: "待补区间", en: "Missing ranges" })} · {item.missing_ranges.map(([from, to]) => `${from} – ${to}`).join(" / ")}
                  </span>}
                  {item.missing_symbols && item.missing_symbols.count > 0 && <span className="block text-muted-foreground">
                    {tl({ zh: "存在缺口的标的", en: "Symbols with gaps" })} · {item.missing_symbols.count}
                    {item.missing_symbols.preview.length > 0 && " · " + item.missing_symbols.preview.join(", ")}
                    {item.missing_symbols.count > item.missing_symbols.preview.length && " …"}
                  </span>}
                  {item.blockers.filter((blocker) => !plan.blockers.some((other) =>
                    other.code === blocker.code && other.message === blocker.message)).map((blocker, index) => (
                    <span key={index} role="alert" className="block text-destructive">{blocker.message}</span>
                  ))}
                  {item.warnings?.filter((message) => !plan.warnings.includes(message)).map((message) => (
                    <span key={message} className="block text-warning">{message}</span>
                  ))}
                  {item.publish_preview && <span className="block break-all">
                    {tl({ zh: "拟新建发布", en: "Proposed release" })} · {item.publish_preview.release_id}
                  </span>}
                </li>
              ))}</ul>
              {plan.overlaps?.map(({ request_id, reuse }) => (
                <p key={request_id} className="break-words text-muted-foreground">
                  {reuse === "all" ? tl({ zh: "复用已有请求", en: "Reuse existing request" }) : tl({ zh: "复用部分区间", en: "Reuse overlapping dates" })} ·{" "}
                  <Link className="break-all text-primary underline" to={dataHref({ tab: "sync", ...dataOrigin(params), backfill: request_id })}>{request_id}</Link>
                </p>
              ))}
              {blocked && <p className="font-medium text-destructive">
                {tl({ zh: "补数计划受阻", en: "Backfill plan blocked" })}
              </p>}
              {plan.blockers.map((blocker, index) => <p role="alert" className="break-words text-destructive" key={`${blocker.code}:${index}`}>{blocker.message}</p>)}
              {plan.warnings.map((warning) => <p className="break-words text-warning" key={warning}>{warning}</p>)}
            </div>
          )}
          {!matching && preview.data && (
            <p role="status" className="text-sm text-muted-foreground">
              {tl({ zh: "补数条件已修改，提交前请重新预检。", en: "The request changed. Preview it again before submitting." })}
            </p>
          )}
          {matching && preview.error && (
            <div role="alert" className="break-words text-sm text-destructive">
              <p className="font-medium">{tl({ zh: "补数预检失败", en: "Backfill preflight failed" })}</p>
              <p>{preview.error.message}</p>
            </div>
          )}
          {startRequest.error && <p role="alert" className="break-words text-sm text-destructive">{expired
            ? tl({ zh: "补数计划已变化，请重新预检。", en: "The backfill plan changed. Preview it again." }) : startRequest.error.message}</p>}
          <div className="flex flex-wrap gap-2">
            <Button type="button" variant="outline" disabled={!valid || preview.isPending || reuseScope.isPending || startRequest.isPending} onClick={() => {
              startRequest.reset();
              retry.reset();
              preview.mutate(spec);
            }}>{tl({ zh: "范围预检", en: "Preview Scope" })}</Button>
            <Button type="button" disabled={!canSubmit} onClick={() => {
              if (!canSubmit || !plan || !idempotencyKey) return;
              startRequest.mutate({ spec, checksum: plan.plan_checksum, key: idempotencyKey });
            }}>
              {tl({ zh: "确认提交补数请求", en: "Submit Backfill Request" })}
            </Button>
          </div>
          {requestId && detail.isLoading && !lastReceipt && <LoadingState rows={2} />}
          {requestId && detail.isError && <ErrorState message={detail.error.message} onRetry={() => void detail.refetch()} />}
          {lastReceipt && (
            <div className="space-y-2 rounded-md border p-3 text-sm" role="status">
              <p className="flex flex-wrap gap-2"><span className="break-all">{lastReceipt.request_id}</span><StatusBadge status={detail.data?.status ?? lastReceipt.status} /></p>
              {lastReceipt.job_id && <Link className="text-primary underline" to={`/jobs?job=${encodeURIComponent(lastReceipt.job_id)}`}>
                {tl({ zh: "查看补数任务", en: "View backfill job" })}
              </Link>}
              {detail.data?.error_summary && <p className="break-words text-destructive">{detail.data.error_summary}</p>}
              {canRetry && <div>
                <Button type="button" variant="outline" onClick={() => { retry.reset(); setConfirmRetry(true); }}>
                  {tl({ zh: "重试未完成项", en: "Retry Incomplete Items" })}
                </Button>
              </div>}
              {detail.data?.release_ids.map((release) => <p key={release} className="break-all"><Link
                className="text-primary underline" to={dataHref({ tab: "datasets", release, ...dataOrigin(params) })}>{release}</Link></p>)}
            </div>
          )}
        </form>
        <Dialog open={confirmRetry} onOpenChange={(open) => { if (!open && !retry.isPending) setConfirmRetry(false); }}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{tl({ zh: "确认续补失败项", en: "Confirm Backfill Retry" })}</DialogTitle>
              <DialogDescription>{tl({ zh: "按原冻结范围为未完成项创建新请求，已完成的发布继续可用。", en: "Create a new request for incomplete items using the original frozen scope. Existing releases remain available." })}</DialogDescription>
            </DialogHeader>
            {retry.error && <p role="alert" className="text-sm text-destructive">{retry.error.message}</p>}
            <DialogFooter>
              <Button type="button" variant="outline" disabled={retry.isPending} onClick={() => setConfirmRetry(false)}>{tl({ zh: "返回", en: "Back" })}</Button>
              <Button type="button" disabled={retry.isPending || !canRetry} onClick={() => lastReceipt && retry.mutate(lastReceipt.request_id)}>
                {tl({ zh: "确认提交续补", en: "Confirm Retry" })}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </CardContent>
    </Card>
  );
}
