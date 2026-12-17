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
  await expect(page.getByText(/^退出日 2024-02-19/)).toContainText("-2.00%");
  await expect(page.getByRole("link", { name: /日线与财务/ })).toHaveAttribute("href", /date=2024-02-05/);
  expect(page.url()).not.toContain("budget");
  expect(wire.writes().map(r => r.url.pathname)).toEqual([endpoint, endpoint]);
  expect(wire.writes()[1].body).toMatchObject({ mode: "study", releases, as_of: day, follow_until: "latest" });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.getByRole("link", { name: /日线与财务/ }).click();
  await page.getByRole("link", { name: "返回原止盈复盘" }).click();
  await expect(page).toHaveURL(/through=2024-02-29/);
  await expect(page.getByText(/参考开盘/)).toContainText("10.52");
});
