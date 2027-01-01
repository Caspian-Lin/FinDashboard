import { type FormEvent, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { useT, type LocalizedText } from "@/i18n";
import { formatPercent } from "@/lib/utils";
import {
  benchmarkName, loadRunPeriods, runReleaseLink, validPeriod,
  type CashBasis, type ComparisonPeriod, type PerformanceView,
} from "@/lib/period-performance";
import type { ResearchRunSummary } from "@/lib/research";
import { CapitalReview } from "./CapitalReview";
import "./period-comparison.css";

const missing: Record<string, LocalizedText> = {
  benchmark_not_configured: { zh: "没有指定冻结基准。", en: "No frozen benchmark configured." },
  benchmark_not_indexed: { zh: "发布索引中缺少可用基准，请到数据页检查覆盖。", en: "Check coverage in Data. No usable benchmark was found in the release index." },
  benchmark_missing: { zh: "没有足够的基准行情。", en: "Insufficient benchmark history." },
  benchmark_unreadable: { zh: "无法读取或验证冻结行情，请检查发布文件。", en: "Check the frozen files. Verification failed." },
  benchmark_calendar_mismatch: { zh: "基准日期与账本不齐，缺少对照的区间留空。", en: "Dates differ. Periods without matching prices are blank." },
  benchmark_release_mismatch: { zh: "无法核对原有行情发布和版本。", en: "The original release and version could not be verified." },
  benchmark_manifest_mismatch: { zh: "无法核对冻结输入。", en: "The frozen inputs could not be verified." },
  benchmark_return_mismatch: { zh: "基准行情与归档总收益不符。", en: "The benchmark differs from the archived return." },
  empty_equity_window: { zh: "区间内没有估值", en: "No valuations in range" },
  equity_calendar_gap: { zh: "估值间隔超过 14 天", en: "Valuation gap over 14 days" },
  insufficient_observations: { zh: "仅一个估值日", en: "Only one valuation" },
  short_history: { zh: "样本未满 12 个月", en: "Less than 12 months of history" },
};

const CASH: Record<CashBasis, LocalizedText> = {
  demand: { zh: "活期存款", en: "Demand deposit" },
  treasury: { zh: "3 个月国债", en: "3-month Treasury" },
  zero: { zh: "零息现金", en: "Idle cash (0%)" },
};

function points(value: number | null) {
  if (value == null || !Number.isFinite(value)) return "—";
  if (Math.abs(value) < 0.00005) return "0.00";
  return (value > 0 ? "+" : "") + (100 * value).toFixed(2);
}

function Gap({ value }: { value: number | null }) {
  return <span className={value == null ? "text-muted-foreground" :
    value < -0.00005 ? "font-semibold text-destructive" : "font-medium"}>{points(value)}</span>;
}

function Periods({
  data, basis, yearsOpen, pickDay, custom,
}: {
  data: PerformanceView;
  basis: CashBasis;
  yearsOpen: boolean;
  custom: boolean;
  pickDay?: (date: string) => void;
}) {
  const { tl } = useT();
  const labels = [
    tl({ zh: "净收益", en: "Net return" }),
    tl({ zh: "基准收益", en: "Benchmark" }),
    tl({ zh: "较基准", en: "vs. benchmark" }),
    tl(CASH[basis]),
    tl({ zh: "较现金", en: "vs. cash" }),
    tl({ zh: "最大回撤", en: "Drawdown" }),
  ];
  const periods: [string, ComparisonPeriod][] = [];
  if (data.trailing_12m.status === "completed") {
    periods.push([tl({ zh: "近 12 个月", en: "Last 12 months" }), data.trailing_12m]);
    if (data.previous_12m.status === "completed") {
      periods.push([tl({ zh: "再前 12 个月", en: "Prior 12 months" }), data.previous_12m]);
    }
  }
  periods.push([custom ? tl({ zh: "选定区间", en: "Selected range" }) : tl({ zh: "全期", en: "Full period" }), data.period]);
  if (yearsOpen) {
    for (const row of data.years.slice().reverse()) {
      periods.push([row.requested_start?.slice(0, 4) ?? "—", row]);
    }
  }
  return <table className="same-period-table w-full text-right text-xs tabular-nums"
    aria-label={tl({ zh: "净收益与同期对照", en: "Same-period returns" })}>
    <thead className="text-muted-foreground"><tr className="border-b">
      <th scope="col" className="text-left font-medium">{tl({ zh: "区间", en: "Period" })}</th>
      {labels.map(label => <th scope="col" key={label} className="font-medium">{label}</th>)}
    </tr></thead>
    <tbody>
      {periods.map(([label, row]) => {
        if (row.status !== "completed") return <tr key={label} className="border-b">
          <th scope="row" className="text-left font-medium">{label}</th>
          <td colSpan={6} className="text-left text-muted-foreground">
            {tl(missing[row.reason] ?? { zh: "缺少可用估值", en: "Missing valuations" })}
          </td>
        </tr>;
        const cash = basis === "zero" ? 0 : row.cash_returns[basis];
        const cells = [
          <strong key="net">{formatPercent(row.net_return)}</strong>,
          formatPercent(row.benchmark_return),
          <Gap key="market" value={row.excess_return} />,
          formatPercent(cash, cash != null && cash > 0 && cash < 0.0001 ? 4 : 2),
          <Gap key="cash" value={cash == null ? null : row.net_return - cash} />,
          formatPercent(-row.max_drawdown),
        ];
        return <tr className="border-b" key={label}>
          <th scope="row" className="text-left font-medium">
            <span className="flex flex-wrap items-baseline gap-x-2">
              {label}
              <span className="font-normal text-muted-foreground">{tl({
                zh: row.observations + " 次估值", en: row.observations + " valuations",
              })}</span>
            </span>
            <span className="mt-0.5 block whitespace-nowrap font-normal text-muted-foreground">
              {row.anchor_date} – {pickDay ? <button type="button" onClick={() => pickDay(row.observed_end)}
                className="text-primary underline underline-offset-2" aria-label={tl({
                  zh: "复盘 " + row.observed_end, en: "Review " + row.observed_end,
                })}>{row.observed_end}</button> : row.observed_end}
            </span>
          </th>
          {cells.map((cell, index) => <td key={labels[index]}>
            <span aria-hidden="true" className="same-period-label text-muted-foreground">{labels[index]}</span>
            {cell}
          </td>)}
        </tr>;
      })}
    </tbody>
  </table>;
}

export function PeriodComparison({ data, pickDay, custom = false }: {
  data: PerformanceView;
  pickDay?: (date: string) => void;
  custom?: boolean;
}) {
  const { tl } = useT();
  const [params, setParams] = useSearchParams();
  const selectedBasis = params.get("cash_basis");
  const basis = selectedBasis === "treasury" || selectedBasis === "zero" ? selectedBasis : "demand";
  const yearsOpen = params.get("annual") === "1";
  function update(key: string, value: string | null) {
    const next = new URLSearchParams(params);
    if (typeof data.run_id === "number") next.set("history", String(data.run_id));
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  }
  const { benchmark, trailing_12m: recent, previous_12m: prior, period } = data;
  const first = recent.status === "completed" ? recent : period;
  const recentCash = recent.status !== "completed" ? null :
    basis === "zero" ? 0 : recent.cash_returns[basis];
  const shortfall = recent.status === "completed" && recentCash != null ? recentCash - recent.net_return : null;
  const lostLead = prior.status === "completed" && recent.status === "completed" &&
    prior.excess_return != null && prior.excess_return > 0.00005 &&
    recent.excess_return != null && recent.excess_return < -0.00005;
  const message = (reason: string) => tl(missing[reason] ?? { zh: "缺少足够的估值记录", en: "Insufficient valuations" });

  return <section aria-label={tl({ zh: "同期表现", en: "Period comparison" })}
    className="same-period-panel min-w-0 space-y-3 rounded-lg border bg-card p-4 text-sm">
    <header className="flex flex-wrap items-start justify-between gap-2">
      <div className="min-w-0 space-y-1">
        <h3 className="font-semibold">{tl({ zh: "同期表现", en: "Period comparison" })}</h3>
        <p className="break-words text-xs text-muted-foreground">
          {tl(benchmarkName(benchmark.source, benchmark.symbol))}
          {first.status === "completed" && tl({
            zh: " · 估值截至 " + first.observed_end,
            en: " · Valued through " + first.observed_end,
          })}
          {benchmark.release_id && typeof data.run_id === "string" && <>
            {" · "}<Link className="text-primary underline" to={runReleaseLink(benchmark.release_id, data.run_id, params.get("topic"))}>
              {tl({ zh: "核查基准发布", en: "Check release" })}
            </Link>
          </>}
        </p>
      </div>
      <label className="inline-flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        {tl({ zh: "现金参照", en: "Cash reference" })}
        <select value={basis} onChange={event => update("cash_basis", event.target.value)}
          className="min-h-11 max-w-full rounded-md border border-input bg-background px-2 text-sm text-foreground sm:min-h-9">
          {Object.entries(CASH).map(([key, value]) => <option key={key} value={key}>{tl(value)}</option>)}
        </select>
      </label>
    </header>
    <div aria-live="polite" className="space-y-1 leading-6 empty:hidden">
      {lostLead && <p className="font-medium">{tl({
        zh: "相对基准，再前 12 个月领先，近 12 个月落后。",
        en: "The strategy beat its benchmark in the prior 12 months and trailed it in the latest 12.",
      })}</p>}
      {!lostLead && recent.status === "completed" && recent.excess_return != null && recent.excess_return < -0.00005 &&
        <p className="font-medium">{tl({
          zh: `近 12 个月落后基准 ${(-recent.excess_return * 100).toFixed(2)} 个百分点。`,
          en: `The strategy trailed its benchmark by ${(-recent.excess_return * 100).toFixed(2)} percentage points in the last 12 months.`,
        })}</p>}
      {shortfall != null && shortfall >= 0.00005 && <p className="font-medium">{tl({
        zh: `近 12 个月净收益低于现金参照（${tl(CASH[basis])}）${(shortfall * 100).toFixed(2)} 个百分点。`,
        en: `Net return trailed the cash reference (${tl(CASH[basis])}) by ${(shortfall * 100).toFixed(2)} percentage points in the last 12 months.`,
      })}</p>}
      {recent.status === "completed" && basis !== "zero" && recent.cash_returns[basis] == null &&
        <p className="text-muted-foreground">{tl({
          zh: "近 12 个月缺少完整利率记录。可以改用零息现金试算。",
          en: "Rates do not cover the last 12 months. Idle cash is available as a 0% scenario.",
        })}</p>}
      {recent.status !== "completed" && <p className="text-muted-foreground">{message(recent.reason)}</p>}
      {benchmark.reason && <p className="text-warning">{message(benchmark.reason)}</p>}
    </div>
    {data.years.length > 1 && <Button variant="outline" size="sm" className="min-h-11 sm:min-h-8"
      aria-expanded={yearsOpen} onClick={() => update("annual", yearsOpen ? null : "1")}>
      {yearsOpen ? tl({ zh: "收起逐年对照", en: "Hide years" }) : tl({
        zh: "逐年对照 · " + data.years.length + " 年", en: "Compare " + data.years.length + " calendar years",
      })}
    </Button>}
    <Periods data={data} basis={basis} yearsOpen={yearsOpen} pickDay={pickDay} custom={custom} />
    <p className="text-xs leading-5 text-muted-foreground">{tl({
      zh: "差额为净收益减去同期参照，单位为百分点。区间从上次估值起算，首尾年份按实际覆盖显示。— 表示缺少证据。",
      en: "Gaps show net return less the reference in percentage points. Each period starts from the prior valuation. Boundary years may be partial. A dash means missing evidence.",
    })}</p>
    <p className="text-xs leading-5 text-muted-foreground">
      {basis === "zero" ? tl({ zh: "零息现金按 0% 试算。", en: "Idle cash assumes 0% growth. " }) :
        tl({
          zh: (basis === "demand" ? "采用中国银行人民币活期挂牌利率。" : "采用财政部 3 个月国债收益率，每月沿用上月末最后报价。") +
            "按实际天数、每年 365 天逐日复利估算机会成本，缺少利率时不外推。",
          en: (basis === "demand" ? "Bank of China RMB demand rates" : "3-month China Treasury yields at the prior month’s last quote") +
            " compound daily on ACT/365. This estimates opportunity cost. Rates are never extrapolated. ",
        })}
      {tl({
        zh: "现金参照不影响账本或夏普。事后分段不能替代样本外验证。",
        en: "Changing cash leaves the ledger and Sharpe unchanged. Retrospective periods do not establish out-of-sample performance.",
      })}
    </p>
  </section>;
}

export function RunPeriodComparison({ detail, pickDay }: {
  detail: ResearchRunSummary;
  pickDay: (date: string) => void;
}) {
  const { tl } = useT();
  const [params, setParams] = useSearchParams();
  const [invalid, setInvalid] = useState(false);
  const curve = detail.result?.equity_curve;
  const first = Array.isArray(curve) ? curve[0]?.trade_date : null;
  const last = Array.isArray(curve) ? curve.at(-1)?.trade_date : null;
  const available = detail.status === "completed" && typeof first === "string" &&
    typeof last === "string" && first < last;
  const start = params.get("period_from") ?? first;
  const end = params.get("period_to") ?? last;
  const valid = available && validPeriod(start, end, first, last);
  const custom = start !== first || end !== last;
  function setWindow(nextStart: string, nextEnd: string) {
    const next = new URLSearchParams(params);
    next.delete("period_from");
    next.delete("period_to");
    if (nextStart !== first || nextEnd !== last) {
      next.set("period_from", nextStart);
      next.set("period_to", nextEnd);
    }
    setInvalid(false);
    setParams(next, { replace: true });
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const from = String(form.get("from"));
    const to = String(form.get("to"));
    if (!validPeriod(from, to, first, last)) return setInvalid(true);
    setWindow(from, to);
  }
  const query = useQuery({
    queryKey: ["research-runs", "performance", detail.run_id, start, end, detail.result_checksum],
    // Share an in-flight, bounded read when a report is remounted. The query key
    // keeps results isolated even if another run is selected before it finishes.
    queryFn: () => loadRunPeriods(detail.run_id, start, end, detail.result_checksum),
    enabled: valid,
    retry: false,
    refetchOnWindowFocus: false,
    staleTime: 300_000,
  });
  if (!available) return <><p className="text-sm text-muted-foreground">{tl({
    zh: "逐年对照需要至少两个归档估值日。", en: "Period comparison requires at least two archived valuations.",
  })}</p>
    {detail.status === "completed" && typeof first === "string" && first === last &&
      <CapitalReview runId={detail.run_id} start={first} end={first} checksum={detail.result_checksum} pickDay={pickDay} />}
  </>;
  return <div className="space-y-2">
    <details className="text-sm" key={detail.run_id}>
      <summary className="cursor-pointer py-2 text-primary">
        {tl({ zh: "复核其他区间", en: "Review a date range" })} · {valid ? start + " – " + end :
          tl({ zh: "日期无效", en: "Invalid range" })}
      </summary>
      <form key={start + end} className="flex flex-wrap items-end gap-3 pb-2" onSubmit={submit} noValidate>
        {(["from", "to"] as const).map(name => <label key={name} className="grid min-w-0 gap-1 text-xs">
          {name === "from" ? tl({ zh: "复核开始日", en: "Review start" }) : tl({ zh: "复核结束日", en: "Review end" })}
          <input type="date" name={name} min={first} max={last} defaultValue={name === "from" ? start : end}
            className="min-h-11 min-w-0 rounded-md border bg-background px-2 text-sm sm:min-h-9" />
        </label>)}
        <Button type="submit" size="sm" className="min-h-11 sm:min-h-9">{tl({ zh: "核对区间", en: "Check range" })}</Button>
        <p className="basis-full text-xs leading-5 text-muted-foreground">
          {tl({
            zh: "只复核已归档账本，包含首日变化。持仓、现金和费用沿用原记录，下方曲线仍显示全期。",
            en: "Review only. The first day’s move is included. Original holdings, cash, costs and full-period charts remain unchanged.",
          })}
        </p>
      </form>
    </details>
    {(invalid || !valid) && <p role="alert" className="text-sm text-destructive">
      {tl({ zh: `请选择 ${first} 至 ${last} 之间的日期，结束日应晚于开始日。`,
        en: `Choose dates from ${first} to ${last}. The end must follow the start.` })}
    </p>}
    {custom && <Button type="button" variant="outline" size="sm" onClick={() => setWindow(first, last)}>
      {tl({ zh: "恢复全期", en: "Restore full period" })}
    </Button>}
    {valid && (query.isError ? <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground" role="alert">
      {tl({ zh: "无法核对同期表现。归档报告仍可查看。", en: "Could not verify this comparison. The archived report remains available." })}
      <Button variant="outline" size="sm" onClick={() => void query.refetch()}>{tl({ zh: "重新核对", en: "Retry comparison" })}</Button>
    </div> : !query.data ? <p className="text-sm text-muted-foreground" role="status">
      {tl({ zh: "正在核对同期表现…", en: "Checking same-period returns…" })}
    </p> : <PeriodComparison data={query.data} pickDay={pickDay} custom={custom} />)}
    {valid && <CapitalReview runId={detail.run_id} start={start} end={end}
      checksum={detail.result_checksum} pickDay={pickDay} />}
  </div>;
}
