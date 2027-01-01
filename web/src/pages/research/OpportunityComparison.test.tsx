import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { MemoryRouter, useLocation } from "react-router-dom";
import { scanCarry } from "@/lib/carry-scan";
import { openingCapital, singleReport, type ComparisonReport, type ReviewWindow } from "@/lib/single-opportunity";
import { carryBatch, carryFixture } from "@/test/single-report";
import { quote50k } from "@/test/target-quote";
import Opportunities from "./Opportunities";

afterEach(() => vi.unstubAllGlobals());

const period: ReviewWindow = {
  anchor: "2023-01-02", end: "2024-01-10", net: -0.0391, drawdown: 0.055,
  indices: { "000300.SH": -0.1002, "000905.SH": 0.011, "000852.SH": 0, "000001.SH": null },
  cash: { demand: 0.0005, treasury: 0.012 }, closed: 1, won: 1, confirmed: 0, met: 1,
};
const comparison: ComparisonReport = {
  release: "frozen-bars", version: "opportunity_comparison_v1", checksum: "frozen", cash_version: "cn_cash_v1",
  windows: {
    all: period, "12m": period, "2024": { ...period, anchor: "2023-12-29", net: 0.04 },
    prior_12m: { ...period, net: 0.05, closed: 0, met: 0, won: 0, anchor: "2022-01-01", end: period.anchor },
  },
  capital_options: [5000, 10000, 50000, 100000, 200000].map(budget => ({
    budget, net: -0.0391, recent: -0.0391, drawdown: 0.055, stress: -0.08, signals: 2, fees: 40,
    closed: 1, met: 1, issues: 0, execution: { bought: 2, below_min_commission: 0, mean_unspent: 0.05,
      fee_per_turnover: 0.0019, days_with_lot_exclusions: 1, excluded_stock_days: 2, budget_skips: 0 },
  })),
};

function Route() {
  return <output data-testid="location">{useLocation().search}</output>;
}

function show(path = "") {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter initialEntries={["/research/opportunities" + path]}>
      <Opportunities /><Route />
    </MemoryRouter>
  </QueryClientProvider>);
}

