import { Link, useSearchParams } from "react-router-dom";
import { ArrowLeft, ArrowRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PageContainer } from "@/components/ui/page-container";
import { PageHeader } from "@/components/ui/page-header";
import StarterPractice from "@/components/research/StarterPractice";
import { useT } from "@/i18n";
import reference from "@/lib/starter-reference.json";

const { result, scope, release, capital, strategy } = reference;
const percent = (v: number) => (v * 100).toFixed(2) + "%";
const gap = Math.abs(result.excess_return * 100).toFixed(2);
const lastDay = result.equity_curve.at(-1)?.trade_date;

export default function Starter() {
  const { lang } = useT();
  const [params] = useSearchParams();
  const t = (zh: string, en: string) => lang === "zh" ? zh : en;
  const cash = (n: string | number) => Number(n).toLocaleString(lang === "zh" ? "zh-CN" : "en-US", {
    minimumFractionDigits: 2, maximumFractionDigits: 2,
  });
  const practice = params.get("practice") === "1";
  return (
    <PageContainer>
      <Link to={practice ? "/research/starter" : "/"} className="inline-flex min-h-11 items-center gap-2 text-sm text-primary hover:underline">
        <ArrowLeft className="size-4" aria-hidden />
        {practice ? t("返回只读样例", "Back to sample") : t("返回首页", "Back to home")}
      </Link>
      {practice ? <StarterPractice /> : (
        <article className="max-w-4xl space-y-5 text-sm leading-relaxed">
          <header>
            <p className="mb-2 font-medium text-primary">{t("随版样例 · 合成数据 · 只读", "Included sample · Synthetic data · Read only")}</p>
            <PageHeader title={t("每周调整一次组合，能跑赢基准吗？", "Did a weekly strategy beat its benchmark?")} />
          </header>
          <section className="space-y-5 rounded-lg border bg-card p-4 sm:p-6">
            <h2 className="text-lg font-semibold">{t("组合有盈利，但落后基准 " + gap + " 个百分点", "The portfolio gained but trailed by " + gap + " percentage points")}</h2>
            <div className="space-y-3">
              {[
                [t("组合收益", "Portfolio"), result.strategy_return],
                [t("基准收益", "Benchmark"), result.benchmark_return],
              ].map(([name, value], i) => (
                <div key={name} className="grid grid-cols-[6rem_1fr_4.5rem] items-center gap-2">
                  <span>{name}</span>
                  <div className="h-3 overflow-hidden rounded-sm bg-muted" aria-hidden>
                    <div className={i ? "h-full bg-muted-foreground" : "h-full bg-primary"} style={{ width: percent(Number(value) / result.benchmark_return) }} />
                  </div>
                  <strong className="text-right tabular-nums">+{percent(Number(value))}</strong>
                </div>
              ))}
            </div>
            <p>{t("基准是一把比较尺。同期合成指数涨得更多，所以只看组合有没有赚钱会漏掉关键差距。", "A benchmark is a reference for the same period. The synthetic index gained more, so a positive return alone misses the gap.")}</p>
            <div className="grid gap-4 border-t pt-4 sm:grid-cols-2">
              <div>
                <h3 className="font-semibold">{t("最大回撤", "Maximum drawdown")} · {percent(result.max_drawdown)}</h3>
                <p className="mt-1 text-muted-foreground">{t("观察期内，组合从先前高点跌到随后低点的最大幅度。未来跌幅可能更大。", "The largest fall from an earlier peak in this period. Future declines could be larger.")}</p>
              </div>
              <div>
                <h3 className="font-semibold">{t("期末权益", "Final equity")} · ¥{cash(result.final_equity)}</h3>
                <p className="mt-1 text-muted-foreground">{t("起始资金", "Initial capital")} ¥{cash(capital)} · {t("末次估值", "Last valuation")} {lastDay}</p>
              </div>
            </div>
          </section>
          <p>{t("这里只演示如何读报告。数据由程序合成，未做正式样本外验证。阅读不会导入数据、保存课题或启动任务。", "This example uses generated data with no formal out-of-sample validation. Reading it imports nothing, saves no topic and starts no job.")}</p>
          <div className="flex flex-wrap gap-2">
            <Button asChild className="min-h-11 sm:min-h-9">
              <Link to="?practice=1">{t("在本机复现", "Reproduce locally")}<ArrowRight className="ml-2 size-4" aria-hidden /></Link>
            </Button>
            <Button variant="outline" asChild className="min-h-11 sm:min-h-9">
              <Link to="/research/topics?new=1">{t("研究自己的问题", "Use my own question")}</Link>
            </Button>
          </div>
          <details className="border-t py-1">
            <summary className="cursor-pointer py-3 font-medium">{t("核对数据、方法和费用", "Inspect data, method and costs")}</summary>
            <dl className="grid gap-3 [overflow-wrap:anywhere] sm:grid-cols-[auto_1fr]">
              <dt>{t("决策日期", "Decision dates")}</dt><dd>{scope.decision.start} – {scope.decision.end} · {result.decision_count} {t("次周频决策", "weekly decisions")}</dd>
              <dt>{t("候选", "Candidates")}</dt><dd>{scope.universe.explicit_symbols.join(", ")}</dd>
              <dt>{t("仅作基准", "Benchmark only")}</dt><dd>{scope.benchmarks[0]}</dd>
              <dt>{t("策略", "Strategy")}</dt><dd>{strategy.strategy_id} v1 · {t("动量 80% 与低波动 20% 合成评分，等权分配。", "Scores combine 80% momentum and 20% low volatility, with equal weighting.")}</dd>
              <dt>{t("费用与滑点", "Costs and slippage")}</dt><dd>{result.fill_count} {t("笔成交", "fills")} · {t("佣金", "Commission")} ¥{cash(result.commission_paid)} · {t("税", "Tax")} ¥{cash(result.tax_paid)} · {t("滑点", "Slippage")} ¥{cash(result.slippage_paid)} · {reference.fee_policy_version}</dd>
              <dt>{t("冻结数据", "Frozen release")}</dt><dd>{release.release_id} · {release.start_date} – {release.end_date} · {release.adjustment}<br /><code>{release.release_checksum}</code></dd>
            </dl>
          </details>
          <details className="border-t py-1">
            <summary className="cursor-pointer py-3 font-medium">{t("查看每日权益", "Daily equity")}</summary>
            <table className="w-full text-left tabular-nums">
              <thead><tr><th>{t("交易日", "Trading day")}</th><th className="text-right">{t("权益（元）", "Equity (CNY)")}</th></tr></thead>
              <tbody>{result.equity_curve.map(({ trade_date, equity }) => (
                <tr key={trade_date} className="border-t"><td className="py-1">{trade_date}</td><td className="text-right">{cash(equity)}</td></tr>
              ))}</tbody>
            </table>
          </details>
        </article>
      )}
    </PageContainer>
  );
}
