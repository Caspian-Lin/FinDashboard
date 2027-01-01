import { useState } from "react";
import {
  matchesBudgetCase, matchesBudgetReview, pct, type PairedOutcome, type TargetPeriod, type TargetReview,
} from "@/lib/opportunities";
import { formatCurrency } from "@/lib/utils";
import { useText } from "./opportunity-labels";

const entryAmount = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 4 });

function Count({ label, hits, total }: { label: string; hits: number; total: number }) {
  return <div>
    <dt className="text-xs text-muted-foreground">{label}</dt>
    <dd className="flex flex-wrap items-baseline gap-x-2">
      <strong className="text-lg">{pct(total ? hits / total : null)}</strong>
      <span className="text-xs text-muted-foreground">{hits} / {total}</span>
    </dd>
  </div>;
}

function PeriodComparison({ report, hasBudget }: { report: TargetReview; hasBudget: boolean }) {
  const t = useText();
  const { all, earlier, recent } = report;
  const periods: [string, TargetPeriod][] = earlier
    ? [[t("近 365 天", "Last 365d"), recent], [t("此前", "Earlier"), earlier], [t("全期", "All"), all]]
    : [[t("已覆盖时段", "Available period"), all]];
  const references = [
    ["market", t("沪深 300", "CSI 300")],
    ["demand", t("活期", "Demand deposit")],
    ["treasury", t("3 个月国债", "3m Treasury")],
  ] as const;
  return <div className="space-y-2">
    <div className="overflow-x-auto">
      <table aria-label={t("按观察日比较净达标率与同期参照", "Net targets and matched returns by signal date")}
        className="w-full table-fixed text-right text-xs leading-5 tabular-nums [&_td]:px-0.5 [&_td]:py-1.5 [&_th]:px-0.5 [&_th]:py-1.5 [&_th]:font-medium [&_tr]:border-b sm:[&_td]:px-2 sm:[&_th]:px-2">
        <thead className="bg-muted"><tr>
          <th scope="col" className="text-left">{t("按观察日", "Signal date")}</th>
          {periods.map(([label, row]) => <th scope="col" key={label} className="align-top">{label}
            <span className="block text-[11px] font-normal text-muted-foreground">
              <span className="block whitespace-nowrap lg:inline">{row.start}</span>
              <span className="hidden lg:inline"> – </span><span className="whitespace-nowrap">{row.end}</span>
            </span>
          </th>)}
        </tr></thead>
        <tbody>
          <tr><th scope="row" className="text-left">{t("观察数", "Signals")}</th>
            {periods.map(([label, row]) => <td key={label}>{row.total}</td>)}</tr>
          <tr><th scope="row" className="text-left">{t("净达标率", "Net target")}
            <span className="block text-muted-foreground">{t("达标 / 退出", "Met / exits")}</span></th>
            {periods.map(([label, row]) => <td key={label}>{pct(row.met_rate)}
              <span className="block text-muted-foreground">{row.met} / {row.closed}</span></td>)}</tr>
          <tr className="bg-muted/70 font-semibold"><th scope="row" className="text-left">{t("平均净收益", "Avg. net")}</th>
            {periods.map(([label, row]) => <td key={label}>{pct(row.mean_net)}</td>)}</tr>
          <tr><th scope="row" className="text-left">{t("最差净收益", "Worst net")}</th>
            {periods.map(([label, row]) => <td key={label}>{pct(row.worst_net)}</td>)}</tr>
          <tr><th scope="row" className="text-left">{t("到期均值", "Hold avg.")}</th>
            {periods.map(([label, row]) => <td key={label}>{pct(row.mean_hold)}</td>)}</tr>
          {hasBudget && <tr><th scope="row" className="text-left">{t("平均未投入", "Avg. idle")}</th>
            {periods.map(([label, row]) => <td key={label}>{pct(row.on_budget?.mean_unspent)}</td>)}</tr>}
          {references.map(([key, name]) => <tr key={key}>
            <th scope="row" className="text-left">{name}
              <span className="block text-muted-foreground">{t("超额 / 跑赢", "Diff. / wins")}</span></th>
            {periods.map(([label, row]) => {
              const ref = row.comparisons[key];
              return <td key={label}>{row.closed && ref.paired === row.closed && ref.mean != null && ref.excess != null ?
                <>
                  <div>{(ref.mean * 100).toFixed(key === "market" ? 2 : 3)}%</div>
                  <div className="text-muted-foreground">
                    <span className="whitespace-nowrap">{ref.excess > 0 ? "+" : ""}{(ref.excess * 100).toFixed(2)}</span>
                    {" · "}<span className="whitespace-nowrap">{ref.beats}/{row.closed}</span>
                  </div>
                </> : row.closed ? <>{t("覆盖", "Paired")} {ref.paired}/{row.closed}</> : "—"}</td>;
            })}
          </tr>)}
        </tbody>
      </table>
    </div>
    <p className="text-xs leading-5 text-muted-foreground">{t(
      "每个参照列出平均收益、个股扣费收益减参照的差值（百分点）和跑赢笔数。逐笔配对，缺一笔只列覆盖数。单笔均值不能当作账户年化。",
      "Each reference shows its average, net minus reference in percentage points, and wins. Gaps show coverage only. These are per-trade means.",
    )}</p>
    <details className="text-xs leading-5 text-muted-foreground">
      <summary className="cursor-pointer py-2 text-foreground">{t("同期参照与样本口径", "Reference and sample details")}</summary>
      <p>{t(
        "沪深 300 使用同一份日线发布的入场与退出开盘价，不计指数交易成本。中行挂牌活期和上月末财政部 3 个月国债收益率按实际天数除以 365 逐日复利，从入场日计到退出日前一天，仅估算现金机会成本。",
        "CSI 300 uses matching opens in the same bars release, without trading costs. Bank of China demand rates and prior month-end Chinese Treasury yields compound daily on ACT/365 from the entry date through the day before exit. Cash references are estimates.",
      )} · {report.benchmark} · {report.cash_version}</p>
      <p>{t(
        "以观察日归组，退出可能跨组。仅使用截至原观察日的行情。未完成、无法买入和退出受阻的记录保留在观察数中。历史比例不能预测未来。",
        "Grouped by signal date. Exits may fall in a later period. Data stops at the original cutoff. Signals include pending, skipped and blocked cases. Historical rates are not forecasts.",
      )}</p>
      {hasBudget && <p>{t(
        "平均未投入只看已配对退出，逐笔计算买入后剩余现金占预算的比例。按全部预算比较时，假设替代方案将全部资金用于指数或现金参照。",
        "Idle cash is the mean share of each paired trade’s budget left after entry. On the budget basis the alternative allocates the entire amount to the index or cash reference.",
      )}</p>}
    </details>
  </div>;
}

