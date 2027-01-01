import { Link, useSearchParams } from "react-router-dom";
import { Table } from "@/components/ui/table";
import { dataHref } from "@/lib/data-links";
import { pct, type Rate } from "@/lib/opportunities";
import type { CapitalSummary, ComparisonReport, ReviewWindow, SingleTrade } from "@/lib/single-opportunity";
import { cn, formatCurrency, formatPercent } from "@/lib/utils";
import { useOpportunityReturn } from "@/lib/use-review-params";
import { FlatTradeList, StartChoice, StartCosts } from "./FlatStartReview";
import { useText } from "./opportunity-labels";

const selectStyle = "min-h-11 max-w-full rounded-md border bg-background px-2 text-sm sm:min-h-9";
const tableStyle = "whitespace-nowrap text-right text-xs [&_td]:px-2 [&_td]:py-2 [&_th]:px-2 [&_th]:py-2 [&_th]:font-medium [&_tr]:border-b";
const indexCodes = ["000300.SH", "000905.SH", "000852.SH", "000001.SH"];

function difference(net: number, other?: Rate) {
  if (other == null) return "—";
  const delta = (net - other) * 100;
  return (delta > 0 ? "+" : "") + delta.toFixed(2);
}

function outcome(row: ReviewWindow, cash = false) {
  const count = cash ? row.met_on_cash : row.met;
  return row.closed && count != null ? count + " / " + row.closed : "—";
}

export function CapitalComparison({ options, current, choose }: {
  options: CapitalSummary[]; current: number; choose: (value: number) => void;
}) {
  const t = useText();
  const selected = options.find(o => o.budget === current);
  if (!selected) return null;
  const { execution: e } = selected;
  return <section className="space-y-1 border-y py-2" aria-label={t("本金与执行", "Capital and execution")}>
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <label className="flex items-center gap-2 text-sm font-medium">
        {t("初始资金", "Starting balance")}
        <select value={current} className={selectStyle} onChange={event => choose(Number(event.target.value))}>
          {options.map(({ budget }) => <option key={budget} value={budget}>¥{formatCurrency(budget, 0)}</option>)}
        </select>
      </label>
      <span className="text-xs">{t("买入触发最低佣金", "Minimum commission on buys")} {e.below_min_commission} / {e.bought}
        {" · "}{t("买入后平均现金余量", "Avg. cash left after entry")} {pct(e.mean_unspent)}</span>
    </div>
    <details>
      <summary className="cursor-pointer py-1 text-sm font-medium text-primary">
        {t("比较五档本金的成本和表现", "Compare costs and returns at five starting balances")}
      </summary>
      {e.minimum_premium != null && <p className="mb-2 text-xs leading-5">{t(
        `本档 ${e.fills} 次买卖中，${e.minimum_charged} 次按最低 5 元计佣金。按相同成交额、未取整费用估算，比单纯按万三多付 ¥${formatCurrency(e.minimum_premium)}。这是费用差额，未计入复利影响。`,
        `The ¥5 minimum applied to ${e.minimum_charged} of ${e.fills} fills. Before rounding, this added ¥${formatCurrency(e.minimum_premium)} over 0.03% of the same trades. Compounding effects are excluded.`,
      )}</p>}
      <Table className={tableStyle} aria-label={t("五档起始资金比较", "Five starting balances")}>
        <thead className="bg-muted"><tr>
          <th scope="col" className="text-left">{t("初始资金", "Start")}</th>
          <th scope="col">{t("近 12 个月", "Last 12m")}</th>
          <th scope="col">{t("累计净收益", "Net return")}</th>
          <th scope="col">{t("最大回撤", "Drawdown")}</th>
          <th scope="col">{t("按投入达标", "Met on invested")}</th>
          <th scope="col">{t("按全部现金达标", "Met on cash")}</th>
          <th scope="col">{t("双倍成本收益", "2× cost return")}</th>
          <th scope="col">{t("最低佣金 / 买入", "Min. fee / buys")}</th>
          <th scope="col">{t("平均现金余量", "Cash left")}</th>
          <th scope="col">{t("成本 / 成交额", "Cost / turnover")}</th>
          <th scope="col">{t("一手受限日", "Lot exclusions")}</th>
        </tr></thead>
        <tbody>{options.map(({ budget, net, recent, stress, drawdown, met, closed, met_on_cash, signals, issues, execution: x }) =>
          <tr key={budget} className={cn(budget === current && "bg-accent font-semibold")}>
            <th scope="row" className="text-left"><button className="min-h-9 text-primary underline underline-offset-4"
              type="button" aria-pressed={budget === current} onClick={() => choose(budget)}>¥{formatCurrency(budget, 0)}</button>
              {issues > 0 && t(" 有缺口", " Gaps")}</th>
            <td>{formatPercent(recent)}</td><td>{formatPercent(net)}</td><td>{pct(drawdown)}</td>
            <td>{closed ? met + " / " + closed : "—"}</td>
            <td>{closed && met_on_cash != null ? met_on_cash + " / " + closed : "—"}</td>
            <td>{formatPercent(stress)}</td>
            <td>{x.below_min_commission} / {x.bought}</td><td>{pct(x.mean_unspent)}</td>
            <td>{x.fee_per_turnover == null ? "—" : (x.fee_per_turnover * 100).toFixed(3) + "%"}</td>
            <td>{x.days_with_lot_exclusions} / {signals}</td>
          </tr>)}</tbody>
      </Table>
      <p className="py-2 text-xs leading-5 text-muted-foreground">{t(
        `在本档 ${selected.signals} 个选股日中，${e.excluded_stock_days} 个股票日因买不起一手被排除，次日开盘资金不足 ${e.budget_skips} 次。各档独立筛选、买整手、滚动可用现金。两列达标数均以平仓笔数为分母，分别按含费投入和买入前全部现金计算单笔净收益。余量取每次买入后剩余现金占买入前现金的平均比例。成交额含买卖两边，成本含滑点。除近 12 个月外均为全期。未模拟大额成交冲击。`,
        `On ${selected.signals} selection days, ${e.excluded_stock_days} stock-days were excluded by the lot minimum. ${e.budget_skips} skips for insufficient cash at the open. Each balance reruns selection, lots and cash. Targets count closed trades using either entry outlay with fees or all cash before each buy. Cash left is the mean fraction of pre-entry cash unspent. Turnover covers both sides. Costs include slippage. Full history except the 12m column. Market impact is not modeled.`,
      )}</p>
    </details>
  </section>;
}

