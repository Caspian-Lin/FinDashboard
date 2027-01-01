import { expect, test } from "@playwright/test";
import { quote5k, quote50k, quoteWithLots, reviewFixture } from "../src/test/target-quote";
import { mockApi, preferences } from "./fixtures";

const endpoint = "/api/research/opportunities";

test("卖价和预算不写进地址，五档对照只取一次且保留分母差异", async ({ page }, info) => {
  await preferences(page, "zh", info.project.name === "research" ? "dark" : "light");
  await page.setViewportSize({ width: 360, height: 820 });
  const wire = await mockApi(page, ({ url, body }) => {
    if (url.pathname === endpoint && body?.mode === "target") {
      return { json: quoteWithLots(Number(body.budget), Number(body.exit_cents)) };
    }
  });
  await page.goto("/research/opportunities?mode=target");
  await page.getByLabel("费用口径").selectOption("screen");
  await page.getByLabel("参考入场价（元）").fill("10.00");
  await page.getByLabel("假设卖价（元，选填）").fill("10.56");
  await page.getByRole("button", { name: "¥5,000" }).click();
  await page.getByRole("button", { name: "计算卖价" }).click();
  await expect(page.getByText(/按全部预算 4.03%/)).toContainText("还差 ¥0.13/股");
  await page.getByText(/整手预算区间/).click();
  const steps = page.getByRole("table", { name: "整手边界与预算收益" });
  await expect(steps).toContainText("¥5,010");
  await expect(steps).toContainText("5.08%");
  await expect(page.getByLabel("可用预算（元）")).toHaveValue("5000");
  await page.getByText("按相同入场价比较五档预算").click();
  const matrix = page.getByRole("table", { name: "五档预算与净目标" });
  await expect(matrix).toContainText("5.12%");
  for (const width of [320, 390, 768]) {
    await page.setViewportSize({ width, height: 820 });
    expect(await steps.evaluate(el => el.parentElement!.scrollWidth <= el.parentElement!.clientWidth &&
      [...el.querySelectorAll("tbody td")].every(c => c.scrollWidth <= c.clientWidth + 1))).toBe(true);
    expect(await matrix.evaluate(el => el.parentElement!.scrollWidth <= el.parentElement!.clientWidth &&
      [...el.querySelectorAll("tbody td")].every(c => c.scrollWidth <= c.clientWidth + 1))).toBe(true);
  }
  expect(wire.writes()).toHaveLength(1);
  expect(wire.writes()[0].body).toEqual({
    mode: "target", cost_model: "screen", entry_cents: 1000, exit_cents: 1056, target: 5, budget: 5000,
  });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.context().setOffline(true);
  try {
    await matrix.getByRole("button", { name: "查看 50000 元预算" }).click();
    await expect(steps).toContainText("¥50,065");
    await expect(page.getByText(/按全部预算 5.12%/)).toContainText("高出 ¥0.01/股");
    await expect(page.getByLabel("可用预算（元）")).toHaveValue("50000");
    await expect(page.getByRole("button", { name: "¥5万" })).toHaveAttribute("aria-pressed", "true");
    await page.getByRole("button", { name: "¥5,000" }).click();
    await expect(page.getByText(/按全部预算 4.03%/)).toBeVisible();
    await expect(matrix).toBeVisible();
    expect(wire.writes()).toHaveLength(1);
    await page.getByLabel("参考入场价（元）").fill("10.01");
    await expect(matrix).toHaveCount(0);
    await expect(page.getByText(/按全部预算 4.03%/)).toHaveCount(0);
  } finally {
    await page.context().setOffline(false);
  }
  expect(page.url()).not.toMatch(/budget|5000|1056|10\.56|exit_cents/);
});

