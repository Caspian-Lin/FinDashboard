import { useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { ArrowDown, ChevronLeft, ChevronRight, Info } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ErrorState, LoadingState } from "@/components/ui/states";
import { Table } from "@/components/ui/table";
import { pct, price } from "@/lib/opportunities";
import { decisionAt, singleReport, type SingleReport, type SingleStats, type SingleTrade } from "@/lib/single-opportunity";
import { cn, formatCurrency, formatPercent } from "@/lib/utils";
import { useGapLabels, useText, useTradeStatus } from "./opportunity-labels";
import { SingleEquityChart } from "./SingleEquityChart";
import { SingleDecision } from "./SingleDecision";

function Comparison({ selected, baseline }: Pick<SingleReport, "selected" | "baseline">) {
  const t = useText();
  const rows: [string, (r: SingleStats) => string][] = [
    [t("扣费胜率", "Win rate after costs"), r => pct(r.win_rate)],
    [t("盈利 / 平仓", "Wins / closed"), r => r.wins + " / " + r.closed],
    [t("期末总资产", "Final equity"), r => "¥" + formatCurrency(r.ending_equity)],
    [t("累计净收益", "Total net return"), r => formatPercent(r.total_return)],
    [t("最大回撤", "Max drawdown"), r => pct(r.max_drawdown)],
    [t("双倍成本累计收益", "Double-cost return"), r => formatPercent(r.stress_return)],
  ];
  return <section className="min-w-0">
    <Table aria-label={t("综合分与代码顺序对照", "Ranking vs. code order")}
      className="text-right text-xs sm:text-sm [&_td]:px-1 [&_td]:py-1.5 [&_th]:px-1 [&_th]:py-1.5 [&_th]:font-medium [&_tr]:border-b">
      <thead><tr><th scope="col" className="text-left">{t("同条件对照", "Control")}</th>
        <th scope="col" className="bg-muted">{t("综合分首位", "Top score")}</th>
        <th scope="col">{t("代码首位", "First code")}</th></tr></thead>
      <tbody>{rows.map(([label, value]) => <tr key={label}>
        <th scope="row" className="text-left text-muted-foreground">{label}</th>
        <td className="bg-muted font-semibold">{value(selected)}</td><td>{value(baseline)}</td>
      </tr>)}</tbody>
    </Table>
    <p className="mt-2 text-xs leading-5 text-muted-foreground">{t(
      "按代码取第一只仅作对照，两组资金分别滚动。胜率只计已平仓交易，期末资产包含未平仓市值。",
      "Code order is a control only. Cash rolls separately for each account. Win rates use closed trades. Equity includes open holdings.",
    )}</p>
  </section>;
}

function YearBreakdown({ selected, baseline }: Pick<SingleReport, "selected" | "baseline">) {
  const t = useText();
  const years = Object.entries(selected.by_year ?? {});
  if (!years.length) return null;
  return <details className="border-t">
    <summary className="cursor-pointer py-3 font-medium">{t("逐年胜率与账户收益", "Win rate and account return by year")}</summary>
    <Table className="text-right text-xs [&_td]:px-1 [&_td]:py-2 [&_th]:px-1 [&_th]:font-medium [&_tr]:border-b">
      <thead className="bg-muted"><tr>
        <th scope="col" className="py-2 text-left">{t("年份", "Year")}</th>
        <th scope="col">{t("盈利 / 平仓", "Wins / closed")}</th>
        <th scope="col">{t("胜率", "Win rate")}</th>
        <th scope="col">{t("净收益", "Net return")}</th>
        <th scope="col">{t("代码对照收益", "Control return")}</th>
      </tr></thead>
      <tbody>{years.map(([year, r]) => <tr key={year}>
        <th scope="row" className="text-left">{year}</th><td>{r.wins} / {r.closed}</td>
        <td>{pct(r.closed ? r.wins / r.closed : null)}</td>
        <td>{formatPercent(r.return)}</td><td>{formatPercent(baseline.by_year?.[year]?.return)}</td>
      </tr>)}</tbody>
    </Table>
    <p className="py-2 text-xs leading-5 text-muted-foreground">{t(
      "胜率按退出日归年。收益按上年末至本年末的总资产变化计算，首尾年份只看样本覆盖期。",
      "Wins count by exit year. Account returns start at the previous year-end. Partial years cover the sample only.",
    )}</p>
  </details>;
}