function ReferenceBars({ row, index, label }: { row: ReviewWindow; index: string; label: string }) {
  const t = useText();
  const rows: [string, Rate, string][] = [
    [t("账户净收益", "Account net"), row.net, "bg-chart-1"],
    [label, row.indices[index], "bg-chart-4"],
    [t("同仓位指数", "At stock weight"), row.exposure?.indices[index] ?? null, "bg-chart-2"],
    [t("3 月期国债估算", "3m govt. proxy"), row.cash.treasury, "bg-chart-3"],
    [t("活期估算", "Demand proxy"), row.cash.demand, "bg-muted-foreground"],
  ];
  const values = rows.map(([, v]) => v ?? 0);
  const low = Math.min(0, ...values);
  const range = Math.max(0.0001, Math.max(0, ...values) - low);
  const zero = 100 * -low / range;
  return <div className="space-y-1.5 text-xs sm:text-sm">
    <div className="flex justify-end gap-2 text-xs text-muted-foreground">
      <span className="w-16 text-right">{t("区间收益", "Return")}</span>
      <span className="w-24 text-right">{t("账户差值 (百分点)", "Net less ref. (pp)")}</span>
    </div>
    {rows.map(([name, value, color], i) => <div key={name} className="flex items-center gap-2">
      <span className="w-24 shrink-0 leading-5 sm:w-28">{name}</span>
      <div aria-hidden className="relative hidden h-2.5 flex-1 bg-muted min-[430px]:block">
        <div className="absolute -inset-y-1 w-px bg-foreground/50" style={{ left: zero + "%" }} />
        {value != null && <div className={cn("absolute inset-y-0", color)} style={{
          left: (zero + Math.min(0, value) / range * 100) + "%", width: (Math.abs(value) / range * 100) + "%",
        }} />}
      </div>
      <span className={cn("ml-auto w-16 text-right", i === 0 && "font-semibold")}>{formatPercent(value)}</span>
      <span className={cn("w-24 text-right font-medium", i && value != null && row.net < value && "text-warning")}>
        {i ? difference(row.net, value) : "—"}
      </span>
    </div>)}
  </div>;
}

