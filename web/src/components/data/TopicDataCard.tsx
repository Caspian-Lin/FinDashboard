import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { Database, TriangleAlert } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { StatusBadge } from "@/components/ui/status-badge";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { CoverageBar } from "@/components/data/CoverageBar";
import { useT } from "@/i18n";
import { catalogApi } from "@/lib/data-catalog";
import {
  TOPIC_GAP_LABELS,
  TOPIC_NEXT_STEP_LABELS,
  TOPIC_RESOLVED_BY_LABELS,
} from "@/lib/data-labels";
import { dataHref } from "@/lib/data-links";
import { CATALOG_DATASET_LABELS } from "@/lib/data-catalog";
import { formatDateTime } from "@/lib/utils";

interface TopicDataCardProps {
  topicId: string | null | undefined;
  className?: string;
  /** 详情页内嵌时隐藏卡片外框(仍保留标题层级)。 */
  bare?: boolean;
}

/**
 * 课题数据视图(issue #512)。
 *
 * 只消费 `GET /api/data/catalog/topics/{id}/coverage`:发布集合、覆盖、缺口、
 * last_sync 与 next_step 全部由服务端解析,浏览器不聚合多份发布。
 */
export function TopicDataCard({ topicId, className, bare }: TopicDataCardProps) {
  const { tl } = useT();
  const [params] = useSearchParams();
  const origin = { topic: topicId, fromRun: params.get("fromRun") };
  const query = useQuery({
    queryKey: ["data-catalog", "topic-coverage", topicId],
    queryFn: () => catalogApi.topicCoverage(topicId as string),
    enabled: Boolean(topicId),
    staleTime: 30_000,
  });

  const title = tl({ zh: "课题数据范围", en: "Topic data scope" });
  const description = tl({
    zh: "按课题声明的范围或轮次引用核对每份发布。新发布不会替换原回测的冻结输入。",
    en: "Review releases from this topic’s scope or round references. New releases leave frozen run inputs intact.",
  });

  const body = !topicId ? (
    <EmptyState
      icon={<Database className="h-6 w-6" />}
      title={tl({ zh: "未选择课题", en: "No topic selected" })}
      description={tl({
        zh: "从「研究课题」详情进入,或在数据基座概览上方填入课题 ID(RT-...)。",
        en: "Open it from a research topic, or paste a topic ID (RT-...) on the data base overview.",
      })}
    />
  ) : query.isLoading ? (
    <LoadingState rows={3} />
  ) : query.isError ? (
    <ErrorState
      message={query.error instanceof Error ? query.error.message : undefined}
      onRetry={() => query.refetch()}
    />
  ) : query.data ? (
    (() => {
      const data = query.data;
      if (!Array.isArray(data.releases) || !Array.isArray(data.gaps) || !data.coverage
          || !Array.isArray(data.coverage.warnings) || data.topic_id !== topicId) {
        return <ErrorState title={tl({ zh: "无法核对本课题的数据范围", en: "Could not verify this topic’s coverage" })}
          onRetry={() => void query.refetch()} />;
      }
      const empty = data.releases.length === 0 && data.gaps.length === 0;
      return (
        <div className="min-w-0 space-y-4 [overflow-wrap:anywhere]">
          <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <Badge variant="outline">
              {tl(TOPIC_RESOLVED_BY_LABELS[data.coverage.resolved_by] ?? {
                zh: data.coverage.resolved_by,
                en: data.coverage.resolved_by,
              })}
            </Badge>
            <span>
              {tl({
                zh: `${data.coverage.release_count} 份发布 · ${data.coverage.dataset_count} 个数据集`,
                en: `${data.coverage.release_count} release${data.coverage.release_count === 1 ? "" : "s"} · ${data.coverage.dataset_count} dataset${data.coverage.dataset_count === 1 ? "" : "s"}`,
              })}
            </span>
            <span>
              {tl({ zh: "最近同步/发布", en: "Last sync/publish" })}: {formatDateTime(data.last_sync)}
            </span>
            {data.coverage.warnings.length > 0 && (
              <span className="inline-flex items-center gap-1 text-warning">
                <TriangleAlert className="h-3.5 w-3.5" />
                {data.coverage.warnings.join(" / ")}
              </span>
            )}
          </div>

          {empty ? (
            <EmptyState
              icon={<Database className="h-6 w-6" />}
              title={tl({ zh: "本课题还没有引用数据发布", en: "This topic references no releases yet" })}
              description={tl({
                zh: "先检查已有发布。要让课题引用已有数据，在轮次记录中添加发布 ID。需要新数据时再预检。",
                en: "Check existing releases first. Add a release ID to a round to reference it here. Preview any missing data separately.",
              })}
              action={
                <div className="flex flex-wrap justify-center gap-2">
                  <Button asChild variant="outline" size="sm">
                    <Link to={dataHref({ tab: "datasets", ...origin })}>
                      {tl({ zh: "查找已有发布", en: "Find existing releases" })}
                    </Link>
                  </Button>
                  <Button asChild variant="outline" size="sm">
                    <Link to={dataHref({ tab: "sync", ...origin })}>
                      {tl({ zh: "从本课题发起范围预检", en: "Start a scope precheck for this topic" })}
                    </Link>
                  </Button>
                </div>
              }
            />
          ) : (
            <>
              {data.releases.length > 0 && (
                <ul className="divide-y divide-border rounded-lg border border-border">
                  {data.releases.map((release) => (
                    <li key={release.release_id} className="flex flex-wrap items-center gap-3 px-3 py-2 text-sm">
                      <span className="min-w-0 break-all font-mono text-xs">{release.release_id}</span>
                      <Badge variant="secondary">
                        {CATALOG_DATASET_LABELS[release.dataset] ? tl(CATALOG_DATASET_LABELS[release.dataset]) : release.dataset}
                      </Badge>
                      <span className="text-xs text-muted-foreground">{release.source} · {release.version}</span>
                      <StatusBadge status={release.quality_status} />
                      <CoverageBar
                        coveragePct={release.coverage_pct}
                        denominator={release.denominator}
                        expectedSessions={release.expected_sessions}
                        missingSessions={release.missing_sessions}
                        className="w-40"
                      />
                      <span className="text-xs text-muted-foreground">
                        {release.start_date} → {release.end_date}
                      </span>
                      <Link
                        className="ml-auto text-xs text-primary underline underline-offset-2"
                        to={dataHref({ tab: "datasets", dataset: release.dataset, release: release.release_id, ...origin })}
                      >
                        {tl({ zh: "在目录中查看", en: "Open in catalog" })}
                      </Link>
                    </li>
                  ))}
                </ul>
              )}

              {data.gaps.length > 0 && (
                <div className="rounded-lg border border-warning/30 bg-warning/5 p-3">
                  <h4 className="flex items-center gap-1 text-xs font-semibold text-warning">
                    <TriangleAlert className="h-3.5 w-3.5" />
                    {tl({ zh: `缺口 ${data.gaps.length} 项`, en: `${data.gaps.length} gap${data.gaps.length === 1 ? "" : "s"}` })}
                  </h4>
                  <ul className="mt-2 space-y-1 text-xs">
                    {data.gaps.map((gap, index) => (
                      <li key={`${gap.release_id}-${gap.reason}-${index}`} className="flex flex-wrap gap-2">
                        <Badge variant="warning">
                          {tl(TOPIC_GAP_LABELS[gap.reason] ?? { zh: gap.reason, en: gap.reason })}
                        </Badge>
                        <span className="break-all font-mono">{gap.release_id || gap.dataset}</span>
                        <span className="text-muted-foreground">{gap.message}</span>
                        {gap.reason === "coverage_gap" && gap.missing_sessions > 0 && gap.release_id && (
                          <Link className="inline-flex min-h-10 items-center text-primary underline underline-offset-2 sm:min-h-7"
                            to={dataHref({ tab: "datasets", dataset: gap.dataset, release: gap.release_id, ...origin, missing: "1" })}>
                            {tl({ zh: "定位缺失标的", en: "Inspect missing records" })}
                          </Link>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-2">
                <Badge variant={data.next_step === "ready" ? "success" : "warning"}>
                  {tl(TOPIC_NEXT_STEP_LABELS[data.next_step] ?? { zh: data.next_step, en: data.next_step })}
                </Badge>
                <Button asChild variant="outline" size="sm">
                  <Link
                    to={
                      data.next_step === "fix_gaps"
                        ? dataHref({ tab: "sync", ...origin })
                        : data.next_step === "blocked"
                          ? `/research/topics?topic=${encodeURIComponent(topicId)}&section=timeline`
                          : dataHref({ tab: "datasets", ...origin })
                    }
                  >
                    {data.next_step === "fix_gaps"
                      ? tl({ zh: "预检补数范围", en: "Preview backfill scope" })
                      : data.next_step === "blocked"
                        ? tl({ zh: "核对轮次引用", en: "Check round references" })
                        : tl({ zh: "浏览数据集", en: "Browse datasets" })}
                  </Link>
                </Button>
              </div>
            </>
          )}
        </div>
      );
    })()
  ) : null;

  if (bare) {
    return (
      <section className={className} aria-label={title}>
        <h3 className="mb-1 text-sm font-semibold">{title}</h3>
        <p className="mb-3 text-xs text-muted-foreground">{description}</p>
        {body}
      </section>
    );
  }

  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle className="text-base">{title}</CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent>{body}</CardContent>
    </Card>
  );
}
