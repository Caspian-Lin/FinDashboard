import { ArrowRight, BookOpen } from "lucide-react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { useT } from "@/i18n";

export const IMPORT_URL = "/data?tab=sync#release-bundles";

export default function FirstResearch({ hasData }: { hasData: boolean }) {
  const { tl } = useT();
  return (
    <section aria-labelledby="first-study" className="rounded-lg border bg-card">
      <div className="space-y-3 p-4 sm:p-6">
        <div className="flex flex-wrap gap-2 text-sm font-medium text-primary">
          <BookOpen className="size-5" aria-hidden />
          {tl({ zh: "还没有研究课题", en: "No research topics yet" })}
        </div>
        <h2 id="first-study" className="text-xl font-semibold tracking-tight">
          {hasData
            ? tl({ zh: "已有研究数据，想先比较什么？", en: "You have data. What would you like to compare?" })
            : tl({ zh: "每周调整一次组合，能跑赢基准吗？", en: "Did a weekly strategy beat its benchmark?" })}
        </h2>
        <p className="max-w-2xl text-sm leading-relaxed text-muted-foreground">
          {hasData
            ? tl({ zh: "先记下问题，再检查数据能否覆盖你的标的、时期和基准。保存问题不会启动研究。", en: "Save a question and check coverage for your instruments, dates and benchmark. Saving does not start a run." })
            : tl({ zh: "从一份离线报告开始。用 8 个合成标的学会比较收益、看懂回撤。无需行情密钥或外部助手。", en: "Compare returns and read drawdowns for eight synthetic instruments in an offline report. No data key or agent needed." })}
        </p>
        <div className="flex flex-col gap-2 pt-1 sm:flex-row sm:flex-wrap">
          <Button asChild className="min-h-11 sm:min-h-9">
            <Link to={hasData ? "/research/topics?new=1" : "/research/starter"}>
              {hasData ? tl({ zh: "用已有数据创建课题", en: "Start with existing data" }) : tl({ zh: "先看样例报告", en: "Read the sample report" })}
              <ArrowRight className="ml-2 size-4" aria-hidden />
            </Link>
          </Button>
          <Button variant="outline" asChild className="min-h-11 sm:min-h-9">
            <Link to={hasData ? "/research/starter" : "/research/topics?new=1"}>
              {hasData ? tl({ zh: "先看样例报告", en: "Read the sample report" }) : tl({ zh: "研究自己的问题", en: "Use my own question" })}
            </Link>
          </Button>
          <Button variant="ghost" asChild className="min-h-11 sm:min-h-9">
            <Link to="/research/reports">{tl({ zh: "复核已有结果", en: "Review existing results" })}</Link>
          </Button>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t bg-muted/40 px-4 py-2 text-sm sm:px-6">
        <Link className="inline-flex min-h-11 items-center text-primary hover:underline sm:min-h-8" to={IMPORT_URL}>
          {tl({ zh: "导入研究数据", en: "Import research data" })}
        </Link>
        <Link className="inline-flex min-h-11 items-center text-primary hover:underline sm:min-h-8" to="/research/topics">
          {tl({ zh: "打开课题", en: "Open topics" })}
        </Link>
        <span className="text-muted-foreground">{tl({ zh: "选择本机数据包，或预览当前版本提供的合成样例。", en: "Choose a local data bundle or preview the included sample when available." })}</span>
      </div>
    </section>
  );
}