function Method({ data }: { data: SingleReport }) {
  const t = useText();
  return <details className="border-t">
    <summary className="cursor-pointer py-3 font-medium">{t("评分规则、成本与早期方案", "Scoring, costs and earlier variants")}</summary>
    <p className="mb-3 text-sm leading-6">{t(data.policy, data.policy_en)}</p>
    {data.selected.exposure_days != null && data.selected.empty_days != null && data.selected.fees != null &&
      <p className="mb-3 text-sm">{t(
        `综合分账户持仓 ${data.selected.exposure_days} 天，空仓 ${data.selected.empty_days} 天，累计交易成本 ${formatCurrency(data.selected.fees)} 元。`,
        `Ranked account held shares for ${data.selected.exposure_days} days and cash only for ${data.selected.empty_days}. Total costs were ¥${formatCurrency(data.selected.fees)}.`,
      )}</p>}
    {data.paired && data.paired.mean_profit_delta != null && <p className="mb-3 text-sm leading-6">{t(
      `另按相同选股日和可用现金逐笔对照。两边都平仓的 ${data.paired.paired} 笔中，综合分首位盈利 ${data.paired.rank_wins} 笔，代码首位盈利 ${data.paired.code_wins} 笔，前者减后者的平均净盈亏差为 ${formatCurrency(data.paired.mean_profit_delta)} 元。另有 ${data.paired.excluded} 笔未纳入。`,
      `Separate comparison using identical dates and starting cash per trade. Of ${data.paired.paired} closed pairs, the top score won ${data.paired.rank_wins} times and the first code won ${data.paired.code_wins} times. Mean net P/L difference (score minus code) was ¥${formatCurrency(data.paired.mean_profit_delta)}. Excluded ${data.paired.excluded}.`,
    )}</p>}
    {data.validation.length > 0 && <>
      <h3 className="mb-1 font-medium">{t("早期方案比较", "Earlier comparisons")} · {data.validation[0].start} – {data.validation[0].end}</h3>
      <Table className="min-w-[39rem] whitespace-nowrap text-right text-xs [&_td]:p-2 [&_th]:p-2 [&_th]:font-medium [&_tr]:border-b">
        <thead className="bg-muted"><tr>
          <th scope="col" className="text-left">{t("方案", "Variant")}</th>
          <th scope="col">{t("交易日 / 目标", "Sessions / target")}</th>
          <th scope="col">{t("盈利 / 平仓", "Wins / closed")}</th><th scope="col">{t("扣费胜率", "Win rate")}</th>
          <th scope="col">{t("累计净收益", "Net return")}</th><th scope="col">{t("最大回撤", "Max drawdown")}</th>
          <th scope="col">{t("双倍成本累计收益", "Double-cost return")}</th>
        </tr></thead>
        <tbody>{data.validation.map(row => <tr key={row.id} className={cn(row.id === data.selected.id && "bg-accent")}>
          <th scope="row" className="text-left">{row.id} · {t(row.name, row.en)}
            {row.id === data.selected.id && t("（本次复核）", " (under review)")}</th>
          <td>{row.sessions && row.target_pct != null ? row.sessions + " / +" + row.target_pct + "%" : "—"}</td>
          <td>{row.wins} / {row.closed}</td><td>{pct(row.win_rate)}</td>
          <td>{formatPercent(row.total_return)}</td><td>{pct(row.max_drawdown)}</td><td>{formatPercent(row.stress_return)}</td>
        </tr>)}</tbody>
      </Table>
    </>}
    <p className="py-2 text-xs leading-5 text-muted-foreground">{t(
      "历史区间已被研究使用，无法代替独立的前向检验。双倍成本按佣金、最低收费、卖出税与滑点翻倍重新试算。",
      "These historical periods have been seen. Independent forward testing is still needed. The stress run doubles commissions, minimum fees, sell tax and slippage.",
    )} · {data.version}</p>
  </details>;
}

const PAGE = 10;