/** A follow-up and a historical example must show the same two denominators. */
export function PairedReturns({ row, budget, target }: {
  row: PairedOutcome; budget: number; target: number;
}) {
  const t = useText();
  if (row.status !== "closed" || row.net == null || row.hold == null) return null;
  const whole = matchesBudgetCase(row, budget, target);
  const result = (met: boolean) => met ? t("达标", "Met") : t("未达标", "Missed");
  return <div className="space-y-1 text-xs leading-5">
    <p>{t("含费投入", "Entry outlay")}{whole && row.invested != null && " ¥" + entryAmount.format(row.invested)}
      {" · "}<strong>{pct(row.net)} {result(row.net >= target / 100 - 1e-12)}</strong>
      {" · "}{t("持有到期", "Hold")} {pct(row.hold)}</p>
    {whole && <p>{t("全部预算", "Full budget")} ¥{formatCurrency(budget, 0)}
      {" · "}<strong>{pct(row.budget_return)} {result(row.budget_met === true)}</strong>
      {" · "}{t("持有到期", "Hold")} {pct(row.budget_hold)}</p>}
    {!whole && row.budget_return != null && <p className="text-warning">
      {t("无法核对预算收益，已隐藏。", "Could not verify the budget return. It is hidden.")}
    </p>}
  </div>;
}

