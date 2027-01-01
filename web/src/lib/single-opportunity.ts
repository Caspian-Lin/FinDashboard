import { ApiError, fetchJSON } from "@/lib/api";
import type { RankedPool, Rate } from "@/lib/opportunities";

export type SingleStudy = "carry" | "original";
export const capitalLevels = [5000, 10000, 50000, 100000, 200000];

/** Only a fresh visit uses the same starting balance as the low-frequency study. */
export function openingCapital(params: URLSearchParams) {
  if (params.has("capital")) return Number(params.get("capital"));
  return params.has("study") || params.has("date") ? 5000 : 50000;
}

export function studyFrom(params: URLSearchParams): SingleStudy {
  const study = params.get("study");
  // Date-only links predate the exploratory study and refer to the original holdout.
  return study === "original" || (!study && params.has("date")) ? "original" : "carry";
}

export function studyLink(study: SingleStudy, date: string, watch = false, budget = 5000, review?: URLSearchParams, rankDate = "") {
  const params = new URLSearchParams({ mode: "single", study, date });
  if (watch) params.set("watch", "1");
  if (budget !== 5000) params.set("capital", String(budget));
  for (const key of ["interval", "index"]) {
    const value = review?.get(key);
    if (value && value.length <= 24) params.set(key, value);
  }
  if (watch && rankDate) params.set("rankDate", rankDate);
  return "/research/opportunities?" + params;
}

export interface ReviewWindow {
  anchor: string; end: string; net: number; drawdown: number;
  indices: Record<string, Rate>;
  exposure?: { mean_weight: number; indices: Record<string, Rate> };
  cash: { demand: Rate; treasury: Rate };
  closed: number; won: number; confirmed: number; met: number; met_on_cash?: number;
}

export interface CapitalSummary {
  budget: number; net: number; recent: number; drawdown: number; stress: number;
  signals: number; fees: number; closed: number; met: number; met_on_cash?: number; issues: number;
  execution: {
    bought: number; below_min_commission: number; mean_unspent: Rate; fee_per_turnover: Rate;
    days_with_lot_exclusions: number; excluded_stock_days: number; budget_skips: number;
    fills?: number; minimum_charged?: number; minimum_premium?: number;
  };
}

export interface ComparisonReport {
  version: string; release: string; checksum: string; cash_version: string;
  windows: Record<string, ReviewWindow>;
  capital_options?: CapitalSummary[];
}

interface Performance {
  annualized_return?: Rate;
  annualized_return_calendar?: Rate;
  sharpe_rf0_ddof1?: Rate;
}

export interface EntryReference {
  basis: "if_next_open_equals_close";
  filled: false;
  symbol: string; name?: string; entry: number; qty: number; fees: Rate; target: Rate;
}

export interface SingleStats extends Performance {
  stress_metrics?: Performance;
  name: string; en: string; id: string;
  start: string; end: string;
  signals: number; closed: number; wins: number; skipped: number;
  win_rate: Rate; mean_net: Rate; win_ci: number[] | null;
  total_return: number; max_drawdown: number; ending_equity: number;
  stress_return: number; open: boolean;
  exposure_days?: number; empty_days?: number; fees?: number;
  sessions?: number; target_pct?: number;
  by_year?: Record<string, { wins: number; closed: number; return: number }>;
}

interface PriorCounts {
  closed: number; met: number; profitable: number; last_exit: string | null; worst_net: Rate;
}

export type PriorOutcomes = {
  status: "observed"; day: string; symbol: string; target: number; recent_start: string;
  recent: PriorCounts; same_symbol: PriorCounts;
} | { status: "different_releases" | "outside_ledger" };

export interface Ranking {
  prior?: PriorOutcomes;
  day: string;
  pool: number;
  top: RankedPool["top"];
}

