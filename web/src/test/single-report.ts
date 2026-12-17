import type { CarryPage } from "@/lib/carry-scan";
import type { Observations } from "@/lib/opportunities";
import type { SingleReport, SingleStats, SingleTrade } from "@/lib/single-opportunity";

const selected: SingleStats = {
  name: "测试组合", en: "Fixture factors", id: "O",
  start: "2024-01-02", end: "2024-01-10", signals: 2, closed: 1, wins: 1, skipped: 1,
  win_rate: 1, mean_net: 0.053, win_ci: null, open: false,
  total_return: 0.042, max_drawdown: 0.013, ending_equity: 5210, stress_return: 0.036,
};

function picks(day: string) {
  return [
    { symbol: "600010.SH", score: 86.5, parts: [38.5, 32, 16], close: 9.95 },
    { symbol: "000011.SZ", score: 82, parts: [29, 33, 20], close: 6.3 },
    { symbol: "600012.SH", score: 72, parts: [27, 26, 19], close: 14.2 },
  ].map(c => ({ ...c, link: "/research/symbol?symbol=" + c.symbol + "&date=" + day + "&release=sample" }));
}

const trade: SingleTrade = {
  day: "2024-01-02", pool: 488, top: picks("2024-01-02"), status: "closed",
  entry_day: "2024-01-03", entry: 10, qty: 400, target: 10.5, confirmed: "2024-01-04",
  exit_day: "2024-01-08", exit_price: 10.6, delay: 1, fees: 30,
  profit: 210, cash_before: 5000, cash_after: 5210,
};
const skipped: SingleTrade = {
  day: "2024-01-08", pool: 1, top: picks("2024-01-08").slice(0, 1), status: "gap",
  entry_day: null, entry: null, qty: 0, target: null, confirmed: null, exit_day: null,
  exit_price: null, delay: 0, fees: null, profit: null, cash_before: 5210, cash_after: 5210,
};

export const singleFixture: SingleReport = {
  version: "test-only", verified: false, budget: 5000, sessions: 10, target_pct: 5,
  factors: [
    { name: "估值", en: "Value", weight: 40 },
    { name: "波动", en: "Volatility", weight: 40 },
    { name: "流动性", en: "Liquidity", weight: 20 },
  ],
  selected, baseline: { ...selected, win_rate: 0, wins: 0, total_return: -0.01, ending_equity: 4950, stress_return: -0.02 },
  validation: [{ ...selected, start: "2021-01-04", end: "2023-12-29" }],
  trades: [trade, skipped],
  equity: [
    { day: "2024-01-02", value: 5000 }, { day: "2024-01-03", value: 4935 },
    { day: "2024-01-04", value: 5200 }, { day: "2024-01-05", value: 5180 },
    { day: "2024-01-08", value: 5210 }, { day: "2024-01-09", value: 5210 }, { day: "2024-01-10", value: 5210 },
  ],
  gaps: ["small_sample", "fresh_oos"], policy: "仅供测试", policy_en: "Fixture only",
  latest: { day: "2024-01-10", pool: 0, top: [], holding: null },
};

const frozen = picks("2024-01-10");
export const carryFixture: SingleReport = {
  ...singleFixture, version: "carry-test-only", historical_passed: false,
  selected: {
    ...selected, id: "D", start: "2023-12-29", skipped: 0, open: true, sessions: 20,
    annualized_return: 0.1234, annualized_return_calendar: 0.11, sharpe_rf0_ddof1: 0.567,
    stress_metrics: { annualized_return: 0.08, sharpe_rf0_ddof1: 0.322 },
  },
  baseline: {
    ...singleFixture.baseline, annualized_return: -0.02, sharpe_rf0_ddof1: -0.051,
    stress_metrics: { annualized_return: -0.04, sharpe_rf0_ddof1: -0.102 },
  },
  early: { ...selected, id: "D", start: "2023-12-29", end: "2023-12-29", closed: 0, wins: 0, total_return: 0 },
  sessions: 20, gaps: ["unstable", "small_sample", "fresh_oos"], validation: [],
  trades: [
    { ...trade, confirmed: null, delay: 0, net: 0.052, extensions: [{
      ...picks("2024-01-05")[0], day: "2024-01-05", pool: 19, budget: 5180,
    }] },
    { ...skipped, status: "open", entry: 10, entry_day: "2024-01-09", qty: 500, target: 10.5, cash_after: null },
  ],
  latest: {
    ...singleFixture.latest, holding: "600010.SH",
    position: { symbol: "600010.SH", entry_day: "2024-01-09", entry: 10, qty: 500, target: 10.5 },
  },
  watch: {
    day: "2024-01-10", pool: 102, budget: 5000, top: frozen,
    reference: {
      basis: "if_next_open_equals_close", filled: false, symbol: "600010.SH", entry: 9.95,
      qty: 500, fees: 10.02, target: 10.45,
    },
  },
};

export function carryBatch(offset: number): CarryPage {
  const day = "2025-04-16";
  const complete = offset === 80;
  return {
    releases: ["sample", "metrics", "limits", "dividends"], checksums: ["bars1", "metrics1", "limits1", "actions1"],
    as_of: day, age_days: 8, verified: false, quality: ["warnings"],
    scanned: complete ? 1 : 80, total: 81, next_offset: complete ? null : 80,
    ranking: {
      complete, matched: complete ? 7 : 0, top: complete ? picks(day) : [], factors: singleFixture.factors,
      reference: complete ? carryFixture.watch?.reference : undefined,
    },
  };
}

export function scanBatch(offset: number): Observations {
  const complete = offset === 1;
  const day = "2024-01-02";
  const top = picks(day).slice(0, 2);
  const row = top[complete ? 0 : 1];
  return {
    as_of: day, age_days: 100, start: "2021-01-04", quality: [], missing: [], follow_until: null,
    plan: { sessions: 10, target: 5, budget: 5000 }, receipt: "test-only",
    releases: ["sample", "ratios", "limits"], scanned: 1, total: 2, next_offset: complete ? null : 1,
    link: "/research/opportunities?mode=scan&date=" + day + "&releases=sample,ratios,limits&offset=" + offset,
    ranking: { complete, matched: complete ? 2 : 1, top: complete ? top : [], factors: singleFixture.factors, policy: "test-only" },
    rows: [{
      symbol: row.symbol, name: null, matched: true, blocked_by: [], price: row.close, link: row.link,
      pe: 12, pb: 2, risk: 0.01, ret5: -0.09, one_lot: row.close * 100 + 6, turnover: 0.01,
      hold_win_rate: null, adverse_paths: 0, worst_excursion: null, examples: [],
      history: { total: 0, closed: 0, states: {}, paths: 0, up_rate: null, touch_rate: null, close_rate: null,
        mean_hold: null, mean_loss: null, p05: null, win_rate: null, mean_net: null },
    }],
  };
}
