import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, CandlestickChart, Target, Database, ListTodo, Wrench } from "lucide-react";
import ResumeTopic from "@/components/research/ResumeTopic";
import { useGuidePreference } from "@/lib/study-preferences";
import FirstResearch from "@/components/research/FirstResearch";
import { STARTER_ID } from "@/lib/release-bundle";
import { workspaceApi } from "@/lib/research-workspace";
import TopicOverview from "@/components/research/TopicOverview";
import { Button } from "@/components/ui/button";
import { PageContainer } from "@/components/ui/page-container";
import { PageHeader } from "@/components/ui/page-header";
import { StatusBadge } from "@/components/ui/status-badge";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { useLanguage, useT } from "@/i18n";
import { datasetApi, researchRunApi } from "@/lib/research";
import { isStudyPrice } from "@/lib/study-links";
import { guidance } from "@/lib/research-progress";
import { timeAgo } from "@/lib/utils";

const shortcuts = [
  { to: "/research/symbol", label: { zh: "查股与复盘", en: "Symbol review" }, icon: CandlestickChart },
  { to: "/research/opportunities", label: { zh: "选股与止盈复盘", en: "Stock & exit review" }, icon: Target },
  { to: "/data", label: { zh: "数据基座", en: "Data Base" }, icon: Database },
  { to: "/jobs", label: { zh: "任务与审计", en: "Tasks & audit" }, icon: ListTodo },
  { to: "/research/tools", label: { zh: "高级工具", en: "Advanced tools" }, icon: Wrench },
];

