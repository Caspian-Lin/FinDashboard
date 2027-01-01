import { Link, useSearchParams } from "react-router-dom";
import { Table } from "@/components/ui/table";
import { price } from "@/lib/opportunities";
import { decisionAt, largestLead, studyLink, type Ranking, type SingleReport, type SingleTrade } from "@/lib/single-opportunity";
import { cn, formatCurrency, formatPercent } from "@/lib/utils";
import { useText, useTradeStatus } from "./opportunity-labels";

function PriorCases({ ranking }: { ranking: Ranking }) {
  const t = useText();
  const { prior } = ranking;
  if (!prior) return null;
  if (prior.status !== "observed" || prior.day !== ranking.day || prior.symbol !== ranking.top[0]?.symbol) {
    return <p className="text-xs text-warning">{t(
      "本次数据发布或日期与已核对账本不符，无法沿用历史首选记录。",
      "The release or date differs from the checked ledger. Prior picks are unavailable.",
    )}</p>;
  }
  const same = prior.same_symbol;
  const recent = prior.recent;
  return <section className="space-y-1 border-l-2 border-muted-foreground/50 pl-3 text-xs leading-5"
    aria-label={t("选股时已知结果", "Outcomes known at selection")}>
    <h4 className="font-semibold">{t("截至选股日已平仓", "Closed by selection date")} · {prior.day}</h4>
    <p>{t(`本方案自 ${prior.recent_start} 起`, `Study since ${prior.recent_start}`)} · {recent.closed
      ? t(`${recent.profitable} / ${recent.closed} 笔盈利，净赚至少 ${prior.target}% 有 ${recent.met} 笔，最低净收益 ${formatPercent(recent.worst_net)}。`,
        `${recent.profitable} / ${recent.closed} profitable, ${recent.met} earned ≥${prior.target}% net. Lowest return ${formatPercent(recent.worst_net)}.`)
      : t("无已平仓记录。", "No closed trades.")}</p>
    <p>{prior.symbol} · {same.closed ? t(
      `本账本此前 ${same.closed} 笔，${same.profitable} 笔盈利，${same.met} 笔净达标。上次退出 ${same.last_exit}。`,
      `${same.closed} earlier closes, ${same.profitable} profitable, ${same.met} met target net. Last exit ${same.last_exit}.`,
    ) : t("本账本此前没有该股的平仓记录。", "No earlier closed trades in this stock.")}</p>
  </section>;
}

