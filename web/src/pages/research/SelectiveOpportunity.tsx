import { useQuery } from "@tanstack/react-query";
import { ErrorState, LoadingState } from "@/components/ui/states";
import { Table } from "@/components/ui/table";
import { fetchJSON } from "@/lib/api";
import { pct } from "@/lib/opportunities";
import type { ComparisonReport } from "@/lib/single-opportunity";
import { useReviewParams } from "@/lib/use-review-params";
import { cn, formatPercent } from "@/lib/utils";
import { OpportunityComparison } from "./OpportunityComparison";
import { useText } from "./opportunity-labels";

interface Segment {
  start: string; end: string; signals: number; completed: number; skipped: number; open: boolean;
  profitable: number; touched: number; confirmed: number; net_20: number;
  net_20_wilson: number[] | null; total_return: number; max_drawdown: number;
}
interface Variant {
  id: string; name: string; sessions: number; comparison: ComparisonReport;
  account: Segment; early: Segment; recent: Segment; double_cost: Segment;
}
interface Report {
  verified: false; version: string; total: number; records: Variant[];
  primary: string; reference: string; budget: number; target_pct: number; end: string; start: string;
}

const names: Record<string, string> = {
  B: "Cyclicals with large-order flow", A: "Large orders and market recovery",
  I: "Large orders and sector strength", L: "Cyclicals and sector leadership", C: "Cyclicals, market and sector strength",
  X: "Cyclicals and broad rebound", Y: "Main-board rebound after steep losses", Z: "Main-board losses and breadth recovery",
  U: "Cyclicals without a flow filter", N: "Similar historical signals", Q: "Value stocks stabilizing after losses",
  D: "Value stabilization and broad selling", H: "Longer hold after stabilization",
  T: "Main-board tech breakout", P: "Pullback on lower volume", E: "Large orders and strong sectors",
  F: "Tech breakout in strong sectors", J: "Low-volume pullback in strong sectors",
  K: "Tech breakout at market turn", R: "Low-volume pullback at market turn",
  B1: "First flow signal after a long gap", B2: "Clustered flow signals", B3: "Persistent net buying of the same stock",
  W1: "Low volatility and dividends after selloff", W2: "Rebound after selloff",
};

function ratio(s: Segment) {
  return s.completed ? s.net_20 + " / " + s.completed : "—";
}

async function getReport() {
  const data = await fetchJSON<Report>("/research/opportunities/selective");
  if (data.version !== "selective_655_v1" || data.verified !== false || data.target_pct !== 20 ||
      data.budget !== 50000 || !Array.isArray(data.records) || !data.records.length ||
      data.total !== data.records.length || !data.records.every(row =>
        row.account && row.early && row.recent && row.double_cost && row.comparison?.windows?.all)) {
    throw new Error("invalid_selective_report");
  }
  return data;
}

