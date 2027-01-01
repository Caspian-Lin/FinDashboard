import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Table } from "@/components/ui/table";
import { useT } from "@/i18n";
import { fetchJSON } from "@/lib/api";
import { formatCurrency } from "@/lib/utils";

interface Tier {
  tier: string;
  capital: number;
  feasible: number;
  blocked: number;
  minimum_lot: number;
  resolved_vs_lowest: number;
  additional_vs_lowest: number;
  mean_cash_utilization: number | null;
  mean_estimated_costs: number | null;
  first_blocked: { day: string; example: string | null; unfillable_count: number; minimum_lot: boolean } | null;
}
interface CapitalData {
  schema_version: string;
  run_id: string;
  start: string;
  end: string;
  basis: string;
  averages: string;
  assessed: number;
  decisions: number;
  missing: number;
  inconsistent: number;
  undated_in_run: number;
  provenance: { status: string; result_checksum: string | null };
  tiers: Tier[];
}

interface Props {
  runId: string; start: string; end: string; checksum?: string | null; pickDay: (date: string) => void;
}

function validTier(t: Tier, i: number, report: CapitalData) {
  const low = report.tiers[0];
  const amount = [100000, 200000, 500000][i];
  if (!t || !low || t.capital !== amount || t.tier !== amount / 1000 + "k") return false;
  if (![t.feasible, t.blocked, t.minimum_lot, t.resolved_vs_lowest, t.additional_vs_lowest]
    .every(n => Number.isInteger(n) && n >= 0)) return false;
  if (t.feasible + t.blocked !== report.assessed || t.minimum_lot > t.blocked ||
      t.resolved_vs_lowest > low.blocked || t.additional_vs_lowest > low.feasible ||
      t.feasible !== low.feasible + t.resolved_vs_lowest - t.additional_vs_lowest) return false;
  const date = t.first_blocked?.day;
  if (t.blocked ? (!date || date < report.start || date > report.end) : t.first_blocked !== null) return false;
  if (!t.feasible) return t.mean_cash_utilization === null && t.mean_estimated_costs === null;
  return t.mean_cash_utilization != null && Number.isFinite(t.mean_cash_utilization) &&
    t.mean_cash_utilization >= 0 && t.mean_cash_utilization <= 1.000001 &&
    t.mean_estimated_costs != null && Number.isFinite(t.mean_estimated_costs) && t.mean_estimated_costs >= 0;
}

async function load(props: Props, signal: AbortSignal) {
  const { runId, start, end, checksum } = props;
  const query = new URLSearchParams({ start, end, view: "capital" });
  const data = await fetchJSON<CapitalData>(
    "/research/diagnostics/" + encodeURIComponent(runId) + "/interval?" + query, { signal },
  );
  if (data?.schema_version !== "capital_review_v1" || data.run_id !== runId ||
      data.start !== start || data.end !== end || data.provenance?.status !== "completed" ||
      (checksum && data.provenance.result_checksum !== checksum) ||
      data.basis !== "archived_targets_from_cash" || data.averages !== "feasible_decisions_only" ||
      ![data.assessed, data.decisions, data.missing, data.inconsistent, data.undated_in_run]
        .every(v => Number.isInteger(v) && v >= 0) ||
      data.assessed + data.missing + data.inconsistent !== data.decisions ||
      !Array.isArray(data.tiers) || data.tiers.length !== (data.assessed ? 3 : 0) ||
      !data.tiers.every((tier, i) => validTier(tier, i, data))) {
    throw new Error("capital_review_mismatch");
  }
  return data;
}

