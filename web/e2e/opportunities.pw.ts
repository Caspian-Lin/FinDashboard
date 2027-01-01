import { expect, test } from "@playwright/test";
import { mockApi, preferences } from "./fixtures";

test("historical follow-up pins the original date and never requests an order", async ({ page }) => {
  await preferences(page, "zh", "light");
  const releases = ["bars-one", "metrics-two", "execution-three"];
  const day = "2024-02-05";
  const endpoint = "/api/research/opportunities";
  const wire = await mockApi(page, ({ url, body }) => {
    if (url.pathname === "/api/data/catalog/symbol") {
      const source = { release_id: releases[0], symbol: "000001.SZ", name: "样例", market: "a_share",
        instrument_type: "stock", source: "tushare", kind: "bars", adjustment: "none", listing_board: "szse_main" };
      return { json: { symbol: source.symbol, as_of: day + "T17:00:00+08:00", url: "/research/symbol?" + url.searchParams,
        bars: [{ date: day, open: 10, high: 11, low: 9, close: 10, volume: 100, amount: 1000 }],
        visible_rows: 1, releases: [source], sources: { bars: source }, warnings: [], daily_metrics: [], financial_indicators: [] } };
    }
    if (url.pathname !== endpoint) return;
    const follow = body.follow_until ? {
      status: "closed", entry: 10.01, target: 10.52, touch: "2024-02-07",
      confirmation: "2024-02-08", exit_day: "2024-02-19", net: -0.02, hold: -0.03,
    } : null;
    return { json: {
      rows: [{
        symbol: "000001.SZ", name: "样例", link: "/research/symbol?symbol=000001.SZ&date=" + day,
        matched: true, blocked_by: [], price: 10, pe: 15, pb: 1, one_lot: 1006,
        ret5: -0.09, risk: 0.02, turnover: 0.01, examples: [], follow,
        history: { total: 1, paths: 0, closed: 0, win_rate: null, up_rate: null, touch_rate: null, close_rate: null },
        adverse_paths: 0,
      }],
      link: "/research/opportunities?mode=study&symbols=000001.SZ&date=" + day + (follow ? "&through=2024-02-29" : ""),
      plan: body, missing: [], releases, quality: ["warnings"], total: 1, scanned: 1, next_offset: null,
      start: "2020-01-02", as_of: day, age_days: 500, follow_until: follow && "2024-02-29",
    }};
  });
  await page.goto("/research/opportunities?mode=study&symbols=000001&date=" + day);
  await expect(page.getByText(/试算目标价/)).toContainText("10.50");
  await page.getByRole("button", { name: "用后续行情复核命中记录" }).click();
  await expect(page.getByText(/查看后续/)).toContainText("2024-02-29");
  await expect(page.getByText(/试算目标价|等待下一开盘/)).toHaveCount(0);
  await expect(page.getByText(/参考开盘/)).toContainText("10.52");
  await expect(page.getByText(/^退出日 2024-02-19/)).toContainText("净收益目标 5%");
  await expect(page.getByText(/^含费投入 ·/, { exact: false })).toContainText("-2.00% 未达标");
  await expect(page.getByText(/^含费投入 ·/)).toContainText("持有到期 -3.00%");
  await expect(page.getByRole("link", { name: /日线与财务/ })).toHaveAttribute("href", /date=2024-02-05/);
  expect(page.url()).not.toContain("budget");
  expect(wire.writes().map(r => r.url.pathname)).toEqual([endpoint, endpoint]);
  expect(wire.writes()[1].body).toMatchObject({ mode: "study", releases, as_of: day, follow_until: "latest" });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.getByRole("link", { name: /日线与财务/ }).click();
  await page.getByLabel("查看截至").fill("2024-02-06");
  await expect(page).toHaveURL(/date=2024-02-06/);
  await page.getByRole("button", { name: "最新", exact: true }).click();
  await expect(page).not.toHaveURL(/date=/);
  await page.getByRole("link", { name: "返回原止盈复盘" }).click();
  await expect(page).toHaveURL(/through=2024-02-29/);
  await expect(page.getByText(/参考开盘/)).toContainText("10.52");
});

test("自定预算的历史案例保留原发布与原方案，切换日线缺数仍可返回", async ({ page }) => {
  await preferences(page, "zh", "light");
  const releases = ["raw-v1", "values-v8", "limits-v2"];
  const endpoint = "/api/research/opportunities";
  const date = "2024-02-05";
  const wire = await mockApi(page, ({ url, body }) => {
    if (url.pathname === "/api/data/catalog/symbol") {
      if (url.searchParams.get("release") === "raw-v2") return { status: 404, json: { detail: "release_missing" } };
      const source = { release_id: "raw-v1", symbol: "000001.SZ", name: "样例", market: "a_share",
        instrument_type: "stock", source: "tushare", kind: "bars", adjustment: "none", listing_board: "szse_main" };
      return { json: { symbol: source.symbol, as_of: "2024-01-03T17:00:00+08:00", url: "/research/symbol?" + url.searchParams,
        bars: [{ date: "2024-01-03", open: 10, high: 11, low: 9, close: 10, volume: 100, amount: 1000 }],
        visible_rows: 1, releases: [source, { ...source, release_id: "raw-v2" }], sources: { bars: source },
        warnings: [], daily_metrics: [], financial_indicators: [] } };
    }
    if (url.pathname !== endpoint) return;
    const link = "/research/opportunities?mode=study&symbols=000001.SZ&date=" + date +
      "&releases=" + releases.join(",") + "&sessions=5&target=10";
    return { json: {
      rows: [{ symbol: "000001.SZ", name: "样例", link: "/research/symbol?symbol=000001.SZ&date=" + date,
        matched: false, blocked_by: ["pe"], price: 10, pe: 26, pb: 1, one_lot: 1006, ret5: -0.09, risk: 0.02, turnover: 0.01,
        examples: [{ day: "2024-01-03", status: "closed", entry_day: "2024-01-04", shares: 4900, entry: 10,
          target: 11, exit_day: "2024-01-11", exit_price: 10.5, net: 0.04, hold: 0.04 }],
        history: { total: 1, paths: 1, closed: 1, win_rate: 1, up_rate: 1, touch_rate: 0, close_rate: 0 }, adverse_paths: 0 }],
      link, plan: body, missing: [], releases, quality: [], total: 1, scanned: 1, next_offset: null,
      start: "2020-01-02", as_of: date, age_days: 500, follow_until: null,
    }};
  });
  await page.goto("/research/opportunities?mode=explore");
  await page.getByLabel(/股票代码，最多/).fill("000001");
  await page.getByLabel(/截至日，默认/).fill(date);
  await page.getByLabel("单笔预算（元）").fill("51234");
  await page.getByRole("combobox", { name: "交易日", exact: true }).selectOption("5");
  await page.getByLabel("止盈试算（%）").fill("10");
  await page.getByRole("button", { name: "复盘这些股票" }).click();
  await page.getByText(/最近的观察记录/).click();
  await page.getByRole("link", { name: "2024-01-03" }).click();
  await page.getByRole("combobox", { name: "日线发布" }).selectOption("raw-v2");
  await expect(page.getByRole("link", { name: "重新查股" })).toBeVisible();
  await page.getByRole("link", { name: "返回原止盈复盘" }).click();
  await expect(page.getByRole("heading", { name: /历史筛查/ })).toContainText("¥51234 · 5 个交易日 · +10%");
  expect(page.url()).not.toContain("51234");
  expect(wire.writes().at(-1)?.body).toMatchObject({ as_of: date, target: 10, sessions: 5, budget: 51234, releases });
});