export function SelectiveOpportunity() {
  const t = useText();
  const { params, update } = useReviewParams();
  const query = useQuery({ queryKey: ["opportunities", "selective"], queryFn: getReport, retry: false, staleTime: Infinity });
  if (query.isPending) return <LoadingState />;
  if (!query.data) return <ErrorState title={t("低频报告暂不可用", "Low-frequency report unavailable")}
    message={t("请核对服务版本，其他复盘方案仍可使用。", "Check the service version. Other studies remain available.")}
    onRetry={() => void query.refetch()} />;
  const data = query.data;
  const selected = params.get("variant") ?? data.primary;
  const change = (variant: string) => update({ variant }, false);
  const row = data.records.find(r => r.id === selected);
  if (!row) return <ErrorState title={t("找不到这个低频方案", "Unknown low-frequency variant")}
    message={t("恢复原主比较后可重新选择。", "Restore the primary comparison and choose again.")}
    onRetry={() => change(data.primary)} />;
  const label = (v: Variant) => v.id + " · " + t(v.name, names[v.id] ?? v.id);
  const segments: [string, Segment][] = [
    [t("连续账户", "Continuous"), row.account],
    [t("早期", "Early"), row.early],
    [t("近期重算", "Restarted"), row.recent],
    [t("双倍成本", "Double costs"), row.double_cost],
  ];
  return <div className="min-w-0 space-y-4 text-sm tabular-nums">
    <section className="space-y-2 border-y py-3">
      <h2 className="font-semibold">{t("5 万元单持仓 · 净赚至少 20% 的笔数 / 平仓数", "¥50,000 · Trades earning ≥20% net / closed")}</h2>
      <p className="text-xs leading-5 text-warning">{t(
        `截至 ${data.end}，共比较过 ${data.total} 种条件。样本反复使用，没有独立验证。先看原主比较 A 和参照 B，B1 是小样本探索。`,
        `${data.total} variants on reused history through ${data.end}. No independent validation. Compare A to its reference B first. B1 has few trades.`,
      )}</p>
      <Table className="whitespace-nowrap text-right text-xs [&_td]:px-2 [&_th]:p-2 [&_th]:font-medium [&_tr]:border-b"
        aria-label={t("主比较与低频探索", "Primary and exploratory variants")}>
        <thead className="bg-muted"><tr>
          <th className="text-left" scope="col">{t("方案", "Variant")}</th>
          <th scope="col">{t("全期", "All")}</th>
          <th scope="col">{t("早期", "Early")}</th>
          <th scope="col">{t("2024 起", "From 2024")}</th>
          <th scope="col">{t("重算收益", "Restart net")}</th>
        </tr></thead>
        <tbody>{[data.primary, data.reference, "B1"].map(id => {
          const v = data.records.find(item => item.id === id);
          return v && <tr key={id} className={cn(selected === id && "bg-accent")}>
            <th className="text-left" scope="row"><button type="button" className="min-h-11 min-w-9 text-left text-primary underline underline-offset-4"
              aria-label={label(v)} aria-pressed={selected === id} onClick={() => change(id)}>
              <span className="sm:hidden">{id}</span><span className="hidden sm:inline">{label(v)}</span>
            </button></th>
            <td>{ratio(v.account)}</td><td>{ratio(v.early)}</td><td>{ratio(v.recent)}</td><td>{formatPercent(v.recent.total_return)}</td>
          </tr>;
        })}</tbody>
      </Table>
      <label className="flex flex-wrap items-center gap-2 text-xs">
        {t("查看方案", "Inspect variant")}
        <select className="h-11 max-w-full rounded-md border bg-background px-2 text-sm sm:h-9" value={selected} onChange={e => change(e.target.value)}>
          {data.records.map(v => <option key={v.id} value={v.id}>{label(v)}</option>)}
        </select>
        <span>{t(`持有上限 ${row.sessions} 个交易日，收盘跌 8% 触发退出。受限可能延迟。`,
          `Planned limit ${row.sessions} sessions. An 8% loss at close triggers exit. Restrictions can delay the sale.`)}</span>
      </label>
      <p className="text-xs leading-5">{t(
        `全期 ${row.account.signals} 次信号，${row.account.skipped} 次未买入。近期从 ${row.recent.start} 以 5 万元重新起算，与早期不能直接相加。下方同期对照使用未重置的连续账户。`,
        `${row.account.signals} signals, ${row.account.skipped} skipped. The later segment restarted at ¥50,000 on ${row.recent.start}. Do not add the two segments. The comparison below uses the continuous account.`,
      )}</p>
    </section>
    <OpportunityComparison report={row.comparison} target={20} update={update} />
    <section className="space-y-2">
      <h3 className="font-semibold">{label(row)} · {t("从触价到扣费达标", "From intraday touch to net outcome")}</h3>
      <Table className="whitespace-nowrap text-right text-xs [&_td]:p-2 [&_th]:p-2 [&_th]:font-medium [&_tr]:border-b">
        <thead className="bg-muted"><tr>
          {[t("账户", "Account"), t("区间", "Period"), t("盈利", "Profitable"), t("触价", "Touched"), t("确认", "Confirmed"),
            t("净达标 / 平仓", "Met / closed"), t("账户收益", "Net return"), t("最大回撤", "Max DD")].map((h, i) =>
              <th key={h} scope="col" className={cn(!i && "text-left")}>{h}</th>)}
        </tr></thead>
        <tbody>{segments.map(([key, s]) => <tr key={key}>
          <th scope="row" className="text-left">{key}</th><td>{s.start} – {s.end}</td>
          <td>{s.profitable}</td><td>{s.touched}</td><td>{s.confirmed}</td><td>{ratio(s)}</td>
          <td>{formatPercent(s.total_return)}</td><td>{pct(s.max_drawdown)}</td>
        </tr>)}</tbody>
      </Table>
      <p className="text-xs leading-5 text-muted-foreground">{t(
        "一笔最多投入 5 万元，净达标按实际投入含费计算。触价、确认和盈利分别计数，可能重叠。大单数据无法核实历史修订时点或资金身份，行业名单固定在 2019 年末。",
        "Each entry is capped at ¥50,000. Net targets use actual entry cost including fees. Touches, confirmations and profits can overlap. Flow revisions and investor identity are unknown. Sectors use the late-2019 roster.",
      )}</p>
    </section>
  </div>;
}