export interface SingleTrade extends Ranking {
  status: string;
  entry_day: string | null; entry: Rate; qty: number;
  attempt_day?: string | null; initial_target?: Rate;
  target: Rate; confirmed: string | null;
  exit_day: string | null; exit_price: Rate; delay: number;
  fees: Rate; profit: Rate; cash_before: number; cash_after: Rate;
  invested?: Rate; net?: Rate;
  extensions?: {
    day: string; pool: number; budget: number; symbol: string; score: number; parts: number[];
    link?: string; close?: number;
  }[];
  distributions?: { day: string; cash: number; shares: number }[];
  sales?: { day: string; shares: number; price: number; charge: number }[];
}

export interface SingleReport {
  comparison?: ComparisonReport;
  version: string;
  verified: boolean;
  historical_passed?: boolean;
  quality?: string;
  paired?: { paired: number; excluded: number; rank_wins: number; code_wins: number; mean_profit_delta: Rate };
  budget: number;
  sessions: number;
  target_pct: number;
  factors: RankedPool["factors"];
  early?: SingleStats;
  selected: SingleStats;
  baseline: SingleStats;
  validation: SingleStats[];
  trades: SingleTrade[];
  equity: { day: string; value: number }[];
  gaps: string[];
  policy: string;
  policy_en: string;
  fee_model?: {
    basis: "fixed_research"; buy_lot: number; commission_rate: number; minimum_commission: number;
    transfer_rate: number; slippage_rate: number; sell_stamp_rate: number; stress_multiplier: number;
  };
  latest: Ranking & {
    holding: string | null;
    position?: { symbol: string; entry_day: string; qty: number; entry: number; target: number };
  };
  watch?: Ranking & { budget: number; reference?: EntryReference };
}

export async function singleReport(study: SingleStudy, budget = 5000) {
  const path = "/research/opportunities/single";
  if (!capitalLevels.includes(budget) || (study === "original" && budget !== 5000)) {
    throw new Error("unsupported_capital");
  }
  const extra = budget === 5000 ? "" : "&budget=" + budget;
  let data: SingleReport;
  try {
    data = await fetchJSON<SingleReport>(study === "carry" ? path + "?study=carry" + extra : path);
  } catch (error) {
    // Older services may reject a study argument, or ignore it and return O.
    if (study !== "carry" || !(error instanceof ApiError) || ![400, 404, 422].includes(error.status)) throw error;
    data = await fetchJSON<SingleReport>(path);
  }
  if (!data?.selected || !["O", "D"].includes(data.selected.id) ||
      (data.budget !== budget && !(data.budget === 5000 && !data.comparison)) ||
      (study === "original" && data.selected.id !== "O") || !data.baseline || !data.latest ||
      ![data.trades, data.equity, data.factors, data.validation, data.gaps].every(Array.isArray)) {
    throw new Error("missing_single_report");
  }
  return data;
}

/** Preserve the server's order. Rounded display scores may tie. */
export function largestLead([first, second]: Ranking["top"]) {
  if (!first || !second || first.parts.length !== second.parts.length) return;
  const differences = first.parts.map((value, i) => value - second.parts[i]);
  const points = Math.max(...differences);
  if (points > 0) return { index: differences.indexOf(points), points };
}

export function decisionAt(report: SingleReport, day: string) {
  const { trades, latest } = report;
  const trade = trades.find(row => row.day === day);
  const previous = trades.filter(row => row.day < day).at(-1);
  const next = trades.find(row => row.day > day);
  // A sale may free funds for a new decision at that day's close.
  const inPosition = previous?.entry_day && previous.entry_day <= day && previous.qty > 0
    && (previous.exit_day ? day < previous.exit_day : previous.status === "open");
  const equity = report.equity.find(point => point.day === day);
  const holding = latest.day === day ? latest.holding : inPosition && equity ? previous.top[0]?.symbol : null;
  const ranking = trade ?? (latest.day === day && latest.top.length > 0 ? latest : null);
  return { ranking, trade, previous, next, equity, holding };
}
