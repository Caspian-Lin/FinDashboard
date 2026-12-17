import { expect, test } from "@playwright/test";
import { mockApi, preferences, releaseId, runId } from "./fixtures";

const code = "000642.SZ";
const source = {
  release_id: releaseId, symbol: code, name: "测试银行", market: "a_share", instrument_type: "stock",
  source: "tushare", kind: "bars", adjustment: "qfq", start_date: "2024-01-01", end_date: "2024-01-30",
  version: "v1", quality_status: "passed", release_checksum: "a".repeat(64), listing_board: "szse_main",
};
const bars = Array.from({ length: 30 }, (_, index) => {
  const close = 12 + Math.sin(index / 2) + index / 20;
  return {
    date: "2024-01-" + String(index + 1).padStart(2, "0"),
    open: close + Math.cos(index / 2) / 2, high: close + 0.55, low: close - 0.55, close: +close.toFixed(2),
    volume: 21000000 + index * 230000, amount: 244134235.12, dif: Math.sin(index / 2) * 0.3,
    dea: Math.sin(index / 3) * 0.2, macd: Math.sin(index / 2) * 0.2, change: 0.0123,
  };
});

test("查股后从日线回看当时可见指标，复盘锁定运行并提供样例链接", async ({ page }, info) => {
  await preferences(page, "zh", info.project.name === "research" ? "dark" : "light");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/data/catalog/symbols") return { json: [source] };
    if (url.pathname === "/api/data/catalog/releases/" + releaseId) return { json: {
      ...source, dataset_kind: "bars", dataset_name: "日线", row_count: 30, symbol_count: 1, coverage_pct: 1,
    } };
    if (url.pathname.endsWith("/coverage")) return { json: { warnings: [], missing_preview: [], coverage_pct: 1 } };
    if (url.pathname.endsWith("/instruments") || url.pathname.endsWith("/references")) {
      return { json: { items: [], total: 0, offset: 0, limit: 20 } };
    }
    if (url.pathname === "/api/data/catalog/sample") return { json: {
      source, as_of: url.searchParams.get("as_of"), visible_rows: 29, rows: bars.slice(26, 29),
      fields: [{ key: "volume", label: "成交量", unit: "股", type: "double" }],
    } };
    if (url.pathname === "/api/data/catalog/symbol") {
      const day = url.searchParams.get("date") || "2024-01-30";
      const run = url.searchParams.get("run");
      const at = day + "T17:00:00+08:00";
      return { json: {
        symbol: code, as_of: at, run, url: "/research/symbol?" + url.searchParams, bars: bars.filter((bar) => bar.date <= day),
        visible_rows: 30, releases: [source], sources: { bars: source }, warnings: [],
        daily_metrics: [{ trade_date: day, available_at: at, pe_ttm: 11.5, turnover_rate: 0.0193, pb: 1.2 }],
        financial_indicators: [{ announcement_date: "2024-01-05", report_period: "2023-12-31", available_at: at, eps: 1.3 }],
      } };
    }
  });
  await page.goto("/");
  await page.getByRole("link", { name: "查股与复盘", exact: true }).first().click();
  await page.getByRole("searchbox", { name: "搜索代码或名称" }).fill("测试银行");
  await page.getByRole("link", { name: /测试银行/ }).click();
  await expect(page.getByText("1.93%")).toBeVisible();
  await expect(page.getByText("滚动市盈率", { exact: true })).toBeVisible();
  await expect(page.getByText(/报告期 2023-12-31/)).toBeVisible();
  const slider = page.getByRole("slider", { name: /MACD/ });
  await slider.focus();
  await slider.press("ArrowLeft");
  await expect(slider).toHaveAttribute("aria-valuenow", "29");
  await slider.press("Enter");
  await expect(page).toHaveURL(/date=2024-01-29/);
  await expect(page.getByText(/2024-01-29 · 可见于/)).toBeVisible();
  await expect(page.getByRole("link", { name: "止盈复盘" })).toHaveAttribute(
    "href", "/research/opportunities?mode=study&symbols=000642.SZ&date=2024-01-29",
  );
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.goto("/research/symbol?symbol=" + code + "&date=2024-01-29&run=" + runId);
  await expect(page.getByText(/运行决策时点/)).toBeVisible();
  await expect(page.getByText("按这天查看估值和财报")).toHaveCount(0);
  await expect(page.getByRole("link", { name: "止盈复盘" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "返回决策复盘" })).toHaveAttribute("href", /stage=orders&symbol=000642.SZ/);
  await expect(page.getByRole("link", { name: "来源与样例" })).toHaveAttribute("href", /as_of=2024-01-29T17/);
  await page.getByRole("link", { name: "来源与样例" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("样例与字段字典")).toBeVisible();
  await expect(dialog.getByRole("rowheader", { name: /成交量/ })).toBeVisible();
  if (info.project.name === "research") {
    await dialog.getByRole("button", { name: "样例 2" }).click();
    await expect(dialog.getByRole("columnheader", { name: "样例 2" })).toBeVisible();
  }
  await dialog.getByRole("link", { name: "返回标的复盘" }).click();
  await expect(page.getByText(/运行决策时点/)).toBeVisible();
  await expect(page).toHaveURL(/run=RR-/);
  expect(wire.writes()).toEqual([]);
});
