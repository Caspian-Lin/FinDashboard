import type { ComparisonReport, FlatStart, FlatStarts, ReviewWindow } from "@/lib/single-opportunity";

const period: ReviewWindow = {
  anchor: "2023-01-02", end: "2024-01-10", net: -0.0391, drawdown: 0.055,
  indices: { "000300.SH": -0.1002, "000905.SH": 0.011, "000852.SH": 0, "000001.SH": null },
  exposure: { mean_weight: 0.2534, indices: { "000300.SH": -0.0385, "000905.SH": 0.009, "000852.SH": 0, "000001.SH": null } },
  cash: { demand: 0.0005, treasury: 0.012 }, closed: 1, won: 1, confirmed: 0, met: 1, met_on_cash: 0,
};
export const comparison: ComparisonReport = {
  release: "frozen-bars", version: "opportunity_comparison_v1", checksum: "frozen", cash_version: "cn_cash_v1",
  windows: {
    all: period, "12m": period, "2024": { ...period, anchor: "2023-12-29", net: 0.04 },
    "rolling_2023-12": { ...period, anchor: "2022-12-30", end: "2023-12-29", net: -0.14 },
    "rolling_2024-01": period,
    prior_12m: { ...period, net: 0.05, closed: 0, met: 0, won: 0, anchor: "2022-01-01", end: period.anchor },
  },
  capital_options: [5000, 10000, 50000, 100000, 200000].map(budget => ({
    budget, net: -0.0391, recent: -0.0391, drawdown: 0.055, stress: -0.08, signals: 2, fees: 40,
    closed: 1, met: 1, issues: 0, execution: { bought: 2, below_min_commission: 0, mean_unspent: 0.05,
      fee_per_turnover: 0.0019, days_with_lot_exclusions: 1, excluded_stock_days: 2, budget_skips: 0,
      fills: 3, minimum_charged: 2, minimum_premium: 7.39 },
  })),
};

export function startFixture(budget = 50000) {
  const windows: Record<string, FlatStart> = {};
  for (const [key, window] of Object.entries(comparison.windows)) {
    const net = key === "2024" ? -0.021 : 0.0075;
    const outcome = { net, drawdown: 0.02, closed: 1, met: 0, met_on_cash: 0, fees: 21.37 };
    windows[key] = {
      ...outcome, anchor: window.anchor, end: window.end, first_entry: "2024-01-03",
      first_symbol: "600010.SH", continuous_opening: 81234.56, continuous_holding: "600011.SH",
      ending_equity: budget * (1 + net), won: 1, confirmed: 0, open: false, skipped: 0,
      mean_unspent: 0.1, fills: 2, minimum_charged: 1,
      exposure: { mean_weight: 0.115, indices: { "000300.SH": 0.03, "000905.SH": 0.05 } },
      equal_opening: { ...outcome, net: 0.0076, open: false, ending_equity: 81851.94 },
      capital_options: [{ ...outcome, budget: 5000, net: -0.0193 }, { ...outcome, budget: 50000 }],
    };
  }
  const flat_start: FlatStarts = { budget, windows, starts_sha256: "flat-digest", version: "flat-test" };
  return { ...comparison, flat_start };
}

export function startPage(interval = "12m", budget = 50000) {
  const source = startFixture(budget).flat_start;
  return {
    interval, budget, basis: "flat", verified: false, version: source.version, starts_sha256: source.starts_sha256,
    flat: source.windows[interval], next_offset: null, total: 1, trades: [
      { day: "2024-01-02", symbol: "600010.SH", entry_day: "2024-01-03", status: "closed", entry: 10,
        qty: 100, confirmed: null, exit_day: "2024-01-04", exit_price: 10.2, fees: 10.01, profit: 9.99,
        invested: 1005, net: 9.99 / 1005, cash_before: budget },
    ],
  };
}
