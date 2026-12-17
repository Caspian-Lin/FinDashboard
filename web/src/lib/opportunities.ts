import { fetchJSON } from "./api";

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
interface Example {
  day: string; status: string; entry_day: string | null; entry: Rate; shares: number; target: Rate;
  touch: string | null; confirmation: string | null; exit_day: string | null; exit_price: Rate; net: Rate; hold: Rate;
}
export interface Observation {
  name: string | null; symbol: string; matched: boolean; blocked_by: string[];
  pe: Rate; pb: Rate; risk: Rate; ret5: Rate; price: Rate; one_lot: Rate; turnover: Rate;
  link: string;
  history: Results;
  hold_win_rate: Rate;
  other_days?: Results;
  adverse_paths: number;
  worst_excursion: Rate;
  examples: Example[];
  follow?: Pick<Example, "status" | "entry" | "target" | "exit_day" | "touch" | "confirmation" | "net" | "hold">;
}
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
      !ranked?.complete || !ranked.matched || !ranked.top.length || !ranked.factors.length) return;
  let scanned = 0;
  const matched = new Set<string>();
  for (const page of pages) {
    scanned += page.scanned;
    if (page.total !== first.total || page.as_of !== first.as_of ||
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

export const review = <T,>(body: Study | { mode: "evidence" }, signal?: AbortSignal) =>
  fetchJSON<T>("/research/opportunities", { method: "POST", body: JSON.stringify(body), signal });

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