it("首次用五万元，与旧版有日期或固定方案的链接分开", async () => {
  expect(openingCapital(new URLSearchParams())).toEqual(50000);
  expect(openingCapital(new URLSearchParams("mode=single&study=carry"))).toEqual(5000);
  expect(openingCapital(new URLSearchParams("date=2024-12-31"))).toEqual(5000);
  expect(openingCapital(new URLSearchParams("study=carry&capital=100000"))).toEqual(100000);
  const fetch = vi.fn(() => Promise.resolve(Response.json({ ...carryFixture, comparison })));
  vi.stubGlobal("fetch", fetch);
  await expect(singleReport("carry", 50000)).rejects.toThrow("missing_single_report");
  await expect(singleReport("carry", 30000)).rejects.toThrow("unsupported_capital");
  await expect(singleReport("original", 50000)).rejects.toThrow("unsupported_capital");
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("区间以冻结截止日为准，切换指数、本金、逐笔记录后保留比较项", async () => {
  const user = userEvent.setup();
  const requests = vi.fn(async (path: string) => Response.json({
    ...carryFixture, comparison, budget: Number(new URL(path, "http://test").searchParams.get("budget")) || 5000,
  }));
  vi.stubGlobal("fetch", requests);
  show();
  const panel = within(await screen.findByRole("region", { name: "同期有效性复核" }));
  expect(panel.getByText(/虽跑赢指数，账户仍亏损/)).toBeVisible();
  expect(panel.getByText("+6.11")).toBeVisible();
  expect(panel.getByText("+1.20%", { selector: "span" })).toBeVisible();
  await user.selectOptions(screen.getByLabelText("对照指数"), "000905.SH");
  expect(panel.getByText(/低于短期国债/)).toBeVisible();
  await user.selectOptions(screen.getByLabelText("比较区间"), "prior_12m");
  expect(panel.getByText(/没有平仓/)).toBeVisible();
  await user.selectOptions(screen.getByLabelText("比较区间"), "2024");
  await user.selectOptions(screen.getByLabelText("初始资金"), "10000");
  expect(await screen.findByLabelText("初始资金")).toHaveValue("10000");
  expect(screen.getByLabelText("比较区间")).toHaveValue("2024");
  expect(screen.getByLabelText("对照指数")).toHaveValue("000905.SH");
  expect(requests).toHaveBeenCalledTimes(2);
  expect(requests.mock.calls[1][0]).toContain("budget=10000");
  await user.click(screen.getByText(/核对区间内平仓/));
  const cases = screen.getByRole("table", { name: "区间平仓逐笔核对" });
  await user.click(within(cases).getAllByRole("button")[0]);
  expect(screen.getByTestId("location")).toHaveTextContent("capital=10000");
  expect(screen.getByTestId("location")).toHaveTextContent("interval=2024");
  expect(requests).toHaveBeenCalledTimes(2);
});

it("低频方案区分连续资金、近期重算、零达标与未完成", async () => {
  const segment = { start: "2020-01-13", end: "2026-11-27", signals: 9, completed: 8, profitable: 4,
    skipped: 1, touched: 5, confirmed: 4, net_20: 4, total_return: 0.60, max_drawdown: 0.18 };
  const records = ["A", "B", "B1"].map(id => ({
    id, name: id + "组", sessions: 60, comparison, account: segment,
    early: { ...segment, completed: 6 }, recent: { ...segment, start: "2024-01-02", completed: 2, net_20: 0, total_return: -0.1916 },
    double_cost: segment,
  }));
  const requests = vi.fn(async () => Response.json({ verified: false, version: "selective_655_v1",
    budget: 50000, target_pct: 20, total: 3, records, primary: "A", reference: "B" }));
  vi.stubGlobal("fetch", requests);
  show("?mode=single&study=selective");
  const control = within(await screen.findByRole("table", { name: "主比较与低频探索" }));
  await userEvent.click(control.getByRole("button", { name: "B1 · B1组" }));
  expect(screen.getByTestId("location")).toHaveTextContent("variant=B1");
  expect(control.getByRole("row", { name: /B1组/ })).toHaveTextContent("0 / 2-19.16%");
  expect(screen.getByText(/不能直接相加/)).toBeVisible();
  expect(requests).toHaveBeenCalledTimes(1);
});

it("复排每批传同档预算，拒绝跨资金档或回执变化", async () => {
  for (const diff of [{ budget: 5000 }, { receipt: "mixed" }]) {
    const requests = vi.fn()
      .mockResolvedValueOnce(Response.json({ ...carryBatch(0), budget: 50000, receipt: "first" }))
      .mockResolvedValueOnce(Response.json({ ...carryBatch(80), budget: 50000, receipt: "first", ...diff }));
    vi.stubGlobal("fetch", requests);
    await expect(scanCarry(new AbortController().signal, () => {}, 50000)).rejects.toThrow("carry_data_changed");
    expect(requests.mock.calls.map(([, init]) => JSON.parse(init.body).budget)).toEqual([50000, 50000]);
  }
});

it("目标价单独打开不请求行情或回测，费用切换清除旧结果", async () => {
  const requests = vi.fn().mockResolvedValueOnce(Response.json(quote50k));
  vi.stubGlobal("fetch", requests);
  const user = userEvent.setup();
  show("?mode=target");
  expect(requests).not.toHaveBeenCalled();
  expect(screen.getByLabelText("可用预算（元）")).toHaveValue("50000");
  await user.selectOptions(screen.getByLabelText("费用口径"), "screen");
  await user.type(screen.getByLabelText("参考入场价（元）"), "10");
  await user.click(screen.getByRole("button", { name: "计算卖价" }));
  expect(await screen.findByText("全部本金净赚 5% 的最低卖价")).toBeVisible();
  await user.selectOptions(screen.getByLabelText("费用口径"), "single");
  expect(screen.queryByText("全部本金净赚 5% 的最低卖价")).toBeNull();
  expect(requests).toHaveBeenCalledTimes(1);
});
