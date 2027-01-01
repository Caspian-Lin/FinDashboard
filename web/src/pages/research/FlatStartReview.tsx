import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Table } from "@/components/ui/table";
import { pct, price } from "@/lib/opportunities";
import { flatTrades, type FlatStart, type FlatStarts, type ReviewWindow } from "@/lib/single-opportunity";
import { cn, formatCurrency, formatPercent } from "@/lib/utils";
import { useText, useTradeStatus } from "./opportunity-labels";

const tableStyle = "whitespace-nowrap text-right text-xs [&_td]:px-2 [&_td]:py-2 [&_th]:px-2 [&_th]:py-2 [&_th]:font-medium [&_tr]:border-b";

export function StartChoice({ budget, continuous, fresh, flat, select }: {
  budget: number; continuous: ReviewWindow; fresh: FlatStart; flat: boolean; select: (flat: boolean) => void;
}) {
  const t = useText();
  const below = continuous.cash.treasury != null && fresh.net < continuous.cash.treasury;
  const option = "flex min-w-0 flex-wrap items-baseline justify-between gap-x-2 border-l-2 border-transparent px-3 py-2 text-left hover:bg-muted aria-pressed:border-primary aria-pressed:bg-accent";
  return <div role="group" aria-label={t("账户起点", "Account starting point")}
    className="grid gap-x-2 gap-y-1 sm:grid-cols-2">
    <button type="button" className={option} aria-pressed={!flat} onClick={() => select(false)}>
      <span className="font-medium">{t("连续账户", "Continuous account")}</span>
      <strong>{formatPercent(continuous.net)}</strong>
      <span className="w-full text-xs leading-5">
        {t("期初市值", "Opening equity")} ¥{formatCurrency(fresh.continuous_opening)}
        {" · "}{fresh.continuous_holding
          ? t("已持有 ", "Holding ") + fresh.continuous_holding : t("无持仓", "No position")}
      </span>
    </button>
    <button type="button" className={option} aria-pressed={flat} onClick={() => select(true)}>
      <span className="font-medium">{t("区间初空仓", "Start in cash")}</span>
      <strong>{formatPercent(fresh.net)}</strong>
      <span className="w-full text-xs leading-5">
        {t("本金", "Cash")} ¥{formatCurrency(budget, 0)}
        {below && <span className="font-medium text-warning"> · {t("低于同期国债估算", "Below the govt. proxy")}</span>}
      </span>
    </button>
  </div>;
}

export function StartCosts({ budget, fresh }: { budget: number; fresh: FlatStart }) {
  const t = useText();
  return <details>
    <summary className="cursor-pointer py-1 text-primary">
      {t("从区间首日空仓开始 · 五档本金与同等市值对照", "Cash starts at the same close · five balances and equal equity")}
    </summary>
    <div className="space-y-1 py-2 text-xs leading-5">
      <p>{t("区间首日只观察，最早下一交易日买入。新账户沿用相同规则和费用。",
        "The first close is for selection. Earliest entry is the next session, using the same rules and costs.")}</p>
      <p>{t("按连续账户期初市值", "Starting with the continuous account’s opening equity of")} ¥{formatCurrency(fresh.continuous_opening)}
        {t(" 全部作为现金另起，净收益 ", " entirely in cash, net return ")}
        <strong>{formatPercent(fresh.equal_opening.net)}</strong>
        {" · "}{t("最大回撤", "Max drawdown")} {pct(fresh.equal_opening.drawdown)}
        {" · "}{t("投入达标 / 平仓", "Met on invested / closed")} {fresh.equal_opening.closed ? fresh.equal_opening.met + " / " + fresh.equal_opening.closed : "—"}</p>
      <p className="text-muted-foreground">{t(
        "同等市值是假设拥有等额现金，未模拟卖出现有持仓。持股起点、整手和进出日期均可能改变后续选股。",
        "Equal equity assumes cash on hand, without a sale. Prior positions, lot rounding and trading dates can change later selections.",
      )}</p>
    </div>
    <Table className={tableStyle} aria-label={t("区间首日五档现金起步", "Five cash starts in this interval")}>
      <thead className="bg-muted"><tr>
        <th scope="col" className="text-left">{t("起始现金", "Cash")}</th>
        <th scope="col">{t("净收益", "Net")}</th><th scope="col">{t("回撤", "Drawdown")}</th>
        <th scope="col">{t("按投入达标", "Met on invested")}</th>
        <th scope="col">{t("按买前现金达标", "Met on cash")}</th>
        <th scope="col">{t("费用", "Costs")}</th>
      </tr></thead>
      <tbody>{fresh.capital_options.map(o => <tr key={o.budget} className={cn(o.budget === budget && "bg-accent")}>
        <th scope="row" className="text-left">¥{formatCurrency(o.budget, 0)}</th>
        <td>{formatPercent(o.net)}</td><td>{pct(o.drawdown)}</td>
        <td>{o.closed ? o.met + " / " + o.closed : "—"}</td>
        <td>{o.closed ? o.met_on_cash + " / " + o.closed : "—"}</td>
        <td>¥{formatCurrency(o.fees)}</td>
      </tr>)}</tbody>
    </Table>
    <p className="pt-2 text-xs leading-5">{t("所选本金期末资产", "Ending equity at selected balance")} ¥{formatCurrency(fresh.ending_equity)}
      {" · "}{t("最低佣金触发 / 成交", "Minimum fees / fills")} {fresh.minimum_charged} / {fresh.fills}
      {" · "}{t("平均买入余款", "Average cash left")} {pct(fresh.mean_unspent)}
      {" · "}{t("未能买入", "Skipped")} {fresh.skipped} </p>
  </details>;
}

