import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { MemoryRouter, useLocation } from "react-router-dom";
import { scanCarry } from "@/lib/carry-scan";
import { openingCapital, singleReport } from "@/lib/single-opportunity";
import { comparison } from "@/test/opportunity-comparison";
import { carryBatch, carryFixture, singleFixture } from "@/test/single-report";
import { quote50k } from "@/test/target-quote";
import Opportunities from "./Opportunities";

afterEach(() => vi.unstubAllGlobals());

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
  expect(panel.getByText(/平均股票仓位/)).toHaveTextContent("25.34%");
  expect(panel.getByText("-3.85%", { selector: "span" })).toBeVisible();
  expect(panel.getByText("+6.11", { selector: "span.font-medium" })).toBeVisible();
  expect(panel.getByText("+1.20%", { selector: "span" })).toBeVisible();
  await user.selectOptions(screen.getByLabelText("对照指数"), "000905.SH");
  expect(panel.getByText("+0.90%", { selector: "span" })).toBeVisible();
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

it("跨方案保留指数和指定年份，旧账本缺该年时提示，返回后仍是原本金", async () => {
  const user = userEvent.setup();
  const requests = vi.fn(async (path: string) => {
    if (path.includes("study=carry")) return Response.json({
      ...carryFixture, budget: 100000, comparison: { ...comparison, windows: { ...comparison.windows, "2020": comparison.windows.all } },
    });
    return Response.json({ ...singleFixture, comparison });
  });
  vi.stubGlobal("fetch", requests);
  show("?mode=single&study=carry&capital=100000&interval=2020&index=000905.SH");
  expect(await screen.findByLabelText("比较区间")).toHaveValue("2020");
  await user.click(screen.getByRole("button", { name: /O · 市场转强/ }));
  expect(await screen.findByText(/没有所选区间/)).toBeVisible();
  expect(screen.getByLabelText("比较区间")).toHaveValue("12m");
  expect(screen.getByLabelText("对照指数")).toHaveValue("000905.SH");
  await user.click(screen.getByRole("button", { name: /D · 连续分红/ }));
  expect(await screen.findByLabelText("初始资金")).toHaveValue("100000");
  expect(screen.getByLabelText("比较区间")).toHaveValue("2020");
  expect(requests).toHaveBeenCalledTimes(2);
});

it("滚动年度可核对负差值和全额现金达标，不将重叠窗口描述为胜率", async () => {
  const user = userEvent.setup();
  const requests = vi.fn(async () => Response.json({ ...carryFixture, comparison }));
  vi.stubGlobal("fetch", requests);
  show("?mode=single&study=carry");
  await user.click(await screen.findByText(/比较五档本金的成本/));
  expect(screen.getByText(/3 次买卖中/)).toHaveTextContent("¥7.39");
  const panel = within(screen.getByRole("region", { name: "同期有效性复核" }));
  expect(panel.getByText(/按买前全部现金/)).toHaveTextContent("全部现金 0 / 1");
  await user.click(panel.getByText(/2 个窗口中，1 个跑赢/));
  expect(panel.getByText(/相邻窗口重叠/)).toBeVisible();
  await user.click(panel.getByRole("button", { name: /2023-12 · -3.98/ }));
  expect(panel.getByLabelText("比较区间")).toHaveValue("rolling_2023-12");
  expect(panel.getByText("2022-12-30 – 2023-12-29")).toBeVisible();
  expect(requests).toHaveBeenCalledTimes(1);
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

it("自选与独立试算带入已选本金，输入不写到地址，返回账本保留原档和年份", async () => {
  const requests = vi.fn(async () => Response.json({ ...carryFixture, comparison, budget: 10000 }));
  vi.stubGlobal("fetch", requests);
  const user = userEvent.setup();
  show("?mode=single&study=carry&capital=10000&interval=2024&index=000905.SH");
  expect(await screen.findByLabelText("初始资金")).toHaveValue("10000");
  await user.click(screen.getByRole("tab", { name: "目标价试算" }));
  const entry = screen.getByLabelText("可用预算（元）");
  expect(entry).toHaveValue("10000");
  await user.clear(entry);
  await user.type(entry, "42500");
  await user.click(screen.getByRole("tab", { name: "自选与扫描" }));
  expect(screen.getByLabelText("单笔预算（元）")).toHaveValue(42500);
  expect(screen.getByTestId("location")).not.toHaveTextContent("42500");
  await user.click(screen.getByRole("tab", { name: "单只滚动回测" }));
  expect(await screen.findByLabelText("初始资金")).toHaveValue("10000");
  expect(screen.getByLabelText("比较区间")).toHaveValue("2024");
  expect(screen.getByLabelText("对照指数")).toHaveValue("000905.SH");
  expect(requests).toHaveBeenCalledTimes(1);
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
