import { fetchJSON } from "./api";
import type { LocalizedText } from "@/i18n";

export type CashBasis = "demand" | "treasury" | "zero";

export interface ObservedPeriod {
  status: "completed";
  observed_start: string;
  observed_end: string;
  anchor_date: string;
  observations: number;
  net_return: number;
  benchmark_return: number | null;
  excess_return: number | null;
  max_drawdown: number;
  cash_returns: Record<Exclude<CashBasis, "zero">, number | null>;
}

type MissingPeriod = { status: "unsupported"; reason: string };
export type ComparisonPeriod = (ObservedPeriod | MissingPeriod) & {
  requested_start?: string;
  requested_end?: string;
};

export interface PerformanceView {
  schema_version: "performance_v1";
  run_id: number | string;
  provenance?: { result_checksum: string | null };
  cash_reference: string;
  period: ComparisonPeriod;
  years: ComparisonPeriod[];
  trailing_12m: ComparisonPeriod;
  previous_12m: ComparisonPeriod;
  benchmark: {
    status: "available" | "unavailable" | "partial";
    reason: string | null;
    source: string | null;
    symbol: string | null;
    release_id: string | null;
    observations: number;
  };
}

export type PerformanceResult = PerformanceView | MissingPeriod;

/** Never interpret missing evidence as a zero return, or combine two runs. */
export function matchesPerformance(
  data: PerformanceResult | undefined, runId: string | number, start: string, end: string,
): data is PerformanceView {
  if (!data || typeof data !== "object" || !("schema_version" in data) ||
      data.schema_version !== "performance_v1" || data.run_id !== runId ||
      data.period?.requested_start !== start || data.period?.requested_end !== end ||
      !data.benchmark || !Array.isArray(data.years)) return false;
  const finiteOrNull = (value: unknown) => value === null || Number.isFinite(value);
  return [data.period, data.trailing_12m, data.previous_12m, ...data.years].every(row => {
    if (row?.status === "unsupported") return typeof row.reason === "string";
    if (row?.status !== "completed" || !Number.isFinite(row.net_return) ||
        !Number.isFinite(row.max_drawdown) || !finiteOrNull(row.cash_returns?.demand) ||
        !finiteOrNull(row.cash_returns?.treasury) || !finiteOrNull(row.benchmark_return) ||
        !finiteOrNull(row.excess_return)) return false;
    if (row.benchmark_return === null) return row.excess_return === null;
    return row.excess_return !== null && Math.abs(row.net_return - row.benchmark_return - row.excess_return) < 1e-9;
  });
}

export function benchmarkName(source?: string | null, symbol?: string | null): LocalizedText {
  if (source === "equal_weight_selection_pool") return { zh: "逐期选股池等权", en: "Equal-weight selections" };
  if (source === "equal_weight_static_pool") return { zh: "静态候选池等权", en: "Equal-weight universe" };
  if (source === "first_symbol") return { zh: "首个有行情的标的", en: "First symbol with bars" };
  const code = source?.startsWith("explicit_symbol:") ? source.slice("explicit_symbol:".length) : symbol;
  if (code) return { zh: code + " 买入持有", en: code + " buy & hold" };
  return { zh: "未记录基准来源", en: "Benchmark source not recorded" };
}

export function loadRunPeriods(
  runId: string, start: string, end: string, checksum: string | null | undefined,
) {
  const query = new URLSearchParams({ start, end, view: "performance" });
  return fetchJSON<PerformanceView>(
    "/research/diagnostics/" + encodeURIComponent(runId) + "/interval?" + query,
  ).then((data) => {
    if (!matchesPerformance(data, runId, start, end) ||
        (checksum && data.provenance?.result_checksum !== checksum)) {
      throw new Error("performance_report_mismatch");
    }
    return data;
  });
}

export function validPeriod(start: string, end: string, first: string, last: string) {
  const validDay = (value: string) => {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
    const parsed = new Date(value + "T00:00:00Z");
    return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
  };
  return validDay(start) && validDay(end) && first <= start && start < end && end <= last;
}

export function runReleaseLink(releaseId: string, runId: string, topic: string | null) {
  const params = new URLSearchParams({ release: releaseId, fromRun: runId });
  if (topic?.startsWith("RT-")) params.set("topic", topic);
  return "/data?" + params;
}

/** Keep the dashboard shell stationary when scrolling a nested report. */
export function revealReportSection(target: HTMLElement | null) {
  const pane = target?.closest<HTMLElement>("[data-master-detail]");
  if (pane && target) {
    pane.scrollTop += target.getBoundingClientRect().top - pane.getBoundingClientRect().top - 8;
  } else {
    target?.scrollIntoView?.({ block: "start" });
  }
}