export function TargetHistory({ report, budget }: { report: TargetReview; budget?: number }) {
  const t = useText();
  const [useBudget, setUseBudget] = useState(false);
  const hasBudget = matchesBudgetReview(report, budget);
  const whole = hasBudget && useBudget;
  const select = (row: TargetPeriod) => whole ? { ...row, ...row.on_budget } : row;
  const recent = select(report.recent);
  const all = select(report.all);
  const earlier = report.earlier && select(report.earlier);
  const { target } = report;
  const label = earlier ? t("近 365 天", "Last 365 days") : t("已覆盖时段", "Available period");
  return <section className="space-y-2 py-1" aria-label={t("净收益达标复核", "Net target review")}>
    <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
      <h4 className="font-semibold">{label} · {t("净赚至少 ", "Net gain of at least ")}{target}%</h4>
      <span className="text-xs text-muted-foreground">{recent.start} – {recent.end}</span>
    </div>
    {hasBudget && budget != null && <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <label className="inline-flex items-center gap-2 text-xs font-medium">
        {t("净收益分母", "Return basis")}
        <select className="min-h-11 max-w-full rounded-md border bg-background px-2 text-sm sm:min-h-9"
          value={whole ? "budget" : "invested"} onChange={e => setUseBudget(e.target.value === "budget")}>
          <option value="invested">{t("含费投入", "Entry outlay incl. costs")}</option>
          <option value="budget">{t("全部预算", "Full budget")} ¥{formatCurrency(budget, 0)}</option>
        </select>
      </label>
      <span className="text-xs text-muted-foreground">{t(
        "每笔按同一预算独立计算，未投入现金不计息。",
        "Each trade starts with the same budget. Idle cash earns no interest.",
      )}</span>
    </div>}
    {!hasBudget && report.budget != null && <p className="text-xs text-warning">{t(
      "预算数据与筛查不符，以下仅显示含费投入收益。",
      "Budget results do not match this study. Only returns on entry outlay are shown.",
    )}</p>}
    <p className="text-sm">{!recent.closed
      ? recent.total ? t("这段时间触发的观察没有完成退出的记录，无法估计达标率。", "No completed exits for signals in this period. Target rate unavailable.")
        : t("没有触发观察条件，无法估计达标率。", "No signals in this period. Target rate unavailable.")
      : t(
        recent.closed + " 笔退出中有 " + recent.met + " 笔达标，最差一笔净收益 " + pct(recent.worst_net) + "。",
        recent.met + " of " + recent.closed + " completed exits met the goal. Worst net return " + pct(recent.worst_net) + ".",
      )}
      {recent.closed > 0 && recent.closed < 30 && t(
        " 完成笔数不足 30，单次涨跌对比例影响较大。",
        " Fewer than 30 exits. A single move can materially affect this rate.",
      )}</p>
    {!recent.closed && all.last_exit && <p className="text-xs leading-5">
      {t("最近一次完成退出", "Last completed exit")} · {all.last_exit}
      {all.last_signal && <>{" · "}{t("最近观察", "Last signal")} {all.last_signal}</>}
    </p>}
    {recent.paths > 0 && <dl className="grid grid-cols-2 gap-x-3 gap-y-2 py-1 md:grid-cols-4">
      <Count label={t("盘中触价", "Intraday touch")} hits={recent.touched} total={recent.paths} />
      <Count label={t("收盘确认", "Confirmed close")} hits={recent.confirmed} total={recent.paths} />
      <Count label={t("扣费后盈利", "Profitable after costs")} hits={recent.wins} total={recent.closed} />
      <Count label={t("净收益达标", "Net target met")} hits={recent.met} total={recent.closed} />
    </dl>}
    {recent.paths > 0 && <p className="text-xs leading-5 text-muted-foreground">{t(
      "触价、确认看路径完整的记录。盈利、达标只看能与持有到期对照的退出。",
      "Touches and confirmations use complete paths. Wins and net targets use exits paired with the hold control. ",
    )}{whole ? t("净收益按每笔全部预算计算。", "Returns use each trade’s full budget. ")
      : t("净收益按含费投入计算。", "Returns use entry outlay including costs. ")}{recent.confirmed_closed > 0 && t(
      "收盘确认且完成退出的 " + recent.confirmed_closed + " 笔里，" + recent.confirmed_met + " 笔扣费后达标。",
      "Of " + recent.confirmed_closed + " confirmed exits, " + recent.confirmed_met + " met the net goal.",
    )}</p>}
    {recent.closed > 0 && recent.mean_delta != null && <p className="text-xs leading-5">
      {t("对比同次入场后持有到期，平均净收益差", "Mean net difference vs. holding the same entries to maturity")}
      {" "}{recent.mean_delta > 0 ? "+" : ""}{(recent.mean_delta * 100).toFixed(2)} {t("个百分点。提前退出后的现金不计息。", "pp. Cash earns no interest after an early exit.")}
    </p>}
    {all.total > 0 && <PeriodComparison report={{ ...report, all, recent, earlier }} hasBudget={hasBudget} />}
  </section>;
}