function Ledger({ rows, day, choose }: { rows: SingleTrade[]; day: string; choose: (value: string) => void }) {
  const t = useText();
  const status = useTradeStatus();
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState(0);
  const end = rows.length - page * PAGE;
  const current = rows.slice(Math.max(0, end - PAGE), end).reverse();
  return <details className="border-t" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer py-3 font-medium">{t("全部选股记录", "Selection history")} · {rows.length}</summary>
    {open && <>
    <Table className="min-w-[36rem] whitespace-nowrap text-right text-xs [&_td]:px-2 [&_th]:px-2 [&_th]:font-medium [&_tr]:border-b">
      <thead className="bg-muted"><tr>
        <th scope="col" className="py-2 text-left">{t("选股日", "Date")}</th><th scope="col">{t("候选", "Pool")}</th>
        <th scope="col">{t("首选", "Top pick")}</th><th scope="col">{t("得分", "Score")}</th><th scope="col">{t("结果", "Result")}</th>
        <th scope="col">{t("净盈亏（元）", "Net P/L (¥)")}</th><th scope="col">{t("剩余现金（元）", "Cash after (¥)")}</th>
      </tr></thead>
      <tbody>{current.map(row => <tr key={row.day} className={cn(row.day === day && "bg-accent")}>
        <th scope="row" className="text-left">
          <button type="button" aria-current={row.day === day ? "date" : undefined} className="min-h-11 text-primary underline underline-offset-4 sm:min-h-8"
            onClick={() => choose(row.day)}>{row.day}</button>
        </th>
        <td>{row.pool}</td><td>{row.top[0]?.symbol ?? "—"}</td><td>{price(row.top[0]?.score)}</td>
        <td>{status(row.status)}</td><td>{formatCurrency(row.profit)}</td><td>{formatCurrency(row.cash_after)}</td>
      </tr>)}</tbody>
    </Table>
    {rows.length > PAGE && <div className="flex items-center justify-end gap-3 py-2">
      <Button variant="outline" size="sm" className="min-h-11 sm:min-h-8" disabled={page === 0} onClick={() => setPage(page - 1)}>{t("上一页", "Previous")}</Button>
      <span>{page + 1} / {Math.ceil(rows.length / PAGE)}</span>
      <Button variant="outline" size="sm" className="min-h-11 sm:min-h-8" disabled={end <= PAGE} onClick={() => setPage(page + 1)}>{t("下一页", "Next")}</Button>
    </div>}
    </>}
  </details>;
}

