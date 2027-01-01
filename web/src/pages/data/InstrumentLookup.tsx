import { useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { DataLink as Link } from "@/components/data/DataLink";
import { ArrowRight, Search } from "lucide-react";
import { Pager } from "@/components/data/Pager";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { StatusBadge } from "@/components/ui/status-badge";
import { useT } from "@/i18n";
import { CATALOG_DATASET_LABELS, catalogApi, type PresencePage } from "@/lib/data-catalog";
import { formatCoverage } from "@/lib/data-labels";
import {
  clearReleaseView, dataHref, dataOrigin, normalizeLookupCode, opportunityCutoff, opportunityMode,
  pageOffset, RELEASE_KIND_DATASET, validLookupCode, validLookupDate,
} from "@/lib/data-links";
import type { DataTabProps } from "./DataBase";

const PAGE_SIZE = 10;
type Props = Pick<DataTabProps, "params" | "setParams">;
type WindowQuery = { code: string; start: string; end: string };

function problem({ code, start, end }: WindowQuery) {
  if (!validLookupCode(code)) {
    return { zh: "请填写完整的标的代码，例如 000001.SZ。", en: "Enter the full symbol, for example 000001.SZ." };
  }
  if ((start && !validLookupDate(start)) || (end && !validLookupDate(end)) || (start && end && start > end)) {
    return { zh: "请检查日期，开始日期不能晚于结束日期。", en: "Check the dates. The start cannot follow the end." };
  }
  return null;
}

function SymbolForm({ initial, setParams }: { initial: WindowQuery } & Pick<Props, "setParams">) {
  const { tl } = useT();
  const [error, setError] = useState(initial.code ? problem(initial) : null);
  return (
    <form id="symbol-lookup" className="space-y-3 rounded-lg border bg-card p-4" aria-labelledby="symbol-lookup-title"
      onSubmit={(event) => {
        event.preventDefault();
        const fields = new FormData(event.currentTarget);
        const code = normalizeLookupCode(String(fields.get("symbol")));
        const start = String(fields.get("start"));
        const end = String(fields.get("end"));
        const issue = problem({ code, start, end });
        setError(issue);
        if (!issue) setParams({ lookup: code, lookupStart: start, lookupEnd: end, lookupOffset: null });
      }}>
      <h2 id="symbol-lookup-title" className="text-base font-semibold">
        {tl({ zh: "查找包含某一标的的发布", en: "Find releases by symbol" })}
      </h2>
      <div className="grid items-end gap-3 sm:grid-cols-2 xl:grid-cols-[1fr_1fr_1fr_auto]">
        <label className="grid min-w-0 gap-1.5 text-sm font-medium">
          {tl({ zh: "完整标的代码", en: "Full symbol" })}
          <Input name="symbol" type="search" required maxLength={64} placeholder="000001.SZ" defaultValue={initial.code}
            spellCheck={false} autoComplete="off" className="h-11 font-mono" />
        </label>
        <label className="grid min-w-0 gap-1.5 text-sm">
          {tl({ zh: "开始日期（可选）", en: "Start date (optional)" })}
          <Input name="start" type="date" className="h-11 min-w-0" defaultValue={initial.start} />
        </label>
        <label className="grid min-w-0 gap-1.5 text-sm">
          {tl({ zh: "结束日期（可选）", en: "End date (optional)" })}
          <Input name="end" type="date" className="h-11 min-w-0" defaultValue={initial.end} />
        </label>
        <Button className="h-11" type="submit"><Search />{tl({ zh: "查找发布", en: "Find releases" })}</Button>
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{tl(error)}</p>}
      <p className="text-xs leading-5 text-muted-foreground">
        {tl({
          zh: "按代码精确匹配，日期筛选与所选范围有交集的发布。起止日期只能说明记录的跨度，期间仍可能有缺口。",
          en: "Matches the exact symbol and any overlap with the date range. The dates span the records and may include gaps.",
        })}
      </p>
    </form>
  );
}

function ReleaseRow({ row, params, request }: {
  row: PresencePage["items"][number]; params: URLSearchParams; request: WindowQuery;
}) {
  const { tl } = useT();
  const label = CATALOG_DATASET_LABELS[RELEASE_KIND_DATASET[row.dataset_kind] ?? row.dataset_kind];
  const partial = (request.start && row.start_date > request.start) || (request.end && row.end_date < request.end);
  const next = clearReleaseView(params);
  next.set("release", row.release_id);
  next.set("releaseQ", request.code);
  if (row.ready) {
    next.set("symbol", request.code);
    // Ordinary lookups use the end of the day capped at now. A screening cutoff is fixed.
    const cutoff = opportunityCutoff(params);
    const endOfDay = request.end + "T23:59:59.999+08:00";
    if (cutoff) next.set("as_of", cutoff);
    else if (request.end && Date.parse(endOfDay) < Date.now()) next.set("as_of", endOfDay);
  }
  return (
    <li className="grid min-w-0 items-center gap-2 border-t py-3 text-sm lg:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)_auto] lg:gap-4">
      <div className="min-w-0 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <strong>{label ? tl(label) : row.dataset_kind}</strong>
          <StatusBadge status={row.quality_status} />
          <span className="break-all text-xs text-muted-foreground">{row.version}</span>
        </div>
        <p className="break-all font-mono text-xs text-muted-foreground">{row.release_id}</p>
      </div>
      <div className="space-y-1 tabular-nums">
        <p>{row.start_date} – {row.end_date}</p>
        <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs">
          {partial && <span className="font-medium text-warning">{tl({ zh: "只覆盖部分区间", en: "Partial date range" })}</span>}
          <span>{tl({ zh: "标的覆盖率", en: "Symbol coverage" })} {formatCoverage(row.coverage_pct, 2)}</span>
          {!row.ready && <span className="text-warning">{tl({ zh: "标的未就绪", en: "Symbol not ready" })}</span>}
        </div>
      </div>
      <Button variant="outline" asChild className="min-h-11 sm:min-h-9">
        <Link to={{ search: next.toString() }}>
          {row.ready ? tl({ zh: "核对样例", en: "Check sample" }) : tl({ zh: "查看缺项", en: "Check issues" })}
          <span className="sr-only">{row.release_id}</span><ArrowRight />
        </Link>
      </Button>
    </li>
  );
}

