import { expect, test, type Page } from "@playwright/test";
import { carryBatch, carryFixture, scanBatch, singleFixture } from "../src/test/single-report";
import { comparison, startFixture, startPage } from "../src/test/opportunity-comparison";
import { mockApi, preferences } from "./fixtures";

const endpoint = "/api/research/opportunities/single";

function symbolPage(url: URL) {
  const source = { release_id: "sample", symbol: "600010.SH", name: "样例", market: "a_share",
    instrument_type: "stock", source: "tushare", kind: "bars", adjustment: "none", listing_board: "sse_main" };
  const date = url.searchParams.get("date") ?? "2024-01-02";
  return { json: {
    symbol: source.symbol, as_of: date + "T17:00:00+08:00", url: "/research/symbol?" + url.searchParams,
    bars: [{ date, open: 10, high: 11, low: 9, close: 9.95, volume: 100, amount: 1000 }],
    visible_rows: 1, releases: [source], sources: { bars: source }, warnings: [], daily_metrics: [], financial_indicators: [],
  } };
}

async function checkWidth(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
}

test("探索账户默认打开，续持、冻结日空仓榜和留段复核保留各自口径", async ({ page }, info) => {
  await preferences(page, "zh", info.project.name === "research" ? "dark" : "light");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === endpoint) return { json: url.searchParams.get("study") === "carry"
      ? carryFixture : { ...singleFixture, historical_passed: false } };
    if (url.pathname === "/api/data/catalog/symbol") return symbolPage(url);
  });
  await page.goto("/research/opportunities");
  await expect(page.getByText(/尚未正式验证/)).toBeVisible();
  await expect(page.getByRole("row", { name: /年化净收益/ })).toContainText("+12.34%");
  await expect(page.getByRole("row", { name: /夏普比率/ })).toContainText("0.567");
  await expect(page.getByRole("button", { name: /D · 连续分红/ })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "首次续持" }).click();
  await expect(page.getByText(/到期仍未确认止盈/)).toBeVisible();
  await expect(page).toHaveURL(/study=carry&date=2024-01-05/);
  await page.getByText(/冻结日空仓排名/).click();
  await expect(page.getByText(/不能另开仓/)).toBeVisible();
  await expect(page.getByText(/持仓账本/)).toContainText("¥10.50");
  await expect(page.getByText(/空仓示例/)).toContainText("¥10.45");
  await checkWidth(page);
  await page.getByRole("link", { name: /第 1 名/ }).click();
  await page.getByRole("link", { name: "返回原止盈复盘" }).click();
  await expect(page).toHaveURL(/study=carry&date=2024-01-05&watch=1/);
  await expect(page.getByText(/独立观察，未验证后续走势/)).toBeVisible();
  await page.getByRole("button", { name: /O · 市场转强/ }).click();
  await expect(page.getByText(/未通过历史检验/)).toBeVisible();
  await expect(page.getByText(/冻结日空仓排名/)).toHaveCount(0);
  await page.getByRole("button", { name: /D · 连续分红/ }).click();
  await expect(page.getByText(/尚未正式验证/)).toBeVisible();
  expect(wire.requests.filter(r => r.url.pathname === endpoint).map(r => r.url.search)).toEqual(["?study=carry&budget=50000", "?study=carry", ""]);
  expect(wire.writes()).toEqual([]);
});

