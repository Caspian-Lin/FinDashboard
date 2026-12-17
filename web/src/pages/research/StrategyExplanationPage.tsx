import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ErrorState, LoadingState } from "@/components/ui/states";
import { researchRunApi, strategySpecApi } from "@/lib/research";
import { PageHeader } from "@/components/ui/page-header";
import { useT } from "@/i18n";
import StrategyExplanation from "@/components/research/StrategyExplanation";

function ChooseSource() {
  const { tl } = useT();
  const [search, setSearch] = useState("");
  const runs = useQuery({
    queryKey: ["strategy-explanation", "completed-runs"],
    queryFn: () => researchRunApi.list({ status: ["completed"], limit: 20, compact: true }),
    staleTime: 60_000,
  });
  const specs = useQuery({
    queryKey: ["strategy-explanation", "published-specs"],
    queryFn: () => strategySpecApi.list(20, true),
    staleTime: 60_000,
  });
  const lists = [
    {
      title: tl({ zh: "从研究运行复盘", en: "Review a research run" }),
      hint: tl({ zh: "查看当时的规则、每日决策和成交原因。", en: "See frozen rules, decisions and execution evidence." }),
      query: runs,
      rows: (runs.data ?? []).map((r) => ({
        title: r.strategy_id + (r.strategy_version ? " · v" + r.strategy_version : ""),
        subtitle: r.created_at.slice(0, 10) + " · " + r.run_id,
        to: "?run=" + encodeURIComponent(r.run_id),
      })),
      more: "/research/runs",
      label: tl({ zh: "全部运行", en: "All runs" }),
    },
    {
      title: tl({ zh: "了解已发布策略", en: "Explore a published strategy" }),
      hint: tl({ zh: "核对具体版本的选股、买卖与风险规则。", en: "Check screening, trading and risk rules for a version." }),
      query: specs,
      rows: (specs.data ?? []).map((s) => ({
        title: (s.name || s.strategy_id) + " · v" + s.version,
        subtitle: s.strategy_id,
        to: "?" + new URLSearchParams({ strategy: s.strategy_id, version: String(s.version) }),
      })),
      more: "/research/strategy",
      label: tl({ zh: "策略工作台", en: "Strategy studio" }),
    },
  ];
  return (
    <div className="space-y-4">
      <Input
        className="max-w-lg"
        type="search"
        aria-label={tl({ zh: "搜索近期运行与策略", en: "Search recent runs and strategies" })}
        placeholder={tl({ zh: "在最近各 20 条记录中搜索策略名或编号", en: "Search each list of 20 recent items by name or ID" })}
        value={search}
        onChange={(e) => setSearch(e.target.value)}
      />
      <div className="grid gap-5 lg:grid-cols-2">
        {lists.map(({ title, hint, query, rows, more, label }) => {
          const matches = rows.filter((r) => (r.title + " " + r.subtitle).toLowerCase().includes(search.trim().toLowerCase()));
          return (
            <section key={more} className="min-w-0 rounded-lg border bg-card p-4">
              <header className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="font-semibold">{title}</h2>
                <Link className="text-sm text-primary underline" to={more}>{label}</Link>
              </header>
              <p className="mb-3 mt-1 text-sm text-muted-foreground">{hint}</p>
              {query.isLoading ? <LoadingState rows={3} /> : query.isError ? (
                <ErrorState message={String(query.error)} onRetry={() => void query.refetch()} />
              ) : matches.length ? (
                <ul className="divide-y">
                  {matches.map((row) => (
                    <li key={row.to}>
                      <Link to={row.to} className="block rounded-md px-2 py-3 hover:bg-muted">
                        <span className="block break-all text-sm font-medium">{row.title}</span>
                        <span className="block break-all text-xs text-muted-foreground">{row.subtitle}</span>
                      </Link>
                    </li>
                  ))}
                </ul>
              ) : <p className="text-sm">{tl({ zh: "暂无匹配记录", en: "No matching records" })}</p>}
            </section>
          );
        })}
      </div>
    </div>
  );
}

export default function StrategyExplanationPage() {
  const { tl } = useT();
  const [p] = useSearchParams();
  const runId = p.get("run") ?? undefined;
  const strategyId = p.get("strategy") ?? undefined;
  const version = Number(p.get("version"));
  return (
    <div className="space-y-6">
      <PageHeader title={tl({ zh: "策略说明书", en: "Strategy Explanation" })} description={tl({ zh: "冻结规则、实际方向与执行证据", en: "Frozen rules, realized directions, and execution evidence" })} />
      {runId || (strategyId && Number.isInteger(version) && version > 0) ? (
        <>
          <Button asChild variant="outline"><Link to="?">{tl({ zh: "重新选择运行或策略", en: "Choose another run or strategy" })}</Link></Button>
          <StrategyExplanation key={p.toString()} runId={runId} strategyId={strategyId} version={version} />
        </>
      ) : <ChooseSource />}
    </div>
  );
}