export function RankingTable({ ranking, factors, origin }: {
  ranking: Ranking; factors: SingleReport["factors"];
  origin: { opportunity: string; budget?: number };
}) {
  const t = useText();
  const { top, pool } = ranking;
  const [first, runnerUp] = top;
  const lead = largestLead(top);
  const strongest = lead && factors[lead.index];
  const margin = runnerUp && first.score - runnerUp.score;
  return <section className="min-w-0 space-y-2">
    <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
      <h3 className="font-semibold">{t("首选依据", "Why this stock")}</h3>
      <span className="text-xs text-muted-foreground">{t(
        `${pool} 只候选，展示前 ${top.length} 名`,
        `Top ${top.length} of ${pool} candidates`,
      )}</span>
    </div>
    {first && <p className="text-sm leading-6">
      <strong>{first.symbol}</strong>{" "}
      {!runnerUp && pool > 1 ? t("排第一，暂无其他名次的分数。", "ranks first. Other scores are unavailable.")
        : !runnerUp ? t("是当天唯一的候选。", "was the only candidate.")
        : margin === 0 ? t("与第二名并列，按证券代码决定先后，同分不代表更有把握。", "tied with the runner-up. Symbol order breaks the tie and conveys no extra confidence.")
        : price(first.score) === price(runnerUp.score) ? t("与第二名的显示分数相同，按未舍入分数排名。", "and the runner-up have equal displayed scores. The original unrounded scores determine the order.")
        : margin < 0.005 ? t("领先第二名不足 0.01 分。", "led by less than 0.01 points.")
        : t(`领先第二名 ${price(margin)} 分。`, `led by ${price(margin)} points. `)}
      {lead && strongest && margin >= 0.005 && price(first.score) !== price(runnerUp.score) && t(
        `${strongest.name}拉开了最大差距，多 ${price(lead.points)} 分。`,
        `Largest edge from ${strongest.en} (+${price(lead.points)} points).`,
      )}
    </p>}
    <PriorCases ranking={ranking} />
    <Table aria-label={t("候选股得分明细", "Factor scores by stock")}
      className="text-right text-xs [&_td]:px-1 [&_td]:py-1.5 [&_th]:px-1 [&_th]:font-medium [&_tr]:border-b">
      <thead className="bg-muted"><tr>
        <th scope="col" className="text-left">{t("排名", "Rank")}</th>
        {top.map((candidate, i) => <th scope="col" key={candidate.symbol}>
          <Link className="inline-flex min-h-11 flex-col justify-center py-1.5 text-primary underline underline-offset-2 sm:min-h-9"
            aria-label={t(`第 ${i + 1} 名 ${candidate.symbol} 日线与财务`, `Rank ${i + 1}, ${candidate.symbol}, chart and financials`)}
            to={candidate.link} state={origin}>
            <span className="text-foreground">#{i + 1}</span>
            <span className="whitespace-nowrap font-mono">{candidate.symbol}</span>
          </Link>
        </th>)}
      </tr></thead>
      <tbody>
        <tr>
          <th scope="row" className="text-left">{t("综合分", "Score")}</th>
          {top.map((c, i) => <td key={c.symbol} className={cn("text-sm font-semibold", i === 0 && "bg-accent")}>{price(c.score)}</td>)}
        </tr>
        <tr>
          <th scope="row" className="text-left">{t("收盘价", "Close")}</th>
          {top.map(c => <td key={c.symbol}>¥{price(c.close)}</td>)}
        </tr>
        {factors.map((f, i) => <tr key={f.name}>
          <th scope="row" className="text-left">{t(f.name, f.en)} <span className="text-muted-foreground">/ {f.weight}</span></th>
          {top.map((c, col) => <td key={c.symbol}>
            <div className="relative isolate px-1 py-0.5">
              {f.weight > 0 && c.parts[i] != null && <span aria-hidden
                className={cn("absolute inset-y-0 right-0 -z-10", col === 0 ? "bg-chart-1/15" : "bg-muted")}
                style={{ width: Math.max(0, Math.min(100, c.parts[i] / f.weight * 100)) + "%" }} />}
              {price(c.parts[i])}
            </div>
          </td>)}
        </tr>)}
      </tbody>
    </Table>
    <p className="text-xs leading-5 text-muted-foreground">{t(
      "分项已按权重折算，斜线后为满分。分数仅用于当日排序，不能当作上涨概率。点击代码查看当日日线和财报。",
      "Weighted points, with each maximum after the slash. Scores rank that day’s candidates and do not estimate odds. Open a symbol for its chart and financials.",
    )}</p>
  </section>;
}