function Review({ data }: { data: SingleReport }) {
  const t = useText();
  const gap = useGapLabels();
  const [params, navigate] = useSearchParams();
  const decision = useRef<HTMLElement>(null);
  const { latest, selected, trades } = data;
  const busiest = trades.reduce<SingleTrade | undefined>((best, row) => !best || row.pool > best.pool ? row : best, undefined);
  const worst = trades.reduce<SingleTrade | undefined>((low, row) =>
    row.status === "closed" && (row.profit ?? 0) < (low?.profit ?? 0) ? row : low, undefined);
  const warnings = new Set(data.gaps.map(gap));
  if (data.quality === "warnings") warnings.add(gap("data_quality"));
  const day = params.get("date") || busiest?.day || latest.day;
  const { previous, next, ranking } = decisionAt(data, day);
  const showDecision = () => {
    decision.current?.focus({ preventScroll: true });
    decision.current?.scrollIntoView({ block: "start" });
  };
  const choose = (date: string) => navigate({ mode: "single", date }, { replace: true, preventScrollReset: true });
  return <div className="space-y-4 text-sm tabular-nums">
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
        <h2 className="text-base font-semibold">
          {t(`¥${formatCurrency(data.budget, 0)} 起步，一次只持有一只`, `Start with ¥${formatCurrency(data.budget, 0)}, hold one stock at a time`)}
        </h2>
        {ranking?.top[0] && <Button variant="link" className="min-h-11 px-0 text-xs sm:min-h-8 sm:text-sm" onClick={showDecision}>
          {day} · {t("查看首选", "Review top pick")} {ranking.top[0].symbol}<ArrowDown aria-hidden />
        </Button>}
      </div>
      <p className="text-muted-foreground">{selected.start} – {selected.end} · {selected.id} · {t(selected.name, selected.en)}
        {" · "}{t(`${data.sessions} 个交易日，目标 +${data.target_pct}%`, `${data.sessions} sessions, target +${data.target_pct}%`)}</p>
      {(!data.verified || data.historical_passed === false || warnings.size > 0) && <div className="flex items-start gap-2 text-xs leading-5 text-warning">
        <Info aria-hidden className="mt-0.5 size-4 shrink-0" />
        <div>
          <strong>{data.historical_passed === false
            ? t("未通过历史检验，仅作失败复盘", "Failed historical tests. For review only.")
            : t("仅供历史复盘", "Historical research only")}</strong>
          {warnings.size > 4 ? <details>
            <summary className="cursor-pointer py-1 font-medium">{t("未达标原因与数据警告", "Failed checks and data warnings")} · {warnings.size}</summary>
            <ul className="grid list-inside list-disc py-1 sm:grid-cols-2 lg:grid-cols-3 sm:gap-x-6">
              {[...warnings].map(item => <li key={item}>{item}</li>)}
            </ul>
          </details> : warnings.size > 0 && " · " + [...warnings].join(" · ")}
        </div>
      </div>}
    </div>
    <div className="grid items-center gap-4 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)] lg:gap-6">
      <div className="min-w-0 lg:order-2"><Comparison selected={selected} baseline={data.baseline} /></div>
      <SingleEquityChart points={data.equity} budget={data.budget} day={day} choose={choose} />
    </div>
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 border-y py-2 text-xs leading-5">
      <p>{t("选股", "Selections")} {selected.signals} · {t("未买入", "Skipped")} {selected.skipped} · {t("单笔平均净收益", "Avg. net")} {formatPercent(selected.mean_net)}
        {selected.win_ci?.length === 2 && <> · {t("胜率区间", "Win interval")} {selected.win_ci.map(pct).join(" – ")}</>}</p>
      <button type="button" onClick={() => choose(latest.day)} className="min-h-11 text-left text-primary underline underline-offset-4 sm:min-h-8">
        {t("样本末日", "Last session")} {latest.day} · {latest.holding
          ? t("持有 ", "Holding ") + latest.holding
          : t(`空仓，候选 ${latest.pool} 只`, `In cash, ${latest.pool} candidates`)}
      </button>
    </div>
    <section ref={decision} tabIndex={-1} aria-label={t("逐日复盘", "Daily review")} className="scroll-mt-4 space-y-3 focus:outline-none">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="mr-1 text-base font-semibold">{t("逐日复盘", "Daily review")}</h2>
          {busiest && <Button variant="outline" size="sm" className="min-h-11 sm:min-h-9" onClick={() => choose(busiest.day)} aria-pressed={day === busiest.day}>
            {t("候选最多", "Largest pool")} · {busiest.pool}
          </Button>}
          {worst && <Button variant="outline" size="sm" className="min-h-11 sm:min-h-9" onClick={() => choose(worst.day)} aria-pressed={day === worst.day}>
            {t("亏损最大", "Worst loss")}
          </Button>}
        </div>
        <div className="flex min-w-0 items-center gap-2">
          <Button variant="outline" size="icon" className="size-11 shrink-0 sm:size-9" aria-label={t("上一次选股", "Previous selection")}
            disabled={!previous} onClick={() => previous && choose(previous.day)}><ChevronLeft /></Button>
          <Input type="date" aria-label={t("复盘日期", "Review date")} className="h-11 w-40 min-w-0 sm:h-9"
            min={selected.start} max={selected.end} value={day} onChange={e => { if (e.target.value) choose(e.target.value); }} />
          <Button variant="outline" size="icon" className="size-11 shrink-0 sm:size-9" aria-label={t("下一次选股", "Next selection")}
            disabled={!next} onClick={() => next && choose(next.day)}><ChevronRight /></Button>
        </div>
      </div>
      <SingleDecision day={day} report={data} choose={choose} />
      <p className="text-xs leading-5 text-muted-foreground">{t(
        "收盘确认达标或到期后，在下一开盘尝试退出。停牌或交易受限可能延迟成交。分红、送股可能改变持有期现金或股数。",
        "Exit is attempted at the next open after a confirmed close or expiry. Trading restrictions may delay the sale. Cash and share dividends can change cash or share counts.",
      )}</p>
    </section>
    <div>
      {trades.length > 0 && <Ledger rows={trades} day={day} choose={value => {
        choose(value);
        showDecision();
      }} />}
      <YearBreakdown selected={data.selected} baseline={data.baseline} />
      <Method data={data} />
    </div>
  </div>;
}

export function SingleOpportunity() {
  const t = useText();
  const query = useQuery({
    queryKey: ["opportunities", "single"],
    // A fixed report can finish once and be shared across remounts and date changes.
    queryFn: singleReport,
    staleTime: Infinity,
    retry: false,
  });
  if (query.isPending) return <div role="status">
    <p className="mb-3 text-sm">{t("正在读取单只回测…", "Loading single-stock study…")}</p>
    <LoadingState />
  </div>;
  if (query.isError) return <div role="alert"><ErrorState
    title={t("暂时无法读取单只回测报告", "Single-stock report unavailable")}
    message={t("请核对服务端版本。仍可切换到自选与扫描或历史信号统计。", "Check the server version. Watchlist and historical screens remain available.")}
    onRetry={() => void query.refetch()} /></div>;
  return <Review data={query.data} />;
}
