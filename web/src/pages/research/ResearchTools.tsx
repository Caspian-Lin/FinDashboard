import { ArrowUpRight } from "lucide-react";
import { Link } from "react-router-dom";
import { availableResearchTools } from "@/components/layout/nav-config";
import { PageContainer } from "@/components/ui/page-container";
import { PageHeader } from "@/components/ui/page-header";
import { useT } from "@/i18n";
import { RESEARCH_EDITION } from "@/lib/edition";

export default function ResearchTools() {
  const { tl } = useT();

  return (
    <PageContainer className="max-w-4xl">
      <PageHeader title={tl({ zh: "高级研究工具", en: "Advanced research tools" })} />
      <section className="space-y-3" aria-label={tl({ zh: "按任务选择", en: "Choose by task" })}>
        {[
          ["/research/starter", "先读一份样例", "Read an example", "离线练习，无需接入行情。", "Use synthetic data without connecting a provider."],
          ["/backtest", "快速试一个想法", "Try an idea", "探索回测只供参考，不能用作正式验证。", "Explore a preset without creating formal validation evidence."],
          ["/research/topics", "研究一个问题", "Investigate a question", "选用固定的数据和策略版本，保留每次研究的证据。", "Keep a record of the rules, data and outcomes for each run."],
          ["/research/reports", "复核一份结果", "Review results", "对照基准与费用，回到运行当时的规则。", "Check the benchmark, costs and rules used at the time."],
        ].map(([to, zh, en, desc, detail]) => (
          <Link key={to} to={to} className="flex min-h-11 flex-wrap items-center gap-x-4 gap-y-1 rounded-md border px-4 py-2 text-sm hover:bg-muted focus-visible:outline focus-visible:outline-ring">
            <span className="font-medium text-primary">{tl({ zh, en })}</span>
            <span className="text-muted-foreground">{tl({ zh: desc, en: detail })}</span>
          </Link>
        ))}
      </section>
      <h2 className="font-semibold">{tl({ zh: "所有工具", en: "All tools" })}</h2>
      <ul className="divide-y divide-border rounded-lg border bg-card">
        {availableResearchTools(RESEARCH_EDITION).map(({ to, label, description, icon: Icon }) => (
          <li key={to}>
            <Link
              to={to}
              className="flex min-h-14 items-center gap-3 px-4 py-2 hover:bg-muted focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
            >
              <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <p className="text-sm font-semibold">{tl(label)}</p>
                <p className="text-xs leading-relaxed text-muted-foreground">{tl(description)}</p>
              </div>
              <ArrowUpRight className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
            </Link>
          </li>
        ))}
      </ul>
    </PageContainer>
  );
}
