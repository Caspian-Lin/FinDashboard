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

export function quoteAtExit(budget = 5000, exit_cents = 1056): TargetQuote {
  const rows = [
    [5000, 400, 1006, 1056, 1069], [10000, 900, 1005, 1055, 1060],
    [50000, 4900, 1004, 1054, 1055], [100000, 9900, 1004, 1054, 1055],
    [200000, 19900, 1004, 1054, 1054],
  ];
  const capital_options = rows.map(([available, shares, min, net, whole]) => {
    const gross = shares * 10;
    const buy_fees = Math.max(5, gross * 0.0003) + gross * 0.001;
    const invested = gross + buy_fees;
    const sale = (cents: number) => {
      const value = shares * cents / 100;
      const sell_fees = Math.max(5, value * 0.0003) + value * 0.002;
      const profit = value - sell_fees - invested;
      return { price: cents / 100, sell_fees, profit, net: profit / invested, budget_return: profit / available };
    };
    return {
      ...quote5k, budget: available, shares, exit_cents, buy_fees, invested, cash_left: available - invested,
      break_even: sale(min), nominal: sale(1050), net_target: sale(net), budget_target: sale(whole),
      hypothetical: { ...sale(exit_cents), met: exit_cents >= net, budget_met: exit_cents >= whole,
        vs_net_cents: exit_cents - net, vs_budget_cents: exit_cents - whole },
    };
  });
  return { ...capital_options.find(o => o.budget === budget)!, capital_options };
}

export function quoteWithLots(budget = 5000, exit_cents = 1056): TargetQuote {
  const capital_options = quoteAtExit(budget, exit_cents).capital_options!.map(item => {
    if (item.status !== "illustration" || !item.hypothetical) throw new Error("requires a sale");
    const shares = item.shares + 100;
    const buy = shares * 10;
    const gross = shares / 100 * exit_cents;
    const next_cost = buy + Math.max(5, buy * 0.0003) + buy * 0.001;
    const nextBudget = Math.ceil(next_cost);
    const lower_budget = Math.ceil(item.invested);
    const sell_fees = Math.max(5, gross * 0.0003) + gross * 0.002;
    const profit = gross - next_cost - sell_fees;
    const premiums = [1000, exit_cents].map(price => Math.max(0, 50000 - price * (item.shares / 100) * 3));
    return { ...item, lot_window: {
      lower_budget, upper_budget: nextBudget - 1, next_cost, exit_cents,
      minimum_sides: premiums.filter(x => x > 0).length, minimum_premium: (premiums[0] + premiums[1]) / 10000,
      lower_budget_return: item.hypothetical.profit / lower_budget,
      next: { shares, budget: nextBudget, price: exit_cents / 100, sell_fees, profit,
        net: profit / next_cost, budget_return: profit / nextBudget },
    } };
  });
  return { ...capital_options.find(o => o.budget === budget)!, capital_options };
}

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
