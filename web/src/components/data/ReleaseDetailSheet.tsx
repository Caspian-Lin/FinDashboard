import * as React from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { DatasetSample } from "@/components/data/DatasetSample";
import { isStudyPrice, strategyStudioUrl } from "@/lib/study-links";
import { ReviewLink } from "@/components/data/DataLink";
import { Input } from "@/components/ui/input";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { StatusBadge } from "@/components/ui/status-badge";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { CoverageBar } from "@/components/data/CoverageBar";
import { Pager } from "@/components/data/Pager";
import { ReleaseReferencesPanel } from "@/components/data/ReleaseReferences";
import { useT } from "@/i18n";
import { catalogApi } from "@/lib/data-catalog";
import { useReviewState } from "@/lib/data-navigation";
import { symbolUrl } from "@/lib/symbol-review";
import { RELEASE_KIND_DATASET, dataHref, dataOrigin, opportunityCutoff, pageOffset } from "@/lib/data-links";
import { formatDateTime, formatNumber } from "@/lib/utils";

const INSTRUMENT_PAGE = 20;

interface ReleaseDetailSheetProps {
  releaseId: string | null;
  onClose: () => void;
}

/** 发布详情抽屉:发布头 + 覆盖 + 逐标的索引 + 引用它的课题/运行(#512)。 */
export function ReleaseDetailSheet({ releaseId, onClose }: ReleaseDetailSheetProps) {
  const { tl, lang } = useT();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const review = useReviewState();
  const topic = params.get("topic");
  const filter = params.get("releaseQ")?.trim().slice(0, 64) ?? "";
  const sample = React.useRef<HTMLDivElement>(null);
  const symbol = params.get("symbol") || undefined;
  const asOf = params.get("as_of") || opportunityCutoff(params);
  const reviewUrl = symbol && params.has("review_date")
    ? symbolUrl(symbol, { run: params.get("review_run"), date: params.get("review_date"), release: params.get("review_release") })
    : undefined;
  const missingOnly = params.get("missing") === "1";
  const offset = pageOffset(params.get("releaseOffset"), INSTRUMENT_PAGE);
  const indexFirst = !symbol && Boolean(missingOnly || filter);
  const showSample = React.useRef(false);

  React.useEffect(() => {
    if (symbol && showSample.current) {
      showSample.current = false;
      sample.current?.focus();
      sample.current?.scrollIntoView?.({ block: "start" });
    }
  }, [symbol]);

  function setIndex(query: string, gaps: boolean, page = 0) {
    const next = new URLSearchParams(params);
    if (query) next.set("releaseQ", query);
    else next.delete("releaseQ");
    if (gaps) next.set("missing", "1");
    else next.delete("missing");
    if (page) next.set("releaseOffset", String(page));
    else next.delete("releaseOffset");
    setParams(next, { replace: true, state: review });
  }

  const release = useQuery({
    queryKey: ["data-catalog", "release", releaseId],
    queryFn: () => catalogApi.release(releaseId as string),
    enabled: Boolean(releaseId),
  });
  const datasetKey = release.data ? RELEASE_KIND_DATASET[release.data.dataset_kind] : undefined;
  const coverage = useQuery({
    queryKey: ["data-catalog", "coverage", datasetKey, releaseId],
    queryFn: () => catalogApi.coverage(datasetKey as string, releaseId as string),
    enabled: Boolean(datasetKey && releaseId),
  });
  const instruments = useQuery({
    queryKey: ["data-catalog", "instruments", releaseId, missingOnly, offset, filter],
    queryFn: () =>
      catalogApi.releaseInstruments(releaseId as string, {
        missing_only: missingOnly || undefined,
        q: filter || undefined,
        limit: INSTRUMENT_PAGE,
        offset,
      }),
    enabled: Boolean(releaseId),
  });

  return (
    <Sheet open={Boolean(releaseId)} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-3xl">
        <SheetHeader className="pr-8 text-left">
          <SheetTitle className="break-all font-mono text-base">
            {releaseId ?? tl({ zh: "发布详情", en: "Release detail" })}
          </SheetTitle>
          <SheetDescription>
            {tl({
              zh: "样例来自这份冻结发布。可切换标的核对字段、数据和可见时间。",
              en: "Examples come from this frozen release. Switch symbols to inspect fields, values and visibility times.",
            })}
          </SheetDescription>
          <ReviewLink />
        </SheetHeader>

        {release.isLoading ? (
          <LoadingState rows={5} className="mt-6" />
        ) : release.isError ? (
          <ErrorState
            className="mt-6"
            message={release.error instanceof Error ? release.error.message : undefined}
            onRetry={() => release.refetch()}
          />
        ) : release.data ? (
          <div className="mt-6 flex min-w-0 flex-col gap-6 [overflow-wrap:anywhere]">
            {!indexFirst && <div ref={sample} tabIndex={-1}>
              <DatasetSample key={JSON.stringify([release.data.release_id, symbol, asOf])} release={release.data.release_id} symbol={symbol} asOf={asOf} reviewUrl={reviewUrl} />
              <a className="mt-2 inline-block text-sm text-primary hover:underline" href="#release-instruments"
                onClick={(event) => {
                  event.preventDefault();
                  document.getElementById("release-instruments")?.focus();
                }}>
                {tl({ zh: "查找其他标的样例", en: "Find another symbol" })}
              </a>
            </div>}
            <section className="space-y-3" aria-label={tl({ zh: "发布头", en: "Release header" })}>
              <dl className="grid grid-cols-1 gap-3 text-sm sm:grid-cols-2">
                <Field label={tl({ zh: "数据集", en: "Dataset" })} value={release.data.dataset_name} />
                <Field label={tl({ zh: "数据类别", en: "Kind" })} value={release.data.dataset_kind} mono />
                <Field label={tl({ zh: "来源", en: "Source" })} value={release.data.source} />
                <Field label={tl({ zh: "版本", en: "Version" })} value={release.data.version} mono />
                <Field
                  label={tl({ zh: "窗口", en: "Window" })}
                  value={`${release.data.start_date} → ${release.data.end_date}`}
                  mono
                />
                <Field
                  label={tl({ zh: "复权", en: "Adjustment" })}
                  value={release.data.adjustment}
                />
                <Field
                  label={tl({ zh: "标的 / 行数", en: "Symbols / rows" })}
                  value={`${formatNumber(release.data.symbol_count, 0)} / ${formatNumber(release.data.row_count, 0)}`}
                />
                <Field
                  label={tl({ zh: "发布时间", en: "Published" })}
                  value={formatDateTime(release.data.published_at)}
                />
                <Field
                  label={tl({ zh: "Schema", en: "Schema" })}
                  value={release.data.schema_version}
                  mono
                />
                <div className="space-y-1">
                  <dt className="text-xs text-muted-foreground">
                    {tl({ zh: "质量状态", en: "Quality" })}
                  </dt>
                  <dd>
                    <StatusBadge status={release.data.quality_status} />
                  </dd>
                </div>
              </dl>
              <div className="rounded-lg border border-border bg-muted/30 p-3 text-xs">
                <p className="font-mono break-all">
                  {tl({ zh: "checksum", en: "checksum" })}: {release.data.release_checksum}
                </p>
                <p className="mt-1 break-all text-muted-foreground">
                  {tl({ zh: "存储位置", en: "Storage" })}: {release.data.storage_uri}
                </p>
              </div>
              <div className="flex flex-wrap gap-2">
                {topic && isStudyPrice(release.data) && release.data.release_checksum && (
                  <Button variant="outline" size="sm" asChild>
                    <Link to={strategyStudioUrl(topic, undefined, release.data)}>
                      {tl({ zh: "用这份行情准备策略", en: "Prepare strategy with these prices" })}
                    </Link>
                  </Button>
                )}
                {topic && release.data.release_checksum && release.data.version && (
                  <Button variant="outline" size="sm" asChild>
                    <Link to={"/research/topics?" + new URLSearchParams({
                      topic, section: "timeline", citeRelease: release.data.release_id,
                      citeVersion: release.data.version, citeChecksum: release.data.release_checksum,
                    })}>
                      {tl({ zh: "带回课题核验", en: "Verify in topic" })}
                    </Link>
                  </Button>
                )}
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    if (!datasetKey) return;
                    // 跳到技术详情:URL 里去掉 release 后抽屉自然关闭。
                    // 不要在这里再调 onClose():它用当前(旧)render 的 params
                    // 重建 URL,会把刚写进去的 tab=tech 覆盖掉。
                    navigate(dataHref({ tab: "tech", dataset: datasetKey, ...dataOrigin(params) }), { state: review });
                  }}
                  disabled={!datasetKey}
                >
                  {tl({ zh: "技术详情", en: "Tech detail" })}
                </Button>
              </div>
            </section>

            <section className="space-y-3" aria-label={tl({ zh: "覆盖", en: "Coverage" })}>
              <h3 className="text-sm font-semibold">{tl({ zh: "覆盖与缺口", en: "Coverage & gaps" })}</h3>
              {coverage.isLoading ? (
                <LoadingState rows={2} />
              ) : coverage.isError ? (
                <ErrorState
                  message={coverage.error instanceof Error ? coverage.error.message : undefined}
                  onRetry={() => coverage.refetch()}
                />
              ) : coverage.data ? (
                <div className="space-y-2">
                  <CoverageBar
                    coveragePct={coverage.data.coverage_pct}
                    denominator={coverage.data.denominator}
                    expectedSessions={coverage.data.expected_sessions}
                    missingSessions={coverage.data.missing_sessions}
                  />
                  <p className="text-xs text-muted-foreground">
                    {tl({
                      zh: `${coverage.data.symbols_with_gaps} 个标的含缺口 · 缺失数 ${coverage.data.missing_sessions} · 分母 ${coverage.data.denominator}`,
                      en: `${coverage.data.symbols_with_gaps} symbols with gaps · ${coverage.data.missing_sessions} missing records · denominator ${coverage.data.denominator}`,
                    })}
                  </p>
                  {coverage.data.warnings.length > 0 && (
                    <ul className="list-inside list-disc text-xs text-warning">
                      {coverage.data.warnings.map((warning) => (
                        <li key={warning}>{warning}</li>
                      ))}
                    </ul>
                  )}
                </div>
              ) : null}
            </section>

            <section className={indexFirst ? "order-first min-w-0 space-y-3" : "min-w-0 space-y-3"} aria-label={tl({ zh: "逐标的索引", en: "Per-instrument index" })}>
              {indexFirst && <p className="text-xs leading-5 text-muted-foreground">
                {tl({
                  zh: "缺口筛选仅显示缺失数大于零的标的。标的就绪后可以查看样例。",
                  en: "Missing only lists records with a positive missing count. Samples require a ready symbol.",
                })}
              </p>}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-semibold">
                  {tl({ zh: "逐标的索引", en: "Per-instrument index" })}
                </h3>
                <div className="flex items-center gap-2">
                  <Checkbox
                    id="release-missing-only"
                    checked={missingOnly}
                    onCheckedChange={(value) => setIndex(filter, value === true)}
                  />
                  <Label htmlFor="release-missing-only" className="text-xs">
                    {tl({ zh: "仅看缺口", en: "Missing only" })}
                  </Label>
                </div>
              </div>
              <form className="flex gap-2" onSubmit={(event) => {
                event.preventDefault();
                setIndex(String(new FormData(event.currentTarget).get("q") ?? "").trim(), missingOnly);
              }}>
                <Input key={JSON.stringify([releaseId, filter])} defaultValue={filter} id="release-instruments" name="q" type="search" maxLength={64}
                  placeholder={tl({ zh: "代码或名称", en: "Code or name" })}
                  aria-label={tl({ zh: "搜索发布标的", en: "Search release symbols" })} />
                <Button type="submit" variant="secondary">{tl({ zh: "查找", en: "Find" })}</Button>
              </form>
              {(missingOnly || filter || offset > 0) && (
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="break-all text-muted-foreground">
                    {filter && tl({ zh: "检索词 " + filter, en: "Search term " + filter })}
                  </span>
                  <Button type="button" variant="ghost" size="sm" onClick={() => setIndex("", false)}>
                    {tl({ zh: "清除标的筛选", en: "Clear symbol filters" })}
                  </Button>
                </div>
              )}
              {instruments.isLoading ? (
                <LoadingState rows={3} />
              ) : instruments.isError ? (
                <ErrorState
                  message={instruments.error instanceof Error ? instruments.error.message : undefined}
                  onRetry={() => instruments.refetch()}
                />
              ) : (instruments.data?.items.length ?? 0) === 0 ? (
                <EmptyState
                  action={offset > 0 && (
                    <Button variant="outline" size="sm" onClick={() => setIndex(filter, missingOnly)}>
                      {tl({ zh: "返回标的首页", en: "First page of symbols" })}
                    </Button>
                  )}
                  title={tl({ zh: "没有匹配的标的", en: "No matching instruments" })}
                  description={tl({
                    zh: "该发布在当前过滤条件下没有逐标的明细。",
                    en: "No per-instrument rows for this release under the current filter.",
                  })}
                />
              ) : (
                <>
                  <ul className="divide-y rounded-lg border">
                    {instruments.data?.items.map((item) => (
                      <li key={item.code} className="flex flex-wrap items-center gap-x-3 gap-y-1 p-3 text-xs">
                        <button type="button"
                          className="min-h-11 w-full text-left text-sm text-primary hover:underline disabled:text-muted-foreground sm:min-h-9 sm:w-auto sm:flex-1"
                          disabled={!item.ready || !item.row_count}
                          onClick={() => {
                            const next = new URLSearchParams(params);
                            next.set("symbol", item.code);
                            if (symbol === item.code) {
                              sample.current?.focus();
                              sample.current?.scrollIntoView?.({ block: "start" });
                            } else {
                              showSample.current = true;
                              setParams(next, { replace: true, state: review });
                            }
                          }}>
                          <span className="font-mono">{item.code}</span>{" "}{item.name} · {item.ready && item.row_count
                            ? tl({ zh: "看样例", en: "Sample" })
                            : tl({ zh: "暂无可用样例", en: "Sample unavailable" })}
                        </button>
                        <CoverageBar coveragePct={item.coverage_pct} denominator={coverage.data?.denominator ?? ""}
                          missingSessions={item.missing_sessions} expectedSessions={item.expected_sessions}
                          className="min-w-40 flex-1 sm:max-w-52" />
                        <Badge className="whitespace-nowrap" variant={item.ready ? "success" : "warning"}>
                          {item.ready ? tl({ zh: "已就绪", en: "Ready" }) : tl({ zh: "未就绪", en: "Not ready" })}
                        </Badge>
                        {!!item.issues?.length && <p className="w-full break-words text-warning">{item.issues.join(" / ")}</p>}
                      </li>
                    ))}
                  </ul>
                  <Pager
                    total={instruments.data?.total ?? 0}
                    limit={INSTRUMENT_PAGE}
                    offset={offset}
                    onChange={(page) => setIndex(filter, missingOnly, page)}
                    disabled={instruments.isFetching}
                  />
                </>
              )}
            </section>

            <section className="space-y-3" aria-label={tl({ zh: "引用", en: "References" })}>
              <h3 className="text-sm font-semibold">{tl({ zh: "引用它的课题 / 运行 / 策略", en: "Referenced by" })}</h3>
              <ReleaseReferencesPanel releaseId={releaseId as string} />
            </section>
            <div className="pb-4 text-xs text-muted-foreground">
              <Badge variant="outline" className="mr-2">
                {lang === "zh" ? "只读" : "read-only"}
              </Badge>
              {tl({
                zh: "查看样例和覆盖情况不会触发同步或发布。",
                en: "Inspecting samples and coverage does not start a sync or publish a release.",
              })}
            </div>
          </div>
        ) : null}
      </SheetContent>
    </Sheet>
  );
}

function Field({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="space-y-1">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className={mono ? "break-all font-mono text-xs" : "break-all"}>{value}</dd>
    </div>
  );
}