function RollingYear({ rows, index, label, selected, choose }: {
  rows: [string, ReviewWindow][]; index: string; label: string; selected: string; choose: (id: string) => void;
}) {
  const t = useText();
  const comparable = rows.filter(([, w]) => w.indices[index] != null);
  if (!comparable.length) return null;
  const deltas = rows.map(([, w]) => {
    const market = w.indices[index];
    return market == null ? null : w.net - market;
  });
  const magnitude = Math.max(0.0001, ...deltas.map(d => Math.abs(d ?? 0)));
  const ahead = deltas.filter(d => d != null && d > 0).length;
  const bonds = rows.filter(([, w]) => w.cash.treasury != null);
  const aboveBonds = bonds.filter(([, w]) => w.net > (w.cash.treasury ?? Infinity)).length;
  return <details className="group" open={selected.startsWith("rolling_") || undefined}>
    <summary className="cursor-pointer py-1 text-primary">{t(
      `逐月看过去一年 · ${comparable.length} 个窗口中，${ahead} 个跑赢${label}`,
      `Trailing year by month · ahead of ${label} in ${ahead} of ${comparable.length} windows`,
    )}</summary>
    <div className="space-y-2 pt-1">
      <p className="text-xs leading-5">{t(
        `每月最后一个可见收盘日回看 12 个月。柱高表示账户净收益减${label}（百分点），点击月份核对该区间。相邻窗口重叠，不能当作胜率。`,
        `At each month's last available close, compare the prior 12 months. Bars show account return minus ${label} in percentage points. Choose a month to inspect it. Overlapping windows do not estimate win probability.`,
      )}</p>
      <div className="flex gap-px" role="group" aria-label={t("滚动年度收益差", "Rolling 12-month return gaps")}>
        {rows.map(([id, w], i) => {
          const delta = deltas[i];
          const gap = difference(w.net, w.indices[index]);
          const month = w.end.slice(0, 7);
          const info = month + " · " + gap + t(" 个百分点", " pp");
          return <button type="button" key={id} title={info} aria-label={info}
            aria-pressed={id === selected || (selected === "12m" && i === rows.length - 1)}
            className="min-w-0 flex-1 rounded-sm py-1 text-[11px] hover:bg-muted aria-pressed:bg-accent aria-pressed:font-semibold sm:text-xs"
            onClick={() => choose(id)}>
            <span className="hidden md:block">{gap}</span>
            <span aria-hidden className="relative block h-24">
              <span className="absolute inset-x-0 top-1/2 h-px bg-muted-foreground/50" />
              {delta != null && <span className={cn("absolute inset-x-[20%]", delta >= 0 ? "bottom-1/2 bg-chart-1" : "top-1/2 bg-chart-4")}
                style={{ height: Math.abs(delta) / magnitude * 48 + "%" }} />}
            </span>
            <span className="hidden sm:inline">{month.slice(2, 5)}</span>{month.slice(5)}
          </button>;
        })}
      </div>
      <p className="text-xs leading-5 text-muted-foreground">{rows[0][1].end} – {rows[rows.length - 1][1].end}
        {bonds.length > 0 && t(` · 其中 ${aboveBonds} / ${bonds.length} 个窗口高于同期短期国债估算。`, ` · Above the short-term government proxy in ${aboveBonds} / ${bonds.length} windows.`)}</p>
    </div>
  </details>;
}