test("a loss at the next lot is visible without changing the budget", async ({ page }) => {
  await preferences(page, "en", "dark");
  await page.setViewportSize({ width: 320, height: 800 });
  const wire = await mockApi(page, ({ url, body }) => {
    if (url.pathname === endpoint && body?.mode === "target") {
      return { json: quoteWithLots(Number(body.budget), Number(body.exit_cents)) };
    }
  });
  await page.goto("/research/opportunities?mode=target");
  await page.getByLabel("Cost model").selectOption("screen");
  await page.getByLabel("Entry (CNY)").fill("10");
  await page.getByLabel("Exit (CNY, optional)").fill("9.50");
  await page.getByLabel("Budget (CNY)", { exact: true }).fill("5000");
  await page.getByRole("button", { name: "Calculate", exact: true }).click();
  await page.getByText(/Budget range for this lot count/).click();
  const table = page.getByRole("table", { name: "Lot boundaries and return on budget" });
  await expect(table.getByRole("row", { name: /Current/ })).toContainText("¥-221.60");
  await expect(table.getByRole("row", { name: /Next lot/ })).toContainText("¥-274.50");
  await expect(page.getByLabel("Budget (CNY)", { exact: true })).toHaveValue("5000");
  expect(wire.writes()).toHaveLength(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("个股对比近期、较早与净达标，快捷改本金只重算费用，不刷新筛查", async ({ page }, info) => {
  await preferences(page, "zh", info.project.name === "research" ? "dark" : "light");
  const wire = await mockApi(page, ({ url, body }) => {
    if (url.pathname !== endpoint) return;
    if (body.mode === "target") return { json: quote50k };
    return { json: {
      as_of: "2024-02-05", start: "2020-01-02", total: 1, scanned: 1, next_offset: null,
      plan: body, releases: ["bars", "metrics", "execution"], missing: [], quality: [], age_days: 120,
      rows: [{
        name: "样例", symbol: "000001.SZ", price: 10, matched: true, blocked_by: [], one_lot: 1006,
        link: "/research/symbol?symbol=000001.SZ", history: { ...reviewFixture.all, states: {},
          up_rate: 0.4, touch_rate: 7 / 9, close_rate: 6 / 9, win_rate: 5 / 8 },
        target_review: reviewFixture, flat_open: quote5k, examples: [], adverse_paths: 9,
        worst_excursion: -0.14, hold_win_rate: 0.5,
      }],
    } };
  });
  await page.goto("/research/opportunities?mode=study&symbols=000001&date=2024-02-05");
  const stock = page.getByRole("article");
  await expect(stock.getByText(/按此卖出净收益/)).toContainText("4.43%");
  await expect(stock.getByText(/按此卖出净收益/)).toContainText("10.56");
  await expect(stock.getByText(/按此卖出净收益/)).toContainText("10.69");
  await expect(stock.getByText(/2 笔退出中有 0 笔达标/)).toBeVisible();
  await expect(stock.getByText(/平均净收益差/)).toContainText("-3.00 个百分点");
  await expect(stock.getByRole("row", { name: /净达标率/ })).toContainText("66.67%");
  await expect(stock.getByRole("row", { name: /沪深 300/ })).toContainText("-4.00 · 0/2");
  await expect(stock.getByRole("row", { name: /3 个月国债/ })).toContainText("覆盖 1/2");
  await stock.getByText(/调整入场价/).click();
  await expect(stock.getByRole("status")).toContainText("¥10.56");
  await stock.getByRole("button", { name: "¥5万" }).click();
  await expect(stock.getByRole("status")).toContainText("¥10.54");
  await expect(stock.getByRole("status")).toContainText("4,900 股");
  await expect(stock.getByRole("status")).toContainText("剩余现金 ¥936.30");
  await expect(page.getByRole("heading", { name: /历史筛查/ })).toContainText("¥5000");
  expect(page.url()).not.toContain("budget");
  expect(wire.writes().map(request => request.body.mode)).toEqual(["study", "target"]);
  expect(wire.writes()[1].body).toEqual({ mode: "target", cost_model: "screen", entry_cents: 1000, target: 5, budget: 50000 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("independent calculation works without stock data and clears old outputs on edit", async ({ page }) => {
  await preferences(page, "en", "light");
  const wire = await mockApi(page, ({ url }) => url.pathname === endpoint ? { json: quote5k } : undefined);
  await page.goto("/research/opportunities?mode=explore");
  await page.getByText("Calculate break-even and net targets").click();
  await expect(page.getByLabel("Budget (CNY)", { exact: true }).first()).toHaveValue("50000");
  await page.getByRole("group", { name: "Budget presets" }).first().getByRole("button", { name: "¥5,000" }).click();
  await page.getByLabel("Entry (CNY)").fill("10.00");
  expect(wire.writes()).toHaveLength(0);
  await page.getByRole("button", { name: "Calculate", exact: true }).click();
  await expect(page.getByText("Minimum for 5% net on invested")).toBeVisible();
  await expect(page.getByText("Minimum for 5% net on budget")).toBeVisible();
  await expect(page.getByText("¥10.69", { exact: true })).toBeVisible();
  await expect(page.getByText("¥10.56", { exact: true })).toBeVisible();
  await page.getByLabel("Entry (CNY)").fill("10.005");
  await expect(page.getByText("¥10.56", { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Calculate", exact: true }).click();
  await expect(page.getByText(/up to two decimals/)).toBeVisible();
  expect(wire.writes().map(request => request.body.mode)).toEqual(["target"]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("后续价与原日证据分开，未提交的新日期不会沿用旧日试算", async ({ page }) => {
  await preferences(page, "zh", "light");
  const wire = await mockApi(page, ({ url, body }) => {
    if (url.pathname !== endpoint) return;
    const day = String(body.as_of);
    const progress = {
      basis: "daily_postcheck", filled: false, as_of: day, state: "awaiting_open",
      entry_day: null, checked_sessions: 0, touch: null, confirmation: null, trigger: null,
      reference_day: null, reference_open: null, blocked_at: null, blocked_by: null,
    };
    const follow = body.follow_until ? {
      status: "pending", entry: 10, target: 10.5, touch: null, confirmation: null, exit_day: null, net: null, hold: null,
      observed: { ...progress, as_of: "2024-02-19", entry_day: "2024-02-06", state: "exit_reference",
        checked_sessions: 3, touch: "2024-02-07", confirmation: "2024-02-08", trigger: "confirmation",
        reference_day: "2024-02-19", reference_open: 10.45 },
    } : null;
    return { json: {
      as_of: day, start: "2020-01-02", total: 1, scanned: 1, next_offset: null, age_days: 40,
      plan: body, releases: ["bars", "metrics", "execution"], quality: [], missing: [],
      follow_until: follow?.observed.as_of, rows: [{
        name: "样例", symbol: "000001.SZ", price: 10, matched: true, blocked_by: [], one_lot: 1006,
        link: "/research/symbol?symbol=000001.SZ", history: { total: 1, closed: 0, states: {}, paths: 0 },
        examples: [{ day, status: "awaiting_open", entry: null, target: null, shares: 0, observed: progress }],
        flat_open: follow ? undefined : quote5k, follow, adverse_paths: 0,
      }],
    } };
  });
  await page.goto("/research/opportunities?mode=study&symbols=000001&date=2024-02-05");
  const stock = page.getByRole("article");
  await expect(stock.getByText(/按此卖出净收益/)).toBeVisible();
  const date = page.locator('input[name="date"]');
  await date.fill("2024-03-01");
  await expect(page.getByText(/已隐藏上次结果/)).toBeVisible();
  await expect(stock).toHaveCount(0);
  await date.fill("2024-02-05");
  await expect(stock).toBeVisible();
  expect(wire.writes()).toHaveLength(1);
  await page.getByRole("button", { name: "用后续行情复核命中记录" }).click();
  await expect(stock.getByRole("group", { name: "截至当日的观察进度" })).toContainText("退出开盘参考 2024-02-19 · ¥10.45");
  await expect(stock.getByText(/盘中触价 2024-02-07/)).toContainText("收盘确认 2024-02-08");
  await expect(stock.getByText(/尚无完整配对/)).toBeVisible();
  await expect(stock.getByText(/扣费后达到目标|扣费后未达目标/)).toHaveCount(0);
  await stock.getByText(/最近的观察记录/).click();
  await expect(stock.getByRole("listitem")).toContainText("截至 2024-02-05 · 尚无入场日行情");
  await expect(stock.getByRole("listitem")).not.toContainText("2024-02-19");
  expect(wire.writes().map(request => request.body.mode)).toEqual(["study", "study"]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("full budget and outlay use the same paired cases without a new lookup", async ({ page }) => {
  await preferences(page, "en", "light");
  const period = { ...reviewFixture.recent, on_budget: {
    confirmed_met: 0, met: 0, met_rate: 0, mean_net: -0.048, mean_hold: -0.024,
    mean_delta: -0.024, worst_net: -0.064, mean_unspent: 0.20,
    comparisons: {
      market: { paired: 2, mean: -0.02, excess: -0.028, beats: 0 },
      demand: { paired: 2, mean: 0.0001, excess: -0.0481, beats: 0 },
      treasury: { paired: 1, mean: null, excess: null, beats: null },
    },
  } };
  const trade = { status: "closed", shares: 300, entry: 16.02, target: 16.83, exit_day: "2024-02-08",
    invested: 4815.806, net: 245.042 / 4815.806, hold: 167.198 / 4815.806,
    budget_return: 245.042 / 5000, budget_hold: 167.198 / 5000, budget_met: false };
  const wire = await mockApi(page, ({ url, body }) => url.pathname !== endpoint ? undefined : { json: {
    as_of: period.end, start: period.start, total: 1, scanned: 1, next_offset: null, follow_until: "2024-02-29",
    plan: body, releases: ["bars", "metrics", "execution"], quality: [], missing: [], age_days: 40,
    rows: [{ symbol: "000001.SZ", price: 16, matched: true, blocked_by: [], one_lot: 1606.6,
      link: "/research/symbol?symbol=000001.SZ", history: { ...period, states: {} }, examples: [],
      target_review: { ...reviewFixture, budget: 5000, all: period, recent: period, earlier: null },
      adverse_paths: 3, follow: trade,
    }],
  } });
  await page.goto("/research/opportunities?mode=study&symbols=000001&date=2024-02-05&releases=bars,metrics,execution&through=latest");
  const stock = page.getByRole("article");
  await expect(stock.getByText(/Entry outlay ¥4,815/)).toContainText("5.09% Met");
  await expect(stock.getByText(/Full budget ¥5,000/).filter({ hasText: /Missed/ })).toContainText("4.90% Missed");
  await stock.getByRole("combobox", { name: "Return basis" }).selectOption("budget");
  await expect(stock.getByRole("row", { name: /Avg. net/ })).toContainText("-4.80%");
  await expect(stock.getByRole("row", { name: /CSI 300/ })).toContainText("-2.80 · 0/2");
  await expect(stock.getByRole("row", { name: /Avg. idle/ })).toContainText("20.00%");
  expect(wire.writes().map(request => request.body.mode)).toEqual(["study"]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});