function CashFlow({ trade }: { trade: SingleTrade }) {
  const t = useText();
  const status = useTradeStatus();
  const { entry, entry_day, qty, target, confirmed, exit_day, exit_price, fees, profit } = trade;
  const entered = qty > 0 && entry != null;
  return <section className="min-w-0">
    <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
      <h3 className="font-semibold">{t("后续执行试算", "Subsequent execution")}</h3>
      <span className={cn("text-sm", !entered && "text-warning")}>{status(trade.status)}</span>
    </div>
    {!entered && <p className="my-2 text-sm leading-6">{trade.status === "awaiting_open"
      ? t("样本已到期末，尚无下一交易日开盘价。", "The next opening price falls outside the sample.")
      : t("首选未能入场，资金保留，不改买第二名。", "No entry. Cash was retained and the runner-up was not substituted.")}</p>}
    <dl className="mt-2 divide-y text-sm [&>div]:flex [&>div]:flex-wrap [&>div]:justify-between [&>div]:gap-x-3 [&>div]:py-2 [&_dt]:text-muted-foreground">
      <div><dt>{t("选股时现金", "Cash at selection")}</dt><dd>¥{formatCurrency(trade.cash_before)}</dd></div>
      {!entered && trade.attempt_day && <div><dt>{t("尝试入场", "Entry attempt")}</dt><dd>{trade.attempt_day}</dd></div>}
      {entered && <>
        <div><dt>{t("入场", "Entry")} {entry_day}</dt><dd>¥{price(entry)} × {qty} {t("股", "shares")}</dd></div>
        {trade.invested != null && <div><dt>{t("买入含费成本", "Entry incl. costs")}</dt><dd>¥{formatCurrency(trade.invested)}</dd></div>}
        {trade.initial_target != null && trade.initial_target !== target &&
          <div><dt>{t("初始目标价", "Initial target")}</dt><dd>¥{price(trade.initial_target)}</dd></div>}
        <div><dt>{confirmed ? t("确认时目标价", "Target at confirmation") : t("期内最后目标价", "Last target")}</dt>
          <dd>{target != null ? "¥" + price(target) : "—"}</dd></div>
        {trade.distributions?.map((d, i) => <div key={d.day + i}>
          <dt>{t("分红送转", "Distribution")} {d.day}</dt>
          <dd>{d.cash !== 0 && <>¥{formatCurrency(d.cash)} {t("（按八成计）", "(80% assumption)")} </>}
            {d.shares !== 0 && <>{d.shares} {t("股", "shares")}</>}</dd>
        </div>)}
        <div><dt>{t("收盘确认", "Confirmed at close")}</dt><dd>{confirmed ?? t("未确认", "Unconfirmed")}</dd></div>
        {trade.sales?.length ? trade.sales.map((sale, i) => <div key={sale.day + i}>
          <dt>{t("卖出", "Sale")} {sale.day}</dt>
          <dd className="text-right">¥{price(sale.price)} × {sale.shares} {t("股", "shares")}
            <span className="block text-xs text-muted-foreground">{t("本次成本", "Sale cost")} ¥{formatCurrency(sale.charge)}</span>
          </dd>
        </div>) : <div><dt>{t("退出", "Exit")} {exit_day}</dt><dd>{exit_price != null ? "¥" + price(exit_price) : "—"}</dd></div>}
        {trade.delay > 0 && <div><dt>{t("退出额外等候", "Exit delay")}</dt><dd>{trade.delay} {t("个交易日", "sessions")}</dd></div>}
        <div><dt>{t("成本合计", "Total costs")}</dt><dd>{fees != null ? "¥" + formatCurrency(fees) : "—"}</dd></div>
        <div><dt>{t("扣费后盈亏", "Net profit / loss")}</dt>
          <dd className={cn("font-semibold", profit != null && (profit > 0 ? "text-up" : profit < 0 && "text-down"))}>
            {profit == null ? "—" : (profit > 0 ? "+" : "") + formatCurrency(profit) + t(" 元", " CNY")}
            {trade.net != null && <> · {t("投入", "Invested")} {formatPercent(trade.net)}</>}
          </dd></div>
        {trade.status === "closed" && profit != null && trade.cash_before > 0 &&
          <div><dt>{t("按买前全部现金", "Return on pre-entry cash")}</dt><dd>{formatPercent(profit / trade.cash_before)}</dd></div>}
      </>}
      {trade.cash_after != null && <div><dt>{entered ? t("退出后现金", "Cash after sale") : t("保留现金", "Retained cash")}</dt>
        <dd>¥{formatCurrency(trade.cash_after)}</dd></div>}
    </dl>
    {trade.status === "open" && <p className="mt-2 text-xs text-muted-foreground">{t("已入场但尚未退出，不计入已平仓胜率。", "Open trades are excluded from the win rate.")}</p>}
  </section>;
}