export default function ResearchHome({ workspace = false }: { workspace?: boolean }) {
  const { tl } = useT();
  const { lang } = useLanguage();
  const guide = useGuidePreference();
  const [featured, mark] = useState<string | null>(null);
  const topics = useQuery({ queryKey: ["topics", "overview"], queryFn: () => workspaceApi.topics() });
  const runs = useQuery({
    queryKey: ["research-runs", "home"],
    queryFn: () => researchRunApi.list({ limit: 5, compact: true }),
  });
  const releases = useQuery({
    queryKey: ["dataset-releases", "home"],
    queryFn: () => datasetApi.releases({ limit: 5 }),
  });

  const ready = topics.isSuccess && runs.isSuccess && releases.isSuccess;
  const newWorkspace = ready && topics.data.items.length === 0 && !topics.data.has_more && !runs.data.length;
  const hasData = releases.data?.some(isStudyPrice) ?? false;
  const otherTopics = topics.data?.items.filter((item) => item.topic_id !== featured) ?? [];
  const quality: Record<string, string> = lang === "zh"
    ? { passed: "已通过", warnings: "有提示", failed: "未通过", rejected: "已拒绝" } : {};

  return (
    <PageContainer>
      <PageHeader title={workspace
        ? tl({ zh: "工作总览", en: "Workspace overview" })
        : tl({ zh: "研究总览", en: "Research overview" })}
      />
      <ResumeTopic mark={mark} />
      {newWorkspace ? (guide.hidden ? (
        <Button asChild className="min-h-11 sm:min-h-9"><Link to="/research/topics?new=1">
          {tl({ zh: "研究自己的问题", en: "Use my own question" })}
        </Link></Button>
      ) : <FirstResearch hasData={hasData} />) : (
        <>
          {topics.isPending && <LoadingState rows={2} />}
          {topics.isError && <ErrorState title={tl({ zh: "暂时无法确认课题，请重新检查", en: "Could not check your topics" })} onRetry={() => void topics.refetch()} />}
          {topics.isSuccess && (!featured || otherTopics.length > 0) && <TopicOverview topics={otherTopics} />}
        </>
      )}
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1 text-sm">
        {featured && !otherTopics.length && <Link className="inline-flex min-h-11 items-center text-primary underline sm:min-h-8" to="/research/topics">
          {tl({ zh: "打开课题", en: "Open topics" })}
        </Link>}
        {!guide.hidden && !newWorkspace && <Link className="inline-flex min-h-11 items-center text-primary underline sm:min-h-8" to="/research/starter">
          {tl({ zh: "入门练习与离线样例", en: "Getting started and offline example" })}
        </Link>}
        {!guide.hidden && releases.data?.some((r) => r.release_id === STARTER_ID) && (
          <Link className="inline-flex min-h-11 items-center text-primary underline sm:min-h-8" to="/research/starter?practice=1">
            {tl({ zh: "继续入门练习", en: "Continue exercise" })}
          </Link>
        )}
        <Button variant="ghost" size="sm" className="min-h-11 sm:min-h-8" onClick={() => guide.change(!guide.hidden)}>
          {guide.hidden ? tl({ zh: "恢复入门引导", en: "Show getting started" }) : tl({ zh: "收起入门引导", en: "Hide getting started" })}
        </Button>
        {!guide.saved && <span role="status" className="text-xs text-muted-foreground">
          {tl({ zh: "偏好仅在当前页面生效。", en: "This preference only applies on this page." })}
        </span>}
      </div>
      <nav aria-label={tl({ zh: "常用入口", en: "Frequently used tools" })} className="flex flex-wrap gap-2">
        {shortcuts.map(({ to, label, icon: Icon }) => (
          <Button key={to} variant="outline" className="min-h-11 px-3 sm:min-h-9" asChild>
            <Link to={to}><Icon className="mr-2 size-4" aria-hidden="true" />{tl(label)}</Link>
          </Button>
        ))}
      </nav>
      {!newWorkspace && <div className="grid gap-5 lg:grid-cols-2">
        <section aria-labelledby="recent-runs" className="min-w-0">
          <h2 id="recent-runs" className="mb-3 font-semibold">{tl({ zh: "最近研究运行", en: "Recent research runs" })}</h2>
          {runs.isPending && <LoadingState />}
          {runs.isError && <ErrorState onRetry={() => void runs.refetch()} />}
          {runs.data?.length === 0 && <EmptyState title={tl({ zh: "暂无研究运行", en: "No research runs yet" })} />}
          {!!runs.data?.length && (
            <ul className="divide-y rounded-lg border bg-card">
              {runs.data.map((run) => (
                <li key={run.run_id}>
                  <Link
                    to={"/research/runs?" + new URLSearchParams({ run: run.run_id, ...(run.status === "completed" ? { tab: "report" } : {}) })}
                    className="flex min-h-11 flex-wrap items-center gap-x-2 gap-y-1 px-3 py-2 text-sm hover:bg-muted focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
                  >
                    <StatusBadge status={run.status} className="max-w-full whitespace-normal font-sans normal-case">
                      {guidance({ state: run.status, run: run.status, code: run.error_code }, lang).title}
                    </StatusBadge>
                    <span className="min-w-0 flex-1 space-y-1 [overflow-wrap:anywhere]">
                      <span className="block font-medium">{run.strategy_id}</span>
                      <span className="block font-mono text-xs text-muted-foreground">{run.run_id}</span>
                    </span>
                    <span className="text-xs text-muted-foreground">{timeAgo(run.created_at, lang)}</span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </section>
        <section aria-labelledby="recent-releases" className="min-w-0">
          <h2 id="recent-releases" className="mb-3 font-semibold">{tl({ zh: "最近数据发布", en: "Recent data releases" })}</h2>
          {releases.isPending && <LoadingState />}
          {releases.isError && <ErrorState onRetry={() => void releases.refetch()} />}
          {releases.data?.length === 0 && <EmptyState title={tl({ zh: "暂无数据发布", en: "No data releases yet" })} />}
          {!!releases.data?.length && (
            <ul className="divide-y rounded-lg border bg-card">
              {releases.data.map((release) => (
                <li key={release.release_id}>
                  <Link
                    to={`/data?tab=datasets&release=${encodeURIComponent(release.release_id)}`}
                    className="flex min-h-11 items-center gap-2 px-3 py-2 text-sm hover:bg-muted focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
                  >
                    <StatusBadge status={release.quality_status} className="font-sans normal-case">
                      {quality[release.quality_status] ?? release.quality_status}
                    </StatusBadge>
                    <span className="min-w-0 flex-1 break-words">{release.dataset_name} · {/^v/i.test(String(release.version)) ? release.version : "v" + release.version}</span>
                    <ArrowRight className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>}
    </PageContainer>
  );
}