export function InstrumentLookup({ params, setParams }: Props) {
  const { tl } = useT();
  const request = {
    code: normalizeLookupCode(params.get("lookup") ?? ""),
    start: params.get("lookupStart") ?? "",
    end: params.get("lookupEnd") ?? "",
  };
  const { code, start, end } = request;
  const offset = pageOffset(params.get("lookupOffset"), PAGE_SIZE);
  const results = useRef<HTMLDivElement>(null);
  const enabled = !problem(request);
  const query = useQuery({
    queryKey: ["data-catalog", "presence", request, offset],
    queryFn: ({ signal }) => catalogApi.presence(code, {
      start: start || undefined, end: end || undefined, limit: PAGE_SIZE, offset,
    }, signal),
    enabled, staleTime: 60_000, retry: false, refetchOnWindowFocus: false,
  });
  const page = query.data;
  return (
    <section className="space-y-4">
      <SymbolForm key={JSON.stringify(request)} initial={request} setParams={(patch) => {
        setParams(patch);
        requestAnimationFrame(() => {
          results.current?.focus({ preventScroll: true });
          results.current?.scrollIntoView?.({ block: "nearest" });
        });
      }} />
      {enabled && <div className="space-y-3 outline-none" ref={results} tabIndex={-1}>
        <p className="break-all text-sm font-medium" role="status">
          {code} · {start || tl({ zh: "不限开始", en: "Any start" })} – {end || tl({ zh: "不限结束", en: "Any end" })}
        </p>
        {query.isLoading ? <LoadingState rows={3} /> : query.isError ? (
          <ErrorState message={query.error.message} onRetry={() => void query.refetch()} />
        ) : page && <>
          {page.warnings.length > 0 && <details className="break-words text-sm text-warning">
            <summary className="cursor-pointer">{tl({
              zh: `索引有 ${page.warnings.length} 条提示，查询结果可能不完整`,
              en: `${page.warnings.length} index warnings. Results may be incomplete.`,
            })}</summary>
            <ul className="max-h-40 list-disc overflow-auto pl-5">{page.warnings.map((item, i) => <li key={i}>{item}</li>)}</ul>
          </details>}
          {!page.items.length ? <EmptyState
            title={offset ? tl({ zh: "该页已无记录", en: "No records on this page" }) : tl({ zh: "没有匹配的发布", en: "No matching releases" })}
            description={tl({
              zh: "请核对交易所后缀和日期，也可查看导入与补数选项。",
              en: "Check the exchange suffix and dates, or review import and backfill options.",
            })}
            action={<div className="flex flex-wrap justify-center gap-2">
              {(offset || start || end) && <Button variant="outline" onClick={() => setParams(offset
                ? { lookupOffset: null }
                : { lookupStart: null, lookupEnd: null, lookupOffset: null })}>
                {offset ? tl({ zh: "回到首页", en: "First page" }) : tl({ zh: "不限日期重查", en: "Search all dates" })}
              </Button>}
              {!offset && !opportunityMode(params) && <Button variant="outline" asChild>
                <Link to={dataHref({ tab: "sync", ...dataOrigin(params), lookup: code, lookupStart: start, lookupEnd: end })}>
                  {tl({ zh: "带入补数搜索", en: "Find symbol for backfill" })}
                </Link>
              </Button>}
              {!offset && opportunityMode(params) && <Button variant="outline" onClick={() => {
                document.getElementById("opportunity-inputs-title")?.focus();
              }}>
                {tl({ zh: "核对所需发布与补数范围", en: "Check required releases and backfill limits" })}
              </Button>}
            </div>}
          /> : <>
            <p className="text-xs leading-5 text-muted-foreground">{tl({
              zh: "按发布时间从新到旧列出。覆盖率按每份发布的原有范围计算，未按搜索日期重算。打开发布可核对来源、复权方式和缺口。",
              en: "Newest releases first. Coverage is for each original window. Open a release to check its source, adjustment and gaps.",
            })}</p>
            <ul>{page.items.map(row => <ReleaseRow key={row.release_id} row={row} params={params} request={request} />)}</ul>
            <Pager total={page.total} limit={PAGE_SIZE} offset={offset}
              onChange={(next) => setParams({ lookupOffset: next || null })} disabled={query.isFetching} />
          </>}
        </>}
      </div>}
    </section>
  );
}