export function CapitalReview(props: Props) {
  const { runId, start, end, checksum, pickDay } = props;
  const { tl } = useT();
  const [open, setOpen] = useState(false);
  const query = useQuery({
    queryKey: ["research-runs", "capital", runId, start, end, checksum],
    queryFn: ({ signal }) => load(props, signal),
    enabled: open, retry: false, staleTime: 300_000, refetchOnWindowFocus: false,
  });
  const data = query.data;
  return <details className="min-w-0 border-t text-sm" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer py-2 text-primary">{tl({
      zh: "资金能否买到目标组合 · 10 万、20 万、50 万",
      en: "Can the target be funded? ¥100k, ¥200k and ¥500k",
    })}</summary>
    {open && (query.isError ? <div role="alert" className="flex flex-wrap items-center gap-2">
      {tl({ zh: "当前区间的资金记录无法核对。", en: "Could not verify this interval's sizing records." })}
      <Button variant="outline" size="sm" onClick={() => void query.refetch()}>
        {tl({ zh: "重试资金核对", en: "Retry capital review" })}
      </Button>
    </div> : !data ? <p role="status">{tl({ zh: "正在核对三档资金…", en: "Checking all three balances…" })}</p>
      : <div className="min-w-0 space-y-2 pb-2 text-xs leading-5 tabular-nums">
        <p>{start} – {end} · {tl({
          zh: `可配对 ${data.assessed} / ${data.decisions} 次决策，缺记录 ${data.missing} 次，证据不一致 ${data.inconsistent} 次。`,
          en: `${data.assessed} of ${data.decisions} decisions matched. Missing ${data.missing}, inconsistent ${data.inconsistent}.`,
        })}</p>
        {data.undated_in_run > 0 && <p className="text-warning">{tl({
          zh: `全程另有 ${data.undated_in_run} 次决策缺有效日期，无法归入区间。`,
          en: `${data.undated_in_run} undated decisions in the run cannot be assigned to a period.`,
        })}</p>}
        {!data.assessed ? <p className="text-muted-foreground">{tl({
          zh: "没有三档输入一致的可比记录，无法判断资金是否足够。",
          en: "No matched observations for all three balances. Funding adequacy is unknown.",
        })}</p> : <>
          <Table className="whitespace-nowrap text-right text-xs [&_td]:px-2 [&_td]:py-1 [&_th]:p-2 [&_tr]:border-b"
            aria-label={tl({ zh: "同一目标的三档资金可行性", en: "Capital feasibility for identical targets" })}>
            <thead className="bg-muted"><tr>
              <th scope="col" className="text-left">{tl({ zh: "本金", en: "Capital" })}</th>
              <th scope="col">{tl({ zh: "可执行", en: "Feasible" })}</th>
              <th scope="col">{tl({ zh: "受阻", en: "Blocked" })}</th>
              <th scope="col">{tl({ zh: "含整手限制", en: "Min. lot flagged" })}</th>
              <th scope="col">{tl({ zh: "解除 / 新增", en: "Resolved / new" })}</th>
              <th scope="col">{tl({ zh: "平均资金利用率", en: "Avg. utilization" })}</th>
              <th scope="col">{tl({ zh: "平均预计费用", en: "Avg. est. costs" })}</th>
              <th scope="col">{tl({ zh: "首次受阻", en: "First blocked" })}</th>
            </tr></thead>
            <tbody>{data.tiers.map((tier, i) => {
              const failure = tier.first_blocked;
              return <tr key={tier.tier}>
                <th scope="row" className="text-left">¥{formatCurrency(tier.capital, 0)}</th>
                <td>{tier.feasible} / {data.assessed}</td><td>{tier.blocked}</td><td>{tier.minimum_lot}</td>
                <td>{i ? tier.resolved_vs_lowest + " / " + tier.additional_vs_lowest : "—"}</td>
                <td>{tier.mean_cash_utilization == null ? "—" : (tier.mean_cash_utilization * 100).toFixed(2) + "%"}</td>
                <td>{tier.mean_estimated_costs == null ? "—" : "¥" + formatCurrency(tier.mean_estimated_costs)}</td>
                <td>{failure ? <button type="button" className="min-h-10 text-primary underline underline-offset-4"
                  onClick={() => pickDay(failure.day)}>
                  {failure.day}{failure.example ? " · " + failure.example : ""}
                </button> : "—"}</td>
              </tr>;
            })}</tbody>
          </Table>
          <p>{tl({
            zh: "解除和新增均与 10 万元档逐次比较。受阻还可能来自成交容量、可交易状态等限制。点日期核对原决策。",
            en: "Resolved and new blocks are relative to ¥100k for each decision. Trading status or volume can also block sizing. Select a date to review the original decision.",
          })}</p>
          <p className="text-muted-foreground">{tl({
            zh: "各档按同一目标从现金起步试算，均值只统计可执行的决策。原账户已有持仓与费用可能不同。这里不表示实际成交或收益。",
            en: "Each balance starts in cash against the same target. Averages use feasible cases only. Actual holdings and costs can differ. These checks do not measure fills or returns.",
          })}</p>
        </>}
      </div>)}
  </details>;
}