export function OpportunityComparison({ report, target, trades, review, update }: {
  report: ComparisonReport; target: number; trades?: SingleTrade[]; review?: (day: string) => void;
  update: (changes: Record<string, string>) => void;
}) {
  const t = useText();
  const [params] = useSearchParams();
  const origin = useOpportunityReturn();
  const index = indexCodes.find(code => code === params.get("index")) ?? indexCodes[0];
  function change(name: "index" | "interval", value: string) {
    update({ [name]: value });
  }
  const starts = report.flat_start;
  const flat = starts != null && params.get("basis") === "flat";
  const windows: Record<string, ReviewWindow> = flat
    ? Object.fromEntries(Object.entries(report.windows).map(([key, w]) => [key, { ...w, ...starts.windows[key] }]))
    : report.windows;
  const labels = [t("沪深 300", "CSI 300"), t("中证 500", "CSI 500"), t("中证 1000", "CSI 1000"), t("上证指数", "SSE Composite")];
  const label = labels[indexCodes.indexOf(index)];
  const years = Object.keys(windows).filter(k => /^\d{4}$/.test(k)).sort().reverse();
  const rolling = Object.entries(windows).filter(([k]) => /^rolling_\d{4}-\d{2}$/.test(k))
    .sort(([a], [b]) => a.localeCompare(b));
  const intervals = [
    ["12m", t("近 12 个月", "Last 12 months")], ["prior_12m", t("此前 12 个月", "Prior 12 months")],
    ["6m", t("近 6 个月", "Last 6 months")], ["3m", t("近 3 个月", "Last 3 months")],
    ["all", t("全部样本", "Full period")], ...years.map(year => [year, year]),
    ...rolling.map(([k, w]) => [k, w.end.slice(0, 7) + t(" 往前一年", " trailing year")]),
  ];
  const key = intervals.find(([id]) => id === params.get("interval"))?.[0] ?? "12m";
  const row = windows[key];
  if (!row) return <p role="status">{t("区间数据缺失，无法比较。", "Period unavailable for comparison.")}</p>;
  const fresh = starts?.windows[key];
  const adjusted = row.exposure?.indices[index];
  const indexReturn = row.indices[index];
  const reverses = adjusted != null && indexReturn != null && row.net > indexReturn && row.net < adjusted;
  const closed = flat ? undefined : trades?.filter(r => r.status === "closed" && r.exit_day && r.exit_day > row.anchor && r.exit_day <= row.end).reverse();
  const previous = windows.prior_12m;
  const note = row.net < 0 && row.indices[index] != null && row.net > row.indices[index]
    ? t("虽跑赢指数，账户仍亏损。", "Ahead of the index, but the account lost money.")
    : row.cash.treasury != null && row.net < row.cash.treasury
    ? t("净收益低于短期国债利率估算。", "Net return trails the short-term government yield proxy.")
    : null;
  return <section className="min-w-0 space-y-3 border-b pb-3 text-sm tabular-nums" aria-label={t("同期有效性复核", "Same-period review")}>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div>
        <h3 className="font-semibold">{t("同期表现", "Same-period returns")}</h3>
        <p className="text-xs leading-5 text-muted-foreground">
          {t("近期以冻结末日为准", "Recent periods end at the frozen cutoff")} · {windows.all?.end ?? row.end}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <select aria-label={t("比较区间", "Comparison period")} className={selectStyle} value={key} onChange={e => change("interval", e.target.value)}>
          {intervals.map(([id, text]) => windows[id] && <option key={id} value={id}>{text}</option>)}
        </select>
        <select aria-label={t("对照指数", "Comparison index")} className={selectStyle} value={index} onChange={e => change("index", e.target.value)}>
          {indexCodes.map((code, i) => <option key={code} value={code}>{labels[i]}</option>)}
        </select>
      </div>
    </div>
    {params.has("interval") && params.get("interval") !== key && <p role="status" className="text-xs text-warning">
      {t("该方案没有所选区间的记录，当前显示近 12 个月。", "This study lacks the selected period. Showing the last 12 months.")}
    </p>}
    {starts && fresh && <StartChoice budget={starts.budget} continuous={report.windows[key]}
      fresh={fresh} flat={flat} select={value => update({ basis: value ? "flat" : "continuous" })} />}
    {flat && fresh && <p className="text-xs leading-5">
      {t("每段独立投入，不继承此前的持仓或盈利，各段收益不能串联。", "Each period starts independently with cash and no prior gains or positions. Do not chain the returns.")}
      {fresh.first_entry && <span className="inline-block"> {t("首次买入", "First buy")} {fresh.first_entry} · {fresh.first_symbol}</span>}
      {fresh.open && <span className="inline-block"> · {t("期末持股计入资产，未计入平仓", "Open holding in equity, excluded from closed trades")}</span>}
    </p>}
    <div className="grid min-w-0 gap-x-8 gap-y-2 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
      <ReferenceBars row={row} index={index} label={label} />
      <div className="space-y-1 border-l-2 pl-3 text-xs leading-5" aria-live="polite">
        <div className="flex flex-wrap gap-x-3 font-medium">
          <span>{row.anchor} – {row.end}</span>
          <span>{t("最大回撤", "Max drawdown")} {pct(row.drawdown)}</span>
        </div>
        <p>{t(`平仓 ${row.closed} 笔，盈利 ${row.won} 笔，收盘确认 ${row.confirmed} 笔。`, `${row.closed} closed, ${row.won} profitable, ${row.confirmed} confirmed at close. `)}
          {row.exposure && <span className="inline-block">{t("平均股票仓位", "Avg. stock weight")} {pct(row.exposure.mean_weight)}</span>}</p>
        <p className="flex flex-wrap gap-x-2">
          <strong>{t(`投入净赚 ≥${target}%`, `Net ≥${target}% on invested`)} {outcome(row)}</strong>
          {row.met_on_cash != null && <span>{t("按买前全部现金", "On pre-entry cash")} {outcome(row, true)}</span>}
        </p>
        {key === "12m" && previous && <p>{t("此前 12 个月", "Prior 12 months")} · {t("净收益", "Net")} {formatPercent(previous.net)}
          {" · "}{label} {formatPercent(previous.indices[index])} · {t("达标", "Met")} {outcome(previous)}</p>}
        {note && <p className="font-medium text-warning">{note}</p>}
        {reverses && <p className="font-medium text-warning">{t(
          "按同样的股票仓位折算，账户落后于指数。",
          "The account trails the index at the same stock exposure.",
        )}</p>}
        {row.closed < 30 && <p className="text-muted-foreground">{row.closed
          ? t("样本少，单笔结果对达标比例影响较大。", "Small sample. Individual trades can shift the rate.")
          : t("没有平仓，无法估计达标率。", "No closed trades to estimate a rate.")}</p>}
      </div>
    </div>
    {starts && fresh && <StartCosts budget={starts.budget} fresh={fresh} />}
    <RollingYear rows={rolling} index={index} label={label} selected={key} choose={id => change("interval", id)} />
    <details>
      <summary className="cursor-pointer py-1 text-primary">{t("逐年对照与计算口径", "Year-by-year returns and method")}</summary>
      <Table className={tableStyle} aria-label={t("逐年市场与现金对照", "Yearly market and cash comparison")}>
        <thead className="bg-muted"><tr>
          <th scope="col" className="text-left">{t("计价起止日", "Valuation dates")}</th>
          <th scope="col">{t("净收益", "Net")}</th><th scope="col">{label}</th>
          <th scope="col">{t("相差 (百分点)", "Gap (pp)")}</th>
          <th scope="col">{t("平均仓位", "Avg. weight")}</th><th scope="col">{t("同仓位指数", "At stock weight")}</th>
          <th scope="col">{t("国债估算", "Govt. proxy")}</th><th scope="col">{t("活期估算", "Demand proxy")}</th>
          <th scope="col">{t("最大回撤", "Max DD")}</th><th scope="col">{t("按投入达标", "Met on invested")}</th>
          <th scope="col">{t("按全部现金达标", "Met on cash")}</th>
        </tr></thead>
        <tbody>{years.map(year => {
          const w = windows[year];
          return <tr key={year} className={cn(year === key && "bg-accent")}>
            <th scope="row" className="text-left">
              <button type="button" aria-pressed={year === key} className="min-h-9 text-primary underline underline-offset-4" onClick={() => change("interval", year)}>
                {w.anchor} – {w.end}
              </button>
            </th>
            <td>{formatPercent(w.net)}</td><td>{formatPercent(w.indices[index])}</td>
            <td>{difference(w.net, w.indices[index])}</td><td>{pct(w.exposure?.mean_weight)}</td>
            <td>{formatPercent(w.exposure?.indices[index])}</td><td>{formatPercent(w.cash.treasury)}</td>
            <td>{formatPercent(w.cash.demand)}</td><td>{pct(w.drawdown)}</td><td>{outcome(w)}</td><td>{outcome(w, true)}</td>
          </tr>;
        })}</tbody>
      </Table>
      <p className="pt-2 text-xs leading-5 text-muted-foreground">
        {flat ? t("每年在所列起始收盘日以初始本金空仓重算。", "Restart in cash at the listed opening close for each year. ")
          : t("跨年沿用上年末余额与持仓。", "Positions and balances carry over. ")}
        {t(
          "按收盘权益计算，首尾年仅覆盖样本。净达标按退出日归年。价格指数未计现金红利再投资，账户含分红与费用。差值为账户收益减参照。现金不计息时收益为零。活期取中国银行当日挂牌年利率，3 月期国债取财政部上月末最后报价，均按实际天数除以 365 逐日复利。仅估算机会成本，未计入账户或夏普。",
          "Close to close, with partial first and last years. Net targets count at exit. Price indices omit dividend reinvestment. Accounts include dividends and fees. The gap subtracts the reference from account return. Idle cash earns zero. Proxies compound daily on ACT/365 using Bank of China demand rates or the prior month’s last 3-month Ministry of Finance yield. They do not change the account or Sharpe.",
        )}
      </p>
      {row.exposure && <p className="text-xs leading-5 text-muted-foreground">{t(
        "同仓位指数按账户上个收盘日的股票市值占比持有上方所选指数，余额零息，每日复合。应收现金红利不算股票。账户在开盘交易，指数按收盘计价，未扣指数换仓费。差值还会受时点、红利和行业分布影响。",
        "The weighted index uses the prior close’s equity exposure and zero-interest cash, compounded daily. Dividends receivable are cash. The account trades at open while the reference uses closes and excludes rebalancing costs. Timing, dividends and sector mix also affect the difference.",
      )}</p>}
      <p className="break-all text-xs leading-5 text-muted-foreground">
        <Link className="text-primary underline underline-offset-4" state={origin} to={dataHref({ tab: "datasets", dataset: "bars", release: report.release })}>
          {report.release}
        </Link> · {index} · {report.cash_version}
      </p>
    </details>
    {flat && <FlatTradeList starts={starts} interval={key} />}
    {closed && closed.length > 0 && review && <details key={key}>
      <summary className="cursor-pointer py-1 text-primary">{t("核对区间内平仓", "Review trades closed in this period")} · {closed.length}</summary>
      <Table className={tableStyle} aria-label={t("区间平仓逐笔核对", "Trades closed in period")}>
        <thead className="bg-muted"><tr>
          <th scope="col" className="text-left">{t("选股日", "Selection")}</th>
          <th scope="col">{t("股票", "Stock")}</th><th scope="col">{t("收盘确认日", "Confirmed")}</th>
          <th scope="col">{t("退出日", "Exit")}</th><th scope="col">{t("投入净收益", "Net on invested")}</th>
          <th scope="col">{t("全部现金净收益", "Net on cash")}</th>
          <th scope="col">{t("净达标", "Met net target")}</th>
        </tr></thead>
        <tbody>{closed.map(r => <tr key={r.day}>
          <th scope="row" className="text-left"><button type="button" className="min-h-9 text-primary underline underline-offset-4" onClick={() => review(r.day)}>{r.day}</button></th>
          <td>{r.top[0]?.symbol}</td><td>{r.confirmed ?? "—"}</td><td>{r.exit_day}</td><td>{formatPercent(r.net)}</td>
          <td>{formatPercent(r.profit != null && r.cash_before > 0 ? r.profit / r.cash_before : null)}</td>
          <td>{r.net == null ? "—" : r.net < target / 100 ? t("未达", "No") :
            r.profit != null && r.cash_before > 0 && r.profit / r.cash_before < target / 100
              ? t("仅投入", "Invested only") : t("达到", "Yes")}</td>
        </tr>)}</tbody>
      </Table>
    </details>}
  </section>;
}
