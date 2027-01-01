import { fetchJSON } from "./api";
import { dataHref } from "./data-links";
import { capitalLevels } from "./single-opportunity";

export function coverageLink(study: "screen" | "carry", symbol?: string, day?: string | null) {
  return dataHref({ tab: "datasets", view: "instruments", lookup: symbol, lookupStart: day, lookupEnd: day, opportunity: study });
}

export type Rate = number | null;
export interface Outcomes {
  total: number;
  closed: number;
  win_rate: Rate;
  mean_net: Rate;
  states: Record<string, number>;
}
export interface Results extends Outcomes {
  paths: number;
  up_rate: Rate;
  touch_rate: Rate;
  close_rate: Rate;
  mean_hold: Rate;
  mean_loss: Rate;
  p05: Rate;
}
interface Test extends Results {
  wins: number;
  dates: number;
  win_ci: [number, number];
  control_win: number;
  control_net: number;
  stress_net: number;
  lift: number;
  by_year: Record<string, Results>;
}
export interface Evidence {
  selected: string;
  anchors: Record<string, string>;
  stocks: number;
  threshold_passed: boolean;
  quality: string[];
  ranges: Record<string, [string, string]>;
  holdout: Record<string, Test>;
  validation: Record<string, Test>;
  capacity: { validation: Record<string, Test>; development: Record<string, Test> };
  development: Record<string, Test>;
  audit: {
    date_weighted: { dates: number; mean_net: number; win_rate: number; largest_day: number };
    one_at_a_time: Outcomes & { wins: number };
  };
  latest: { symbol: string; name: string; close: number }[];
}
export interface VisibleProgress {
  basis: "daily_postcheck"; filled: false; as_of: string;
  state: "awaiting_open" | "no_entry" | "watching" | "awaiting_exit" | "path_blocked" | "exit_blocked" | "exit_reference";
  entry_day: string | null; checked_sessions: number;
  touch: string | null; confirmation: string | null; trigger: "confirmation" | "expiry" | null;
  reference_day: string | null; reference_open: Rate; blocked_at: string | null; blocked_by: string | null;
}
export interface PairedOutcome {
  status: string; net: Rate; hold: Rate;
  invested?: Rate; budget_return?: Rate; budget_hold?: Rate; budget_met?: boolean | null;
}
interface Example extends PairedOutcome {
  day: string; entry_day: string | null; entry: Rate; shares: number; target: Rate;
  touch: string | null; confirmation: string | null; exit_day: string | null; exit_price: Rate;
  observed?: VisibleProgress;
}
export interface Observation {
  name: string | null; symbol: string; matched: boolean; blocked_by: string[];
  pe: Rate; pb: Rate; risk: Rate; ret5: Rate; price: Rate; one_lot: Rate; turnover: Rate;
  link: string;
  history: Results;
  target_review?: TargetReview;
  flat_open?: TargetQuote;
  hold_win_rate: Rate;
  other_days?: Results;
  adverse_paths: number;
  worst_excursion: Rate;
  examples: Example[];
  follow?: PairedOutcome & Pick<Example, "entry" | "target" | "exit_day" | "touch" | "confirmation" | "observed"> & { shares?: number };
}
interface ReturnSummary {
  confirmed_met: number;
  met: number; met_rate: Rate; mean_net: Rate; mean_hold: Rate; mean_delta: Rate; worst_net: Rate;
  comparisons: Record<"market" | "demand" | "treasury", { paired: number; mean: Rate; excess: Rate; beats: number | null }>;
}
export interface TargetPeriod extends ReturnSummary {
  start: string; end: string;
  last_signal: string | null; last_exit: string | null;
  total: number; paths: number; touched: number; confirmed: number;
  closed: number; wins: number; confirmed_closed: number;
  on_budget?: ReturnSummary & { mean_unspent: Rate };
}
export interface TargetReview {
  target: number; basis: "signal_day"; budget?: number;
  benchmark: "000300.SH"; cash_version: string; comparison_window: "entry_open_to_exit_open";
  all: TargetPeriod; recent: TargetPeriod; earlier: TargetPeriod | null;
}

const sameRate = (value: Rate | undefined, expected: number) =>
  value != null && Number.isFinite(value) && Math.abs(value - expected) < 1e-9;

