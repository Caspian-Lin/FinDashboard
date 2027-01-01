import type { TargetQuote, TargetReview } from "@/lib/opportunities";

// Values from target_quote at ¥10.00, 5%, event-screen fees.
export const quote5k = {
  mode: "target", verified: false, filled: false, entry_cents: 1000, budget: 5000, target: 5,
  cost_model: "screen", shares: 400, one_lot: 1006, status: "illustration",
  invested: 4009, buy_fees: 9, cash_left: 991,
  break_even: { price: 10.06, sell_fees: 13.048, profit: 1.952, net: 1.952 / 4009, budget_return: 1.952 / 5000 },
  nominal: { price: 10.5, sell_fees: 13.4, profit: 177.6, net: 177.6 / 4009, budget_return: 177.6 / 5000 },
  net_target: { price: 10.56, sell_fees: 13.448, profit: 201.552, net: 201.552 / 4009, budget_return: 201.552 / 5000 },
  budget_target: { price: 10.69, sell_fees: 13.552, profit: 253.448, net: 253.448 / 4009, budget_return: 253.448 / 5000 },
} satisfies TargetQuote;

export const quote50k = {
  ...quote5k, budget: 50000, shares: 4900, invested: 49063.7, buy_fees: 63.7, cash_left: 936.3,
  break_even: { price: 10.04, sell_fees: 113.1508, profit: 19.1492, net: 19.1492 / 49063.7, budget_return: 19.1492 / 50000 },
  nominal: { price: 10.5, sell_fees: 118.335, profit: 2267.965, net: 2267.965 / 49063.7, budget_return: 2267.965 / 50000 },
  net_target: { price: 10.54, sell_fees: 118.7858, profit: 2463.5142, net: 2463.5142 / 49063.7, budget_return: 2463.5142 / 50000 },
  budget_target: { price: 10.55, sell_fees: 118.8985, profit: 2512.4015, net: 2512.4015 / 49063.7, budget_return: 2512.4015 / 50000 },
} satisfies TargetQuote;

export const reviewFixture: TargetReview = {
  target: 5, basis: "signal_day",
  benchmark: "000300.SH", cash_version: "test", comparison_window: "entry_open_to_exit_open",
  all: {
    start: "2020-01-02", end: "2024-02-05", total: 12, paths: 9, touched: 7, confirmed: 6, closed: 8, wins: 5,
    last_signal: "2024-02-05", last_exit: "2023-07-20", mean_hold: 0.015, mean_delta: 0.015,
    comparisons: {
      market: { paired: 8, mean: 0.01, excess: 0.02, beats: 5 },
      demand: { paired: 8, mean: 0.0001, excess: 0.0299, beats: 5 },
      treasury: { paired: 7, mean: null, excess: null, beats: null },
    },
    confirmed_closed: 5, confirmed_met: 4, met: 4, met_rate: 0.5, mean_net: 0.03, worst_net: -0.08,
  },
  earlier: {
    start: "2020-01-02", end: "2023-02-03", total: 7, paths: 6, touched: 5, confirmed: 4, closed: 6, wins: 5,
    last_signal: "2022-11-20", last_exit: "2022-11-26", mean_hold: 0.03, mean_delta: 0.03,
    comparisons: {
      market: { paired: 6, mean: 0.02, excess: 0.04, beats: 5 },
      demand: { paired: 6, mean: 0.0001, excess: 0.0599, beats: 5 },
      treasury: { paired: 6, mean: 0.0008, excess: 0.0592, beats: 5 },
    },
    confirmed_closed: 4, confirmed_met: 4, met: 4, met_rate: 4 / 6, mean_net: 0.06, worst_net: -0.03,
  },
  recent: {
    start: "2023-02-06", end: "2024-02-05", total: 5, paths: 3, touched: 2, confirmed: 2, closed: 2, wins: 0,
    last_signal: "2024-02-05", last_exit: "2023-07-20", mean_hold: -0.03, mean_delta: -0.03,
    comparisons: {
      market: { paired: 2, mean: -0.02, excess: -0.04, beats: 0 },
      demand: { paired: 2, mean: 0.0001, excess: -0.0601, beats: 0 },
      treasury: { paired: 1, mean: null, excess: null, beats: null },
    },
    confirmed_closed: 1, confirmed_met: 0, met: 0, met_rate: 0, mean_net: -0.06, worst_net: -0.08,
  },
};