function Renewals({ trade, report, day, choose }: {
  trade: SingleTrade; report: SingleReport; day: string; choose: (value: string) => void;
}) {
  const t = useText();
  const [params] = useSearchParams();
  return <>{trade.extensions?.map((check, i) => {
    if (trade.day !== day && check.day !== day) return null;
    return <details key={check.day} open={day === check.day} className="border-t text-sm">
      <summary className="cursor-pointer py-2 leading-6">
        {t(`第 ${i + 1} 次续持`, `Extension ${i + 1}`)} · {check.day} · {t(
          `${check.pool} 只候选中仍排第一`, `Still first of ${check.pool} candidates`,
        )}
      </summary>
      <p className="leading-6">{t(
        `${check.symbol} 到期仍未确认止盈，按 ¥${formatCurrency(check.budget)} 复核得 ${price(check.score)} 分，续持 ${report.sessions} 个交易日。`,
        `${check.symbol} had no confirmed target at expiry. Its score was ${price(check.score)} with ¥${formatCurrency(check.budget)}. The holding period extended by ${report.sessions} sessions.`,
      )}</p>
      <dl className="my-2 flex flex-wrap gap-x-4 gap-y-2 text-xs">
        {report.factors.map((factor, j) => <div key={factor.name}>
          <dt className="text-muted-foreground">{t(factor.name, factor.en)}</dt>
          <dd>{price(check.parts[j])} / {factor.weight}</dd>
        </div>)}
      </dl>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        {check.day !== day && <button type="button" className="min-h-11 text-primary underline underline-offset-4 sm:min-h-8"
          onClick={() => choose(check.day)}>{t("查看续持日", "Review extension date")} · {check.day}</button>}
        {check.link && <Link className="inline-flex min-h-11 items-center text-primary underline underline-offset-4 sm:min-h-8"
          to={check.link} state={{ opportunity: studyLink("carry", check.day, false, report.budget, params) }}>{t("续持日行情", "Extension day chart")}
          {check.close != null && " · ¥" + price(check.close)}</Link>}
      </div>
    </details>;
  })}</>;
}

export function SingleDecision({ report, day, choose }: {
  report: SingleReport; day: string; choose: (value: string) => void;
}) {
  const t = useText();
  const [params] = useSearchParams();
  const { trade, ranking, equity, holding, previous } = decisionAt(report, day);
  return <div className="space-y-3">
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-sm" aria-live="polite">
      <span className="font-medium">{day}</span>
      {equity && <span>{t("收盘总资产", "Closing equity")} ¥{formatCurrency(equity.value)}</span>}
      {holding && <span>{t("持有", "Holding")} {holding}</span>}
      {ranking && <span>{t("当日首选", "Top pick")} {ranking.top[0]?.symbol ?? "—"}</span>}
    </div>
    {ranking && ranking.top.length > 0 ? (
      <div className="grid min-w-0 gap-5 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
        <RankingTable ranking={ranking} factors={report.factors}
          origin={{ opportunity: studyLink(report.selected.id === "D" ? "carry" : "original", day, false, report.budget, params) }} />
        {trade ? <div className="min-w-0">
          <CashFlow trade={trade} />
          <Renewals trade={trade} report={report} day={day} choose={choose} />
        </div> : <p className="text-sm">{t(
          "样本末日仅有历史排名，没有后续成交数据。",
          "The final ranking has no subsequent fill data.",
        )}</p>}
      </div>
    ) : <div className="flex flex-wrap items-center gap-x-3 gap-y-2 bg-muted px-3 py-2 text-sm">
      {holding ? t("资金已占用，持有期间不再另选。", "Capital committed. No new selection while holding.")
        : equity || day === report.latest.day ? t("当日空仓，没有新的入选记录。", "In cash at close. No new picks.")
        : t("这天没有复盘记录，请选报告内的交易日。", "No record. Select a covered trading day.")}
      {previous && <button type="button" className="min-h-11 text-primary underline underline-offset-4 sm:min-h-8" onClick={() => choose(previous.day)}>
        {t("查看上次选股", "Previous pick")} · {previous.day}
      </button>}
    </div>}
    {holding && previous && <Renewals trade={previous} report={report} day={day} choose={choose} />}
  </div>;
}