/** Reject a partial upgrade or a result for a different initial balance. */
export function matchesBudgetReview(report: TargetReview, budget?: number) {
  if (!budget || budget <= 0 || report.budget !== budget) return false;
  return [report.all, report.recent, report.earlier].every(row => {
    if (row === null) return true;
    const b = row.on_budget;
    if (!b || !Number.isInteger(b.met) || b.met < 0 || b.met > row.met ||
        !Number.isInteger(b.confirmed_met) || b.confirmed_met < 0 ||
        b.confirmed_met > Math.min(b.met, row.confirmed_met)) return false;
    const values = [b.mean_unspent, b.met_rate, b.mean_net, b.mean_hold, b.worst_net, b.mean_delta];
    if (!row.closed) {
      if (b.met !== 0 || !values.every(value => value === null)) return false;
    } else if (!values.every(Number.isFinite) || b.mean_unspent == null || b.mean_unspent < 0 || b.mean_unspent >= 1 ||
        b.mean_net == null || b.mean_hold == null || !sameRate(b.mean_delta, b.mean_net - b.mean_hold) ||
        !sameRate(b.met_rate, b.met / row.closed)) return false;
    return (["market", "demand", "treasury"] as const).every(key => {
      const ref = b.comparisons?.[key];
      const original = row.comparisons?.[key];
      if (!ref || !original || ref.paired !== original.paired || ref.mean !== original.mean) return false;
      if (!row.closed || ref.paired !== row.closed) return ref.mean === null && ref.excess === null && ref.beats === null;
      return ref.mean != null && b.mean_net != null && sameRate(ref.excess, b.mean_net - ref.mean) &&
        ref.beats != null && Number.isInteger(ref.beats) && ref.beats >= 0 && ref.beats <= row.closed;
    });
  });
}

export function matchesBudgetCase(row: PairedOutcome, budget: number, target: number) {
  const paid = row.invested;
  return row.status === "closed" && paid != null && paid > 0 && paid <= budget + 1e-8 &&
    row.net != null && row.hold != null && row.budget_return != null &&
    sameRate(row.budget_return, row.net * paid / budget) &&
    sameRate(row.budget_hold, row.hold * paid / budget) &&
    row.budget_met === (row.budget_return >= target / 100 - 1e-12);
}

export interface TargetRequest {
  mode: "target"; entry_cents: number; target: number; budget: number; cost_model: "screen" | "single";
  exit_cents?: number;
}
interface TargetSale {
  price: number; sell_fees: number; profit: number; net: number; budget_return: number;
}
interface LotWindow {
  lower_budget: number; upper_budget: number; exit_cents: number; lower_budget_return: number;
  minimum_sides: number; minimum_premium: number; next_cost: number;
  next: (TargetSale & { budget: number; shares: number }) | null;
}
export type TargetCase = TargetRequest & {
  filled: false; verified: false; shares: number; one_lot: number;
  lot_window?: LotWindow;
  hypothetical?: TargetSale & { met: boolean; budget_met: boolean; vs_net_cents: number; vs_budget_cents: number };
} & ({
  status: "illustration"; invested: number; buy_fees: number; cash_left: number;
  break_even: TargetSale; nominal: TargetSale; net_target: TargetSale; budget_target: TargetSale;
} | { status: "budget_short" });
export type TargetQuote = TargetCase & { capital_options?: TargetCase[] };
export interface Plan { sessions: number; target: number; budget: number }
export interface Study extends Plan {
  mode: "study" | "scan";
  symbols: string[];
  releases: string[] | null;
  as_of: string | null;
  offset: number;
  follow_until: string | null;
  follow_releases: string[] | null;
}
export interface RankedPool {
  factors: { name: string; en: string; weight: number }[];
  top: { symbol: string; score: number; parts: number[]; close: number; link: string }[];
}
export interface Observations {
  ranking?: RankedPool & { complete: boolean; policy: string; matched: number };
  receipt: string;
  link: string;
  follow_until: string | null;
  rows: Observation[];
  checksums?: string[];
  follow_releases?: string[];
  follow_checksums?: string[];
  total: number;
  next_offset: number | null;
  missing: string[];
  scanned: number;
  as_of: string;
  start: string;
  age_days: number;
  releases: string[];
  quality: string[];
  plan: Plan;
}

/** The last response scores all matches. Never rank a page or an unverified subset. */
export function completedRanking(query: Study, pages: Observations[]) {
  const first = pages[0];
  const last = pages.at(-1);
  const ranked = last?.ranking;
  if (query.mode !== "scan" || query.offset !== 0 || !first || last?.next_offset !== null ||
      (query.as_of && first.as_of !== query.as_of) ||
      (query.releases && query.releases.join(",") !== first.releases.join(",")) ||
      !ranked?.complete || !ranked.matched || !ranked.top.length || !ranked.factors.length) return;
  let scanned = 0;
  const matched = new Set<string>();
  for (const page of pages) {
    scanned += page.scanned;
    if (page.total !== first.total || page.as_of !== first.as_of || page.missing.length > 0 ||
        page.checksums?.join(",") !== first.checksums?.join(",") ||
        !Number.isInteger(page.scanned) || page.scanned <= 0 || page.scanned > 80 ||
        page.releases.join(",") !== first.releases.join(",") ||
        page.plan.sessions !== query.sessions || page.plan.target !== query.target || page.plan.budget !== query.budget ||
        (page !== last && page.next_offset !== scanned)) return;
    for (const row of page.rows) {
      if (!row.matched || matched.has(row.symbol)) return;
      matched.add(row.symbol);
    }
  }
  if (scanned !== first.total || ranked.matched !== matched.size ||
      ranked.top.some(c => !matched.has(c.symbol) || c.parts.length !== ranked.factors.length)) return;
  return ranked;
}