test("本地 D 复排仅由用户启动，锁定四份发布并从日线返回原结果", async ({ page }, info) => {
  await preferences(page, "zh", info.project.name === "research" ? "light" : "dark");
  const path = "/api/research/opportunities/carry-scan";
  const wire = await mockApi(page, ({ url, body }) => {
    if (url.pathname === endpoint) return { json: carryFixture };
    if (url.pathname === path) return { json: carryBatch(Number(body.offset ?? 0)) };
    if (url.pathname === "/api/data/catalog/symbol") return symbolPage(url);
  });
  await page.goto("/research/opportunities?mode=single&study=carry&date=2024-01-05");
  await page.getByText(/冻结日空仓排名/).click();
  const panel = page.getByRole("region", { name: "D 本地复排" });
  const run = panel.getByRole("button", { name: "用本地最新数据复排" });
  await expect(run).toBeVisible();
  expect(wire.writes()).toEqual([]);
  await run.click();
  await expect(panel.getByText(/2025-04-16 · 假设空仓/)).toBeVisible();
  await expect(panel.getByText(/核对 81 只/)).toBeVisible();
  await expect(panel.getByText(/7 只候选，展示前 3 名/)).toBeVisible();
  await expect(panel.getByText(/空仓示例/)).toContainText("¥10.45");
  await checkWidth(page);
  await panel.getByRole("link", { name: /第 1 名/ }).click();
  await expect(page).toHaveURL(/date=2025-04-16/);
  await page.getByRole("link", { name: "返回原止盈复盘" }).click();
  await expect(panel.getByText(/核对 81 只/)).toBeVisible();
  await expect(page.getByText(/冻结日空仓排名 · 2024-01-10/)).toBeVisible();
  expect(wire.writes().map(r => r.url.pathname)).toEqual([path, path]);
  expect(wire.writes().map(r => r.body)).toEqual([{}, {
    as_of: "2025-04-16", offset: 80, releases: carryBatch(0).releases,
  }]);
});

test("空仓起步在窄屏保留本金与区间，独立加载记录并可重试", async ({ page }, info) => {
  await preferences(page, "zh", info.project.name === "research" ? "dark" : "light");
  await page.setViewportSize({ width: 360, height: 820 });
  let loads = 0;
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === endpoint) {
      const budget = Number(url.searchParams.get("budget")) || 5000;
      return { json: { ...carryFixture, budget, comparison: startFixture(budget) } };
    }
    if (url.pathname === endpoint + "/flat") {
      const budget = Number(url.searchParams.get("budget"));
      const period = url.searchParams.get("interval")!;
      const data = startPage(period, budget);
      return { json: ++loads === 1 ? { ...data, starts_sha256: "changed" } : data };
    }
  });
  await page.goto("/research/opportunities");
  const panel = page.getByRole("region", { name: "同期有效性复核" });
  const flat = panel.getByRole("button", { name: /区间初空仓/ });
  await expect(flat).toContainText("低于同期国债估算");
  await flat.click();
  await panel.getByLabel("比较区间").selectOption("2024");
  await expect(flat).toContainText("-2.10%");
  await expect(page).toHaveURL(/basis=flat/);
  await page.getByLabel("初始资金").selectOption("10000");
  await expect(flat).toContainText("¥10,000");
  await expect(flat).toHaveAttribute("aria-pressed", "true");
  await panel.getByText(/五档本金与同等市值对照/).click();
  await expect(panel.getByText("+0.76%")).toBeVisible();
  const balances = panel.getByRole("table", { name: "区间首日五档现金起步" });
  await expect(balances.getByRole("columnheader", { name: "费用" })).toHaveCount(1);
  expect(await balances.evaluate(el => el.parentElement!.scrollWidth <= el.parentElement!.clientWidth)).toBe(true);
  expect(loads).toBe(0);
  await panel.getByText(/核对空仓起步/).click();
  await expect(panel.getByRole("alert")).toContainText("区间记录无法核对");
  await panel.getByRole("button", { name: "重试" }).click();
  await expect(panel.getByRole("table", { name: "空仓起步交易记录" })).toContainText("600010.SH");
  await checkWidth(page);
  await page.reload();
  await expect(panel.getByLabel("比较区间")).toHaveValue("2024");
  await expect(flat).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByLabel("初始资金")).toHaveValue("10000");
  await panel.getByRole("button", { name: /连续账户/ }).click();
  await expect(panel.getByText(/核对空仓起步/)).toHaveCount(0);
  expect(loads).toBe(2);
  expect(wire.writes()).toEqual([]);
});

