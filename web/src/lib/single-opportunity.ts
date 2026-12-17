import { ApiError, fetchJSON } from "@/lib/api";
import type { RankedPool, Rate } from "@/lib/opportunities";

export type SingleStudy = "carry" | "original";

export function studyFrom(params: URLSearchParams): SingleStudy {
  const study = params.get("study");
  // Date-only links predate the exploratory study and refer to the original holdout.
  return study === "original" || (!study && params.has("date")) ? "original" : "carry";
}

export function studyLink(study: SingleStudy, date: string, watch = false) {
  const params = new URLSearchParams({ mode: "single", study, date });
  if (watch) params.set("watch", "1");
  return "/research/opportunities?" + params;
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

export interface Ranking {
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

export async function singleReport(study: SingleStudy) {
  const path = "/research/opportunities/single";
  let data: SingleReport;
  try {
    data = await fetchJSON<SingleReport>(study === "carry" ? path + "?study=carry" : path);
  } catch (error) {
    // Older services may reject a study argument, or ignore it and return O.
    if (study !== "carry" || !(error instanceof ApiError) || ![400, 404, 422].includes(error.status)) throw error;
    data = await fetchJSON<SingleReport>(path);
  }
  if (!data?.selected || !["O", "D"].includes(data.selected.id) ||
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