export function FlatTradeList({ starts, interval }: { starts: FlatStarts; interval: string }) {
  const t = useText();
  const status = useTradeStatus();
  const [expanded, setExpanded] = useState(false);
  const data = useQuery({
    queryKey: ["opportunities", "flat", starts.starts_sha256, starts.budget, interval],
    queryFn: ({ signal }) => flatTrades(starts, interval, signal), enabled: expanded,
    retry: false, staleTime: Infinity,
  });
  return <details onToggle={event => setExpanded(event.currentTarget.open)}>
    <summary className="cursor-pointer py-1 text-primary">
      {t("核对空仓起步的选股与成交", "Review cash-start selections and fills")}
    </summary>
    {expanded && (data.isError ? <div role="alert">
      {t("区间记录无法核对。", "Could not verify records for this interval.")}
      <button type="button" className="min-h-10 px-2 text-primary underline" onClick={() => void data.refetch()}>
        {t("重试", "Retry")}
      </button>
    </div> : data.isPending ? <p role="status">{t("正在读取记录…", "Loading records…")}</p>
      : !data.data.length ? <p>{t("该区间没有选股记录。", "No selection in this period.")}</p>
      : <Table className={tableStyle} aria-label={t("空仓起步交易记录", "Cash-start transactions")}>
        <thead className="bg-muted"><tr>
          <th scope="col" className="text-left">{t("选股日", "Selection")}</th>
          <th scope="col">{t("股票", "Stock")}</th><th scope="col">{t("状态", "Status")}</th>
          <th scope="col">{t("入场日 / 价格", "Entry / price")}</th>
          <th scope="col">{t("股数", "Shares")}</th><th scope="col">{t("收盘确认", "Confirmed")}</th>
          <th scope="col">{t("退出日 / 末次卖价", "Exit / last sale")}</th>
          <th scope="col">{t("费用", "Costs")}</th><th scope="col">{t("净盈亏", "Net P&L")}</th>
          <th scope="col">{t("按投入", "On invested")}</th><th scope="col">{t("按买前现金", "On cash")}</th>
        </tr></thead>
        <tbody>{data.data.map(r => <tr key={r.day}>
          <th scope="row" className="text-left">{r.day}</th><td>{r.symbol}</td><td>{status(r.status)}</td>
          <td>{r.entry_day ? r.entry_day + " / " + price(r.entry) : "—"}</td><td>{r.qty || "—"}</td>
          <td>{r.confirmed ?? "—"}</td><td>{r.exit_day ? r.exit_day + " / " + price(r.exit_price) : "—"}</td>
          <td>{formatCurrency(r.fees)}</td><td>{formatCurrency(r.profit)}</td><td>{formatPercent(r.net)}</td>
          <td>{formatPercent(r.profit != null && r.cash_before > 0 ? r.profit / r.cash_before : null)}</td>
        </tr>)}</tbody>
      </Table>)}
  </details>;
}