export const review = <T,>(body: Study | TargetRequest | { mode: "evidence" }, signal?: AbortSignal) =>
  fetchJSON<T>("/research/opportunities", { method: "POST", body: JSON.stringify(body), signal });

// For extreme entry/exit ratios one floating-point step may exceed 1e-9.
// Reconcile in currency using the gross sale as scale. Target gaps stay integer cents.
function matchesExitCash(sale: TargetSale, shares: number, invested: number, budget: number) {
  const proceeds = sale.price * shares;
  const tolerance = Math.max(1e-7, 8 * Number.EPSILON * Math.max(proceeds, invested));
  return Number.isFinite(tolerance) &&
    Math.abs(proceeds - sale.sell_fees - invested - sale.profit) <= tolerance &&
    Math.abs(sale.net * invested - sale.profit) <= tolerance &&
    Math.abs(sale.budget_return * budget - sale.profit) <= tolerance;
}

// A step compares one more lot at the same exit, without changing the user's budget.
// The archive rounds the total charge on each side, so accept either cent at a half-cent tie.
function matchesLotWindow(q: Extract<TargetCase, { status: "illustration" }>) {
  const w = q.lot_window;
  if (w === undefined) return true; // An old quote or an observation-day preview.
  const sale = q.hypothetical ?? q.nominal;
  const scale = q.cost_model === "single" ? 100 : 10000;
  if (!w || !Number.isFinite(w.next_cost) || !Number.isFinite(w.minimum_premium) ||
      w.next_cost !== Math.round(w.next_cost * scale) / scale ||
      !Number.isFinite(w.lower_budget_return) || w.exit_cents !== Math.round(sale.price * 100) ||
      w.lower_budget !== Math.ceil(q.invested) || w.upper_budget !== Math.min(500000, Math.ceil(w.next_cost) - 1) ||
      q.budget < w.lower_budget || q.budget > w.upper_budget ||
      !matchesExitCash({ ...sale, budget_return: w.lower_budget_return }, q.shares, q.invested, w.lower_budget)) return false;
  const n = q.shares / 100;
  const premiums = [n * q.entry_cents, n * w.exit_cents].map(gross => Math.max(0, 50000 - 3 * gross));
  if (w.minimum_sides !== premiums.filter(x => x > 0).length ||
      w.minimum_premium !== (premiums[0] + premiums[1]) / 10000) return false;
  const checkCharge = (gross: number, sell: boolean, paid: number) => {
    const archive = q.cost_model === "single";
    const expected = Math.max(5, gross * 0.0003) + gross * (0.001 + (sell ? 0.001 : 0) + (archive ? 0.00001 : 0));
    const tolerance = Math.max(1e-7, 8 * Number.EPSILON * expected);
    return (!archive || Math.abs(paid - Math.round(paid * 100) / 100) <= tolerance) &&
      Math.abs(paid - expected) <= tolerance + (archive ? 0.005 : 0);
  };
  const nextGross = (n + 1) * q.entry_cents;
  if (!checkCharge(nextGross, false, w.next_cost - nextGross)) return false;
  if (w.next_cost > 500000) return w.next === null;
  const next = w.next;
  return !!next && next.budget === w.upper_budget + 1 && next.shares === q.shares + 100 &&
    next.price === sale.price && [next.sell_fees, next.net, next.profit, next.budget_return].every(Number.isFinite) &&
    checkCharge((n + 1) * w.exit_cents, true, next.sell_fees) &&
    matchesExitCash(next, next.shares, w.next_cost, next.budget);
}

