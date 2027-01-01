import { useRef, useState, type RefObject } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { ArrowDown, ChevronLeft, ChevronRight, Info } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ErrorState, LoadingState } from "@/components/ui/states";
import { Table } from "@/components/ui/table";
import { pct, price } from "@/lib/opportunities";
import { decisionAt, openingCapital, singleReport, studyFrom, studyLink, type SingleReport, type SingleStats, type SingleStudy, type SingleTrade } from "@/lib/single-opportunity";
import { cn, formatCurrency, formatPercent } from "@/lib/utils";
import { useReviewParams } from "@/lib/use-review-params";
import { useGapLabels, useText, useTradeStatus } from "./opportunity-labels";
import { CarryScan } from "./CarryScan";
import { FlatOpenExample } from "./FlatOpenExample";
import { SingleEquityChart } from "./SingleEquityChart";
import { RankingTable, SingleDecision } from "./SingleDecision";
import { CapitalComparison, OpportunityComparison } from "./OpportunityComparison";
import { SelectiveOpportunity } from "./SelectiveOpportunity";

function sharpe(value?: number | null) {
  return value == null ? "—" : value.toFixed(3);
}

function Comparison({ selected, baseline }: Pick<SingleReport, "selected" | "baseline">) {
  const t = useText();
  const rows: [string, (r: SingleStats) => string][] = [
    [t("扣费胜率", "Win rate after costs"), r => pct(r.win_rate)],
    [t("盈利 / 平仓", "Wins / closed"), r => r.wins + " / " + r.closed],
    [t("期末总资产", "Final equity"), r => "¥" + formatCurrency(r.ending_equity)],
    [t("累计净收益", "Total net return"), r => formatPercent(r.total_return)],
    [t("年化净收益（252 日）", "Annualized net (252d)"), r => formatPercent(r.annualized_return)],
    [t("日历年化", "Calendar CAGR"), r => formatPercent(r.annualized_return_calendar)],
    [t("夏普比率", "Sharpe ratio"), r => sharpe(r.sharpe_rf0_ddof1)],
    [t("最大回撤", "Max drawdown"), r => pct(r.max_drawdown)],
    [t("双倍成本累计收益", "Double-cost return"), r => formatPercent(r.stress_return)],
  ];
  if (selected.stress_metrics && baseline.stress_metrics) {
    rows.push(
      [t("双倍成本年化（252 日）", "Double-cost annualized (252d)"), r => formatPercent(r.stress_metrics?.annualized_return)],
      [t("双倍成本夏普", "Double-cost Sharpe"), r => sharpe(r.stress_metrics?.sharpe_rf0_ddof1)],
    );
  }
  return <section className="min-w-0 tabular-nums">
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
    <p className="text-xs leading-5 text-muted-foreground">{t(
      "日历年化按实际天数折算。夏普用扣费后每日收益（含空仓日）计算，按 252 日年化，无风险利率为 0，采用样本标准差。",
      "Calendar CAGR uses elapsed days. Sharpe uses daily net returns including cash days, sample deviation, a zero risk-free rate and 252 trading days.",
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
  const fee = data.fee_model;
  return <details className="border-t">
    <summary className="cursor-pointer py-3 font-medium">{data.validation.length
      ? t("评分规则、成本与早期方案", "Scoring, costs and earlier variants")
      : t("评分规则、续持与成本", "Scoring, extensions and costs")}</summary>
    <p className="mb-3 text-sm leading-6">{t(data.policy, data.policy_en)}</p>
    {fee && <p className="mb-3 text-sm leading-6">{t(
      `按可用现金买入 ${fee.buy_lot} 股的整数倍，含费用。买卖各计佣金 ${pct(fee.commission_rate)}（最低 ${fee.minimum_commission} 元）、过户费 ${(fee.transfer_rate * 100).toFixed(3)}% 和滑点 ${pct(fee.slippage_rate)}，卖出再计印花税 ${pct(fee.sell_stamp_rate)}。全期用固定假设，未按历史税率和个人券商费率逐笔还原。`,
      `Buy multiples of ${fee.buy_lot} shares within available cash including costs. Each side pays ${pct(fee.commission_rate)} commission (minimum ¥${fee.minimum_commission}), ${(fee.transfer_rate * 100).toFixed(3)}% transfer fee and ${pct(fee.slippage_rate)} slippage. Sales add ${pct(fee.sell_stamp_rate)} stamp duty. These are fixed assumptions. Actual historical taxes and broker charges may differ.`,
    )}</p>}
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
      <Table className="min-w-[51rem] whitespace-nowrap text-right text-xs [&_td]:p-2 [&_th]:p-2 [&_th]:font-medium [&_tr]:border-b">
        <thead className="bg-muted"><tr>
          <th scope="col" className="text-left">{t("方案", "Variant")}</th>
          <th scope="col">{t("交易日 / 目标", "Sessions / target")}</th>
          <th scope="col">{t("盈利 / 平仓", "Wins / closed")}</th><th scope="col">{t("扣费胜率", "Win rate")}</th>
          <th scope="col">{t("年化净收益（252 日）", "Annualized net (252d)")}</th>
          <th scope="col">{t("夏普", "Sharpe")}</th>
          <th scope="col">{t("累计净收益", "Net return")}</th><th scope="col">{t("最大回撤", "Max drawdown")}</th>
          <th scope="col">{t("双倍成本累计收益", "Double-cost return")}</th>
        </tr></thead>
        <tbody>{data.validation.map(row => <tr key={row.id} className={cn(row.id === data.selected.id && "bg-accent")}>
          <th scope="row" className="text-left">{row.id} · {t(row.name, row.en)}
            {row.id === data.selected.id && t("（本次复核）", " (under review)")}</th>
          <td>{row.sessions && row.target_pct != null ? row.sessions + " / +" + row.target_pct + "%" : "—"}</td>
          <td>{row.wins} / {row.closed}</td><td>{pct(row.win_rate)}</td>
          <td>{formatPercent(row.annualized_return)}</td><td>{sharpe(row.sharpe_rf0_ddof1)}</td>
          <td>{formatPercent(row.total_return)}</td><td>{pct(row.max_drawdown)}</td><td>{formatPercent(row.stress_return)}</td>
        </tr>)}</tbody>
      </Table>
    </>}
    <p className="py-2 text-xs leading-5 text-muted-foreground">{t(
      "历史区间已被研究使用，无法代替独立的前向检验。双倍成本将佣金、最低收费、过户费、卖出税与滑点翻倍，重新计算手数和余额。",
      "These historical periods have been seen. Independent forward testing is still needed. The stress run doubles commissions, minimum fees, transfer fees, sell tax and slippage, then recalculates lots and cash.",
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
        <td>{status(row.status)}{row.extensions?.length ? " · " + t("续持 ", "Extensions ") + row.extensions.length : ""}</td>
        <td>{formatCurrency(row.profit)}</td><td>{formatCurrency(row.cash_after)}</td>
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

function FrozenRanking({ data, day, element }: {
  data: SingleReport; day: string; element: RefObject<HTMLDetailsElement | null>;
}) {
  const t = useText();
  const [params] = useSearchParams();
  const [open, setOpen] = useState(params.get("watch") === "1");
  const { watch } = data;
  const position = data.latest.position;
  if (!watch) return null;
  const first = watch.top[0];
  const label = watch.reference?.symbol === first?.symbol ? watch.reference?.name : undefined;
  return <details ref={element} open={open} onToggle={e => setOpen(e.currentTarget.open)} className="scroll-mt-3 border-b pb-2">
    <summary className="cursor-pointer py-2 font-medium">
      {t("冻结日空仓排名", "Frozen ranking assuming cash only")} · {watch.day}
      {first && <span className="ml-2 inline-block text-sm text-primary">
        {t("第一名", "Top")} {label && t(label + " ", "")}{first.symbol} · {first.score.toFixed(2)} {t("分", "pts")}
      </span>}
    </summary>
    {open && <CarryScan returnDay={day} budget={watch.budget} />}
    {open && <div className="mt-3 grid gap-4 border-t py-2 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
      <div className="space-y-2 leading-6 lg:order-2">
        <h3 className="font-medium">{t("独立观察，未验证后续走势", "Separate snapshot, no follow-up")}</h3>
        <p>{t(
          `数据截至 ${watch.day}，假设当天空仓并有 ¥${formatCurrency(watch.budget)} 可用。仅按方案 D 的规则排序，未使用后续行情，也不计入回测或胜率。`,
          `Data through ${watch.day}. This assumes ¥${formatCurrency(watch.budget)} cash and no position. D ranks stocks without future quotes. The snapshot is excluded from the backtest and win rate.`,
        )}</p>
        <FlatOpenExample example={watch.reference} first={watch.top[0]?.symbol} budget={watch.budget} />
        {data.latest.day === watch.day && position && position.symbol === data.latest.holding && <p className="font-medium tabular-nums">{t(
          `持仓账本 · ${position.entry_day} 按 ¥${price(position.entry)} 买入 ${position.symbol} 共 ${position.qty} 股，收盘确认价 ¥${price(position.target)}。`,
          `Ledger · ${position.qty} shares of ${position.symbol} at ¥${price(position.entry)} on ${position.entry_day}. Closing target ¥${price(position.target)}.`,
        )}</p>}
        {data.latest.day === watch.day && data.latest.holding && <p>{t(
          `当日回测账户已持有 ${data.latest.holding}，不能另开仓。即使代码相同，不同预算下的评分也可能不同。`,
          `The account already held ${data.latest.holding}. No new position was allowed. A different budget can change a stock’s score.`,
        )}</p>}
        <p className="text-xs text-warning">{t("仅供核对历史数据，不提供买入建议。", "Historical data only. No buy recommendation.")}</p>
      </div>
      {watch.top.length > 0 ? <RankingTable ranking={watch} factors={data.factors}
        origin={{ opportunity: studyLink("carry", day, true, data.budget, params) }} /> : <p>{t("当日没有符合条件的股票。", "No matches that day.")}</p>}
    </div>}
  </details>;
}

function TargetSummary({ data }: { data: SingleReport }) {
  const t = useText();
  const closed = data.trades.filter(r => r.status === "closed");
  if (!closed.length) return null;
  const confirmed = closed.filter(r => r.confirmed);
  const initial = confirmed.filter(r => !r.extensions?.length);
  const metTarget = closed.filter(r => r.net != null && r.net >= data.target_pct / 100);
  return <p className="text-xs font-medium leading-5">{t(
    `${closed.length} 笔平仓中，${confirmed.length} 笔收盘确认止盈，其中 ${initial.length} 笔在首 ${data.sessions} 个交易日确认。`,
    `Of ${closed.length} closed trades, ${confirmed.length} confirmed the target at close, including ${initial.length} in the first ${data.sessions} sessions. `,
  )}{closed.every(r => r.net != null) && <strong>{t(
    `扣费后净收益达到 ${data.target_pct}% 的有 ${metTarget.length} 笔（${pct(metTarget.length / closed.length)}）。`,
    `${metTarget.length} earned at least ${data.target_pct}% net (${pct(metTarget.length / closed.length)}).`,
  )}</strong>}</p>;
}

function CarrySummary({ data }: { data: SingleReport }) {
  const t = useText();
  const counts = new Map<string, number>();
  for (const row of data.trades) {
    const code = row.top[0]?.symbol;
    if (code && row.status === "closed") counts.set(code, (counts.get(code) ?? 0) + 1);
  }
  const leaders = [...counts.values()].sort((a, b) => b - a).slice(0, 3);
  const count = leaders.reduce((sum, n) => sum + n, 0);
  const extensions = data.trades.reduce((n, r) => n + (r.extensions?.length ?? 0), 0);
  const early = data.early;
  return <div className="text-xs leading-5">
    <p>{t(`共续持 ${extensions} 次`, `${extensions} extensions`)}
      {data.selected.open && " · " + t("期末仍有一笔未平仓", "One position open at the end")}</p>
    {leaders.length === 3 && <p className="text-warning">{t(
      `平仓涉及 ${counts.size} 只股票，最常持有的三只占 ${count} / ${data.selected.closed} 笔。`,
      `Closed trades span ${counts.size} stocks. Three account for ${count} of ${data.selected.closed} trades. `,
    )}{data.version === "single_carry_647_v1" && t("三只均为银行股，行业集中。", "All three are banks, with high sector concentration.")}</p>}
    {early && <p>{t(
      `探索期截至 ${early.end}，${early.closed} 笔平仓中 ${early.wins} 笔盈利，累计净收益 ${formatPercent(early.total_return)}。之后在已看过的历史中延续原账户，资金与持仓均未重置。`,
      `Exploration through ${early.end} had ${early.wins} wins in ${early.closed} closed trades, returning ${formatPercent(early.total_return)} net. Cash and positions carried forward into previously seen history.`,
    )}{early.annualized_return != null && t(
      `探索期年化净收益（252 日）${formatPercent(early.annualized_return)}，夏普 ${sharpe(early.sharpe_rf0_ddof1)}。`,
      ` Annualized net (252d) ${formatPercent(early.annualized_return)}, Sharpe ${sharpe(early.sharpe_rf0_ddof1)}.`,
    )}</p>}
  </div>;
}

function Review({ data, study }: { data: SingleReport; study: SingleStudy }) {
  const t = useText();
  const gap = useGapLabels();
  const { params, update } = useReviewParams();
  const decision = useRef<HTMLElement>(null);
  const local = useRef<HTMLDetailsElement>(null);
  const { latest, selected, trades } = data;
  const carry = study === "carry";
  const renewal = trades.find(row => row.extensions?.length)?.extensions?.[0];
  const busiest = trades.reduce<SingleTrade | undefined>((best, row) => !best || row.pool > best.pool ? row : best, undefined);
  const worst = trades.reduce<SingleTrade | undefined>((low, row) =>
    row.status === "closed" && (row.profit ?? 0) < (low?.profit ?? 0) ? row : low, undefined);
  const warnings = new Set(data.gaps.map(code => carry && code === "unstable"
    ? t("稳定性尚待检验", "Stability untested") : gap(code)));
  if (data.quality === "warnings") warnings.add(gap("data_quality"));
  const day = params.get("date") || (data.comparison ? trades.at(-1)?.day : busiest?.day) || latest.day;
  const { previous, next, ranking } = decisionAt(data, day);
  const showDecision = () => {
    decision.current?.focus({ preventScroll: true });
    decision.current?.scrollIntoView({ block: "start" });
  };
  const choose = (date: string) => update({
    mode: "single", study, date, watch: null, capital: data.budget === 5000 ? null : String(data.budget),
  });
  return <div className="space-y-4 text-sm tabular-nums">
    {carry && data.comparison?.capital_options && <CapitalComparison
      options={data.comparison.capital_options} current={data.budget}
      choose={budget => update({ mode: "single", study: "carry", capital: String(budget) }, false)} />}
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
        <h2 className="text-base font-semibold">
          {t(`¥${formatCurrency(data.budget, 0)} 起步，一次只持有一只`, `Start with ¥${formatCurrency(data.budget, 0)}, hold one stock at a time`)}
        </h2>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          {ranking?.top[0] && <Button variant="link" className="min-h-11 px-0 text-xs sm:min-h-8 sm:text-sm" onClick={showDecision}>
            {day} · {t("查看首选", "Review top pick")} {ranking.top[0].symbol}<ArrowDown aria-hidden />
          </Button>}
          {carry && data.watch && <Button variant="outline" className="min-h-11 text-xs sm:min-h-9 sm:text-sm" onClick={() => {
            const section = local.current;
            if (!section) return;
            section.open = true;
            section.querySelector("summary")?.focus({ preventScroll: true });
            section.scrollIntoView({ block: "start" });
          }}>
            {t("本地复排与空仓候选", "Local scan and cash-only picks")}<ArrowDown aria-hidden />
          </Button>}
        </div>
      </div>
      <p className="text-muted-foreground">{selected.start} – {selected.end} · {selected.id} · {t(
        `${data.sessions} 个交易日，目标 +${data.target_pct}%`, `${data.sessions} sessions, target +${data.target_pct}%`,
      )}</p>
      {carry && <p className="text-xs leading-5">{t(
        `到期时若仍未确认止盈，且原股依然排名第一，可续持两次，计划最长 ${data.sessions * 3} 个交易日。续持不重复买入，不重置目标价。`,
        `At expiry, extend only if the target remains unconfirmed and the stock still ranks first. Up to two extensions (${data.sessions * 3} planned sessions) without a new purchase or target reset.`,
      )}</p>}
      <TargetSummary data={data} />
      {(!data.verified || data.historical_passed === false || warnings.size > 0) && <div className="flex items-start gap-2 text-xs leading-5 text-warning">
        <Info aria-hidden className="mt-0.5 size-4 shrink-0" />
        <div>
          <strong>{carry ? t("历史探索与已见数据延续，尚未正式验证", "Exploration and previously seen history. No formal validation.")
            : data.historical_passed === false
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
    {data.comparison && <OpportunityComparison report={data.comparison} target={data.target_pct} trades={trades} update={update} review={date => {
      choose(date);
      showDecision();
    }} />}
    {data.comparison?.flat_start && params.get("basis") === "flat" && <h3 className="pt-1 text-sm font-semibold">
      {t("以下为 2018 年起的连续账户与原选股记录", "Continuous account since 2018 and its original selections")}
    </h3>}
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
    {carry && <CarrySummary data={data} />}
    {carry && <FrozenRanking data={data} day={day} element={local} />}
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
          {renewal && <Button variant="outline" size="sm" className="min-h-11 sm:min-h-9" onClick={() => choose(renewal.day)} aria-pressed={day === renewal.day}>
            {t("首次续持", "First extension")}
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
        "收盘确认达标或到期不再续持时，在下一开盘尝试退出。停牌或交易受限可能延迟成交。分红、送股可能改变持有期现金或股数。",
        "Exit is attempted at the next open after confirmation or expiry without an extension. Trading restrictions may delay the sale. Distributions can change cash or share counts.",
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
  const [params, navigate] = useSearchParams();
  const lastCarryBudget = useRef(50000);
  const requested = studyFrom(params);
  const selective = params.get("study") === "selective";
  const budget = openingCapital(params);
  const query = useQuery({
    queryKey: ["opportunities", "single", requested, budget],
    // Tabs can keep the outgoing panel mounted for a frame as the URL changes.
    enabled: !selective && !["scan", "study", "explore", "evidence", "target"].includes(params.get("mode") ?? ""),
    // A fixed report can finish once and be shared across remounts and date changes.
    queryFn: () => singleReport(requested, budget),
    staleTime: Infinity,
    retry: false,
  });
  const fallback = !selective && requested === "carry" && query.data?.selected.id === "O";
  const study = fallback ? "original" : requested;
  const active = selective ? "selective" : study;
  const options: [SingleStudy | "selective", string, string][] = [
    ["carry", t("D · 连续分红与低回撤", "D · Dividends and low drawdown"), t("五档本金", "Five balances")],
    ["original", t("O · 市场转强与股息", "O · Market breadth and dividends"), t("留段复核", "Holdout review")],
    ["selective", t("低频 · 20% 目标", "Low frequency · 20% target"), t("分段复核", "Period review")],
  ];
  return <div className="space-y-3">
    <div className="grid grid-cols-3 gap-2" role="group" aria-label={t("选择单只回测方案", "Choose account study")}>
      {options.map(([key, name, status]) => <button key={key} type="button" className={cn(
        "rounded-md border px-2 py-2 text-left text-xs hover:bg-muted sm:px-3 sm:text-sm",
        active === key && "border-primary bg-accent",
      )} aria-label={name + " · " + status} aria-pressed={active === key} onClick={() => {
        if (fallback && key === "carry") void query.refetch();
        else if (key !== active || fallback || query.isError) {
          if (active === "carry" && query.data?.budget === budget) lastCarryBudget.current = budget;
          const target = new URLSearchParams({ mode: "single", study: key });
          if (key === "carry") target.set("capital", String(lastCarryBudget.current));
          for (const field of ["interval", "index", "basis"]) {
            const value = params.get(field);
            if (value) target.set(field, value);
          }
          navigate(target);
        }
      }}>
        <span className="hidden font-medium sm:block">{name}</span>
        <span className="block font-medium sm:hidden">{key === "carry" ? t("D · 连续分红", "D · Dividends")
          : key === "original" ? t("O · 市场转强", "O · Breadth") : t("低频 · 20%", "20% goal")}</span>
        <span className="text-xs text-muted-foreground">{status}</span>
      </button>)}
    </div>
    {fallback && <p role="status" className="text-sm text-warning">{t(
      "当前服务未提供 D 探索报告，以下显示原有 O 留段复核。点击 D 可重试。",
      "D is unavailable on this server. Showing holdout O. Select D to retry.",
    )}</p>}
    {!selective && !fallback && query.data && query.data.budget !== budget && <p role="status" className="text-sm text-warning">{t(
      "此服务只提供原始 5,000 元报告，无法显示所选资金档。", "Only the original ¥5,000 report is available on this server.",
    )}</p>}
    {selective ? <SelectiveOpportunity /> : query.isPending ? <div role="status">
      <p className="mb-3 text-sm">{t("正在读取单只回测…", "Loading single-stock study…")}</p>
      <LoadingState />
    </div> : query.isError ? <div role="alert"><ErrorState
      title={t("暂时无法读取单只回测报告", "Single-stock report unavailable")}
      message={t("请核对服务端版本。仍可切换到其他方案、自选与扫描或历史信号统计。", "Check the server version. The other study and local screens remain available.")}
      onRetry={() => void query.refetch()} /></div> : <Review key={study + query.data.budget} data={query.data} study={study} />}
  </div>;
}