test("连续切换区间、指数和本金，复排指定日后从个股返回原比较", async ({ page }, info) => {
  await preferences(page, "zh", info.project.name === "research" ? "dark" : "light");
  const path = "/api/research/opportunities/carry-scan";
  const wire = await mockApi(page, ({ url, body }) => {
    if (url.pathname === endpoint) {
      const budget = Number(url.searchParams.get("budget")) || 5000;
      return { json: { ...carryFixture, comparison, budget, watch: { ...carryFixture.watch, budget } } };
    }
    if (url.pathname === path) return { json: { ...carryBatch(Number(body.offset ?? 0)), budget: body.budget, receipt: "dated" } };
    if (url.pathname === "/api/data/catalog/symbol") return symbolPage(url);
  });
  await page.goto("/research/opportunities");
  const balance = page.getByRole("combobox", { name: "初始资金" });
  const period = page.getByRole("combobox", { name: "比较区间" });
  const index = page.getByRole("combobox", { name: "对照指数" });
  await expect(balance).toHaveValue("50000");
  await page.getByText(/逐月看过去一年/).click();
  await page.getByRole("button", { name: /2023-12 · -3.98/ }).click();
  await expect(period).toHaveValue("rolling_2023-12");
  await period.selectOption("2024");
  await index.selectOption("000905.SH");
  await balance.selectOption("10000");
  await expect(page.getByRole("heading", { name: /¥10,000 起步/ })).toBeVisible();
  await expect(period).toHaveValue("2024");
  await expect(index).toHaveValue("000905.SH");
  await page.getByText(/核对区间内平仓/).click();
  await page.getByRole("table", { name: "区间平仓逐笔核对" }).getByRole("button", { name: "2024-01-02" }).click();
  await expect(page.getByLabel("复盘日期")).toHaveValue("2024-01-02");
  await page.getByRole("button", { name: "本地复排与空仓候选" }).click();
  const panel = page.getByRole("region", { name: "D 本地复排" });
  await panel.getByLabel("复排日期").fill("2025-04-16");
  expect(wire.writes()).toEqual([]);
  await panel.getByRole("button", { name: "按指定日复排" }).click();
  await expect(panel.getByText(/2025-04-16 · 假设空仓/)).toBeVisible();
  await checkWidth(page);
  await panel.getByRole("link", { name: /第 1 名/ }).click();
  await page.getByRole("link", { name: "返回原止盈复盘" }).click();
  await expect(balance).toHaveValue("10000");
  await expect(period).toHaveValue("2024");
  await expect(index).toHaveValue("000905.SH");
  await expect(panel.getByLabel("复排日期")).toHaveValue("2025-04-16");
  await expect(panel.getByText(/核对 81 只/)).toBeVisible();
  expect(wire.writes().map(r => r.body)).toEqual([{ as_of: "2025-04-16", budget: 10000 }, {
    as_of: "2025-04-16", budget: 10000, offset: 80, releases: carryBatch(0).releases,
  }]);
});

test("单只复盘从资金曲线定位持仓、比较评分并返回原日，不启动交易或扫描", async ({ page }, info) => {
  await preferences(page, "zh", info.project.name === "research" ? "dark" : "light");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === endpoint) return { json: singleFixture };
    if (url.pathname === "/api/data/catalog/symbol") return symbolPage(url);
  });
  await page.goto("/research/opportunities?mode=single&study=original");
  await expect(page.getByRole("tab", { name: "单只滚动回测" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByText(/一次只持有一只/)).toBeVisible();
  await expect(page.getByText(/缺少全新样本外检验/)).toBeVisible();
  await expect(page.getByText(/领先第二名 4.50 分/)).toBeVisible();
  await page.getByRole("button", { name: /查看首选 600010/ }).click();
  await expect(page.getByRole("region", { name: "逐日复盘" })).toBeFocused();
  await checkWidth(page);
  const slider = page.getByRole("slider", { name: "在资金曲线上选日期" });
  await slider.focus();
  await slider.press("ArrowRight");
  await expect(page).toHaveURL(/mode=single&study=original&date=2024-01-03/);
  await expect(page.getByText(/资金已占用/)).toBeVisible();
  await slider.press("End");
  await expect(page.getByText(/当日空仓/)).toBeVisible();
  await page.getByRole("button", { name: "上一次选股" }).click();
  await expect(page.getByText(/不改买第二名/)).toBeVisible();
  await page.getByText(/全部选股记录/).click();
  await page.getByRole("button", { name: "2024-01-02", exact: true }).click();
  await expect(page.getByText("+210.00 元")).toBeVisible();
  await checkWidth(page);
  const symbol = page.getByRole("link", { name: /第 1 名 600010/ });
  await expect(symbol).toHaveAttribute("href", singleFixture.trades[0].top[0].link);
  await symbol.click();
  await page.getByRole("link", { name: "返回原止盈复盘" }).click();
  await expect(page).toHaveURL(/mode=single&study=original&date=2024-01-02/);
  await expect(page.getByText(/估值拉开了最大差距/)).toBeVisible();
  await page.getByRole("tab", { name: "自选与扫描" }).click();
  await expect(page.getByRole("button", { name: "复盘这些股票" })).toBeVisible();
  await page.getByRole("tab", { name: "单只滚动回测" }).click();
  await expect(page.getByText(/一次只持有一只/)).toBeVisible();
  await expect(page).toHaveURL(/mode=single&study=original&date=2024-01-02/);
  await expect(page.getByRole("button", { name: /O · 市场转强/ })).toHaveAttribute("aria-pressed", "true");
  expect(wire.requests.filter(r => r.url.pathname === endpoint)).toHaveLength(1);
  await page.getByRole("button", { name: /D · 连续分红/ }).click();
  await expect(page.getByText(/当前服务未提供 D/)).toBeVisible();
  expect(wire.requests.filter(r => r.url.pathname === endpoint).map(r => r.url.search)).toEqual(["", "?study=carry&budget=50000"]);
  expect(wire.writes()).toEqual([]);
});