/** Reject an old service returning a different study, price or cost model. */
function matchesCase(quote: TargetCase, body: TargetRequest) {
  if (quote?.mode !== "target" || quote.filled !== false || quote.verified !== false ||
      quote.entry_cents !== body.entry_cents || quote.budget !== body.budget ||
      quote.exit_cents !== body.exit_cents ||
      quote.target !== body.target || quote.cost_model !== body.cost_model ||
      !Number.isFinite(quote.one_lot) || quote.one_lot <= 0) return false;
  if (quote.status === "budget_short") return quote.shares === 0 && quote.one_lot > body.budget &&
    !quote.hypothetical && quote.lot_window === undefined;
  if (!Number.isSafeInteger(quote.shares) || quote.shares <= 0 || quote.shares % 100 !== 0 ||
      ![quote.invested, quote.cash_left, quote.buy_fees].every(Number.isFinite) ||
      quote.invested < quote.one_lot || quote.invested > body.budget || quote.cash_left < 0 || quote.buy_fees < 0 ||
      Math.abs(quote.invested + quote.cash_left - body.budget) > 1e-7 ||
      Math.abs(quote.shares * body.entry_cents / 100 + quote.buy_fees - quote.invested) > 1e-7) return false;
  const sale = quote.hypothetical;
  if (body.exit_cents != null) {
    if (!sale || !quote.net_target || !quote.budget_target || sale.price !== body.exit_cents / 100 ||
        !Number.isFinite(sale.sell_fees) || sale.sell_fees < 0 || !Number.isFinite(sale.profit) ||
        !matchesExitCash(sale, quote.shares, quote.invested, body.budget) ||
        sale.vs_net_cents !== body.exit_cents - Math.round(quote.net_target.price * 100) ||
        sale.vs_budget_cents !== body.exit_cents - Math.round(quote.budget_target.price * 100) ||
        sale.met !== (sale.vs_net_cents >= 0) || sale.budget_met !== (sale.vs_budget_cents >= 0)) return false;
  } else if (sale) return false;
  return quote.status === "illustration" &&
    [quote.break_even, quote.nominal, quote.net_target, quote.budget_target].every(sale =>
      sale?.price > 0 && sale.sell_fees >= 0 && sale.price === Math.round(sale.price * 100) / 100 &&
      [sale.price, sale.sell_fees, sale.net, sale.profit, sale.budget_return].every(Number.isFinite) &&
      matchesExitCash(sale, quote.shares, quote.invested, body.budget)) &&
    quote.nominal.price === targetPrice(body.entry_cents / 100, body.target) &&
    quote.break_even.net >= 0 && quote.net_target.net >= body.target / 100 &&
    quote.budget_target.price >= quote.net_target.price && quote.budget_target.budget_return >= body.target / 100 &&
    matchesLotWindow(quote);
}

export function matchesTarget(quote: TargetQuote, body: TargetRequest) {
  if (!matchesCase(quote, body)) return false;
  const options = quote.capital_options;
  if (options == null) return body.exit_cents == null && quote.lot_window === undefined;
  if (!Array.isArray(options) || options.length !== capitalLevels.length) return false;
  const hasWindows = [quote, ...options].some(o => o?.lot_window !== undefined);
  if (hasWindows && [quote, ...options].some(o => o?.status === "illustration" && !o.lot_window)) return false;
  return options.every((o, i) => {
    if (!matchesCase(o, { ...body, budget: capitalLevels[i] }) || o.one_lot !== quote.one_lot) return false;
    if (o.budget !== quote.budget) return true;
    if (o.shares !== quote.shares || o.hypothetical?.profit !== quote.hypothetical?.profit) return false;
    return o.status === "budget_short" || (quote.status === "illustration" &&
      o.invested === quote.invested && o.cash_left === quote.cash_left &&
      o.break_even.price === quote.break_even.price && o.nominal.profit === quote.nominal.profit &&
      o.net_target.price === quote.net_target.price && o.budget_target.price === quote.budget_target.price);
  });
}

export async function quoteTarget(body: TargetRequest) {
  const quote = await review<TargetQuote>(body);
  if (!matchesTarget(quote, body)) throw new Error("opportunity_quote_mismatch");
  return quote;
}

export function parseStocks(input: string): string[] {
  return [...new Set(input.toUpperCase().split(/[\s,，、;；]+/).filter(Boolean).map((code) =>
    /^6\d{5}$/.test(code) ? code + ".SH" : /^0\d{5}$/.test(code) ? code + ".SZ" : code))];
}
export function requestFrom(params: URLSearchParams, budget: number): Study | undefined {
  const mode = params.get("mode");
  if (mode !== "scan" && mode !== "study") return;
  return {
    mode,
    budget,
    symbols: mode === "scan" ? [] : parseStocks(params.get("symbols") || ""),
    releases: params.get("releases")?.split(",") ?? null,
    as_of: params.get("date") || null,
    follow_until: params.get("through") || null,
    follow_releases: params.get("follow")?.split(",") ?? null,
    sessions: Number(params.get("sessions") ?? 10),
    target: Number(params.get("target") ?? 5),
    offset: Number(params.get("offset") ?? 0),
  };
}
export function targetPrice(entry: number, target: number) {
  return Math.ceil(Math.round(entry * 100) * (100 + target) / 100) / 100;
}
export const pct = (value: Rate | undefined) => value != null ? (value * 100).toFixed(2) + "%" : "—";
export const price = (value: Rate) => value != null ? value.toFixed(2) : "—";