test("完整扫描后才揭示综合首位和试算目标，复盘锁定筛选日及三份发布", async ({ page }, info) => {
  await preferences(page, "zh", info.project.name === "research" ? "light" : "dark");
  const wire = await mockApi(page, ({ url, body }) => {
    if (url.pathname === "/api/data/catalog/symbol") return symbolPage(url);
    if (url.pathname !== "/api/research/opportunities") return;
    if (body.mode === "scan") return { json: scanBatch(Number(body.offset)) };
    return { json: { ...scanBatch(1), ranking: undefined } };
  });
  await page.goto("/research/opportunities?mode=scan");
  const first = page.getByRole("heading", { name: /本次扫描首位/ });
  await expect(page.getByText(/全部批次核对完成后/)).toBeVisible();
  await expect(first).toHaveCount(0);
  await page.getByRole("button", { name: "继续扫描余下股票" }).click();
  await expect(first).toHaveText(/600010.SH/);
  await expect(page.getByText(/不能套用单只回测方案 D 或 O/)).toBeVisible();
  await expect(page.getByText(/若下一开盘价等于收盘价/)).toHaveText(/10.45/);
  await expect(page.getByRole("link", { name: /第 1 名/ })).toHaveAttribute("href", scanBatch(1).rows[0].link);
  await expect(page.getByRole("article").first()).toContainText("000011.SZ");
  await checkWidth(page);
  await page.getByRole("link", { name: /第 1 名/ }).click();
  await page.getByRole("link", { name: "返回原止盈复盘" }).click();
  await expect(first).toHaveText(/600010.SH/);
  await page.getByRole("button", { name: "复盘首位股票" }).click();
  await expect(page.getByRole("button", { name: "用后续行情复核命中记录" })).toBeVisible();
  expect(wire.writes().map(r => r.body.mode)).toEqual(["scan", "scan", "study"]);
  expect(wire.writes()[2].body).toMatchObject({ symbols: ["600010.SH"], as_of: "2024-01-02",
    releases: ["sample", "ratios", "limits"], budget: 5000, target: 5, sessions: 10 });
});

test("English single-stock date links retain the selected ranking on narrow screens", async ({ page }, info) => {
  await preferences(page, "en", info.project.name === "research" ? "light" : "dark");
  const wire = await mockApi(page, ({ url }) => url.pathname === endpoint ? { json: singleFixture } : undefined);
  await page.goto("/research/opportunities?mode=single&date=2024-01-08");
  await expect(page.getByText("Opening gap")).toBeVisible();
  await expect(page.getByText(/was the only candidate/)).toBeVisible();
  await page.getByRole("button", { name: /Largest pool/ }).click();
  await expect(page.getByText(/Largest edge from Value/)).toBeVisible();
  await page.getByText(/Scoring, costs and earlier variants/).click();
  await expect(page.getByText("Fixture only")).toBeVisible();
  await expect(page.getByText("Value", { exact: false }).last()).toBeVisible();
  await checkWidth(page);
  expect(wire.writes()).toEqual([]);
});
