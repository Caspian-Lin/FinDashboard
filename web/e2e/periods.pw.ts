import { expect, test } from "@playwright/test";
import { capitalReview } from "../src/test/capital-review";
import { evidenceRun, failedJob, jobId, mockApi, preferences, releaseId, runId, stamp, topicId } from "./fixtures";

const row = (start: string, end: string, net: number, benchmark: number) => ({
  status: "completed", requested_start: start, requested_end: end, anchor_date: start,
  observed_start: start, observed_end: end, observations: 242, net_return: net, benchmark_return: benchmark,
  excess_return: net - benchmark, max_drawdown: 0.174, cash_returns: { demand: 0.001, treasury: 0.014 },
});

const comparison = {
  schema_version: "performance_v1", run_id: runId, cash_reference: "cn_cash_v1",
  period: row("2023-12-29", "2026-02-13", 0.09, 0.11),
  years: [row("2024-01-01", "2024-12-31", 0.11, 0.02), row("2025-01-01", "2025-12-31", 0.01, 0.06),
    row("2026-01-01", "2026-02-13", -0.03, 0.03)],
  trailing_12m: row("2025-02-13", "2026-02-13", -0.02, 0.08),
  previous_12m: row("2024-02-13", "2025-02-13", 0.13, 0.04),
  benchmark: { status: "available", symbol: "000300.SH", source: "frozen_symbol", reason: null,
    release_id: releaseId, observations: 511 },
};

const historical = {
  id: 777, strategy: "ma_cross", start: "2023-12-29", end: "2026-02-13", created_at: stamp, params: {},
  selection: { enabled: false, dataset_versions: {} }, symbols: ["510300.SH"], capital: "5000", adjust: "qfq",
  benchmark_config: { symbol: "000300.SH", equal_weight_universe: true },
  fee_assumptions: { commission_rate: "0.0003", commission_min: "5", stamp_tax_rate: "0", slippage_bps: "5" },
  metrics: { final_equity: "5450", total_return: 0.09, annualized_return: 0.04, max_drawdown: -0.174,
    sharpe_ratio: 0.19, sharpe_rf0: 0.52, risk_free_annual: 0.03, win_rate: null, turnover: 0.98, trade_count: 14,
    benchmark_return: 0.11, excess_return: -0.02, benchmark_source: "explicit_symbol:000300.SH" },
  selection_snapshots: [{
    decision_at: stamp, business_date: "2023-12-28", effective_date: "2023-12-29",
    status: "published", skip_reason: null, checksum: "summary", selected_symbol_count: 17,
  }], factor_version: "v1", fills: [], equity_curve: [
    { date: "2023-12-29", equity: 5000, benchmark: 5000 },
    { date: "2026-02-13", equity: 5450, benchmark: 5550 },
  ], performance: { ...comparison, run_id: 777 },
};

test("已完成运行按需读取三档可执行性，受阻日期能回到当日账本", async ({ page }, info) => {
  await preferences(page, "zh", info.project.name === "research" ? "dark" : "light");
  await page.setViewportSize({ width: 375, height: 815 });
  const diagnostics = "/api/research/diagnostics/" + runId;
  const checksum = "checked-result";
  let checks = 0;
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/research/runs/" + runId) return { json: {
      ...evidenceRun, status: "completed", result_checksum: checksum,
      result: { ...evidenceRun.result, equity_curve: historical.equity_curve.map(p => ({
        trade_date: p.date, equity: String(p.equity),
      })) },
    } };
    if (url.pathname === diagnostics + "/interval") {
      if (url.searchParams.get("view") === "capital") {
        checks++;
        return { json: capitalReview(runId, "2023-12-29", "2026-02-13", checksum) };
      }
      return { json: { ...comparison, provenance: { result_checksum: checksum } } };
    }
    if (url.pathname === diagnostics + "/day") return { json: {
      trade_date: url.searchParams.get("trade_date") ?? "2026-02-13", ledger_available: false,
      ledger: null, decision: null, on_decision_date: false, stage: "orders", stage_recorded: false,
    } };
  });
  await page.goto("/research/runs?run=" + runId + "&tab=report");
  const button = page.getByText(/资金能否买到目标组合/);
  await expect(button).toBeVisible();
  expect(checks).toBe(0);
  await button.click();
  const table = page.getByRole("table", { name: "同一目标的三档资金可行性" });
  await expect(table).toBeVisible();
  expect(await table.evaluate(el => el.parentElement!.scrollWidth <= el.parentElement!.clientWidth)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await table.getByRole("button", { name: /2023-12-29/ }).click();
  await expect(page).toHaveURL(/date=2023-12-29/);
  await expect.poll(() => wire.requests.some(({ url }) => url.pathname === diagnostics + "/day" &&
    url.searchParams.get("trade_date") === "2023-12-29")).toBe(true);
  expect(checks).toBe(1);
  expect(wire.writes()).toEqual([]);
});

test("a completed run links back to its topic and drills from a year to the daily ledger", async ({ page }) => {
  await preferences(page, "zh", "dark");
  const runPath = "/api/research/runs/" + runId;
  const diagnostics = "/api/research/diagnostics/" + runId;
  let online = false;
  let reads = 0;
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === runPath) return { json: {
      ...evidenceRun, result: { strategy_return: 0.09, benchmark_return: 0.11, excess_return: -0.02,
        benchmark_symbol: "000300.SH", equity_curve: historical.equity_curve.map(p => ({
          trade_date: p.date, equity: String(p.equity),
        })) },
    } };
    if (url.pathname === diagnostics + "/interval") {
      reads++;
      expect(url.searchParams.get("view")).toBe("performance");
      expect(url.searchParams.get("end")).toBe("2026-02-13");
      if (url.searchParams.get("start") === "2026-01-01") return { json: {
        ...comparison, period: comparison.years[2], years: [comparison.years[2]],
        trailing_12m: { status: "unsupported", reason: "short_history" },
        previous_12m: { status: "unsupported", reason: "short_history" },
      } };
      expect(url.searchParams.get("start")).toBe("2023-12-29");
      return !online ? { status: 503, json: { detail: "temporarily_unavailable" } } : { json: comparison };
    }
    if (url.pathname === diagnostics + "/day") return { json: {
      trade_date: url.searchParams.get("trade_date") ?? "2026-02-13", ledger_available: false,
      stage_recorded: false, ledger: null, decision: null, projection: null,
    } };
  });
  await page.goto("/research/runs?" + new URLSearchParams({ run: runId, topic: topicId }));
  await expect(page.getByRole("link", { name: /返回课题/ })).toHaveAttribute("href", "/research/topics?topic=" + topicId + "&section=runs");
  await expect(page.getByRole("link", { name: releaseId })).toHaveAttribute("href",
    "/data?release=" + releaseId + "&fromRun=" + runId + "&topic=" + topicId);
  await page.getByRole("button", { name: "按年对照基准与现金" }).click();
  await expect(page.getByRole("button", { name: "重新核对" })).toBeInViewport();
  online = true;
  const attempts = reads;
  await page.getByRole("button", { name: "重新核对" }).click();
  const panel = page.getByRole("region", { name: "同期表现" });
  await expect(panel.getByText(/再前 12 个月领先/)).toBeVisible();
  await expect(panel.getByText("-10.00", { exact: true })).toBeVisible();
  await panel.getByRole("combobox", { name: "现金参照" }).selectOption("treasury");
  await expect(panel.getByText("-3.40", { exact: true })).toBeVisible();
  await panel.getByRole("button", { name: /逐年对照/ }).click();
  await expect(panel.getByRole("button", { name: "复盘 2024-12-31" })).toBeVisible();
  expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await page.getByText(/复核其他区间/).click();
  await page.getByLabel("复核开始日").fill("2026-02-13");
  await page.getByRole("button", { name: "核对区间", exact: true }).click();
  await expect(page.getByText(/结束日应晚于开始日/)).toBeVisible();
  expect(reads).toBe(attempts + 1);
  await page.getByLabel("复核开始日").fill("2026-01-01");
  await page.getByRole("button", { name: "核对区间", exact: true }).click();
  await expect(panel.getByText("样本未满 12 个月")).toBeVisible();
  await expect(panel.getByRole("combobox")).toHaveValue("treasury");
  await expect(page).toHaveURL(/period_from=2026-01-01/);
  await page.getByRole("button", { name: "恢复全期" }).click();
  await panel.getByRole("button", { name: "复盘 2024-12-31" }).click();
  await expect(page).toHaveURL(/date=2024-12-31/);
  await expect.poll(() => wire.requests.some(({ url }) => url.pathname === diagnostics + "/day" &&
    url.searchParams.get("trade_date") === "2024-12-31")).toBe(true);
  expect(reads).toBe(attempts + 2);
  expect(wire.writes()).toEqual([]);
});

test("a backtest job reloads without submitting, preserves fees and uses the archived comparison", async ({ page }) => {
  await preferences(page, "en", "light");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/jobs/" + jobId) return { json: {
      ...failedJob, status: "succeeded", kind: "backtest_run", result_ref: "777",
    } };
    if (url.pathname === "/api/backtest/strategies") return { json: [
      { kind: "ma_cross", name: "Moving average", params: [], supports_backtest: true },
    ] };
    if (url.pathname === "/api/backtest/history/777") {
      expect(url.searchParams.get("include_performance")).toBe("true");
      expect(url.searchParams.get("selection_snapshots")).toBe("summary");
      return { json: historical };
    }
  });
  await page.goto("/backtest?job=" + jobId);
  await expect(page).toHaveURL(/history=777/);
  await page.reload();
  const panel = page.getByRole("region", { name: "Period comparison" });
  await expect(panel.getByText("-10.00", { exact: true })).toBeVisible();
  await expect(page.getByText("17 symbols", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Review configuration" }).click();
  await expect(page.getByLabel("Benchmark symbol (optional)")).toHaveValue("000300.SH");
  await expect(page.getByText(/in commissions/)).toBeVisible();
  const config = await page.getByRole("heading", { name: "Backtest Configuration" }).boundingBox();
  const preview = await page.getByRole("button", { name: "Preview Exploratory Backtest" }).boundingBox();
  expect(config && preview && (config.x + config.width <= preview.x ||
    config.y + config.height <= preview.y)).toBe(true);
  await page.getByLabel("Benchmark symbol (optional)").fill("AAA BBB");
  await expect(page.getByRole("button", { name: "Preview Exploratory Backtest" })).toBeDisabled();
  await page.getByLabel("Benchmark symbol (optional)").fill("000300.SH");
  await expect(page.getByRole("button", { name: "Preview Exploratory Backtest" })).toBeEnabled();
  await panel.getByRole("button", { name: /Compare 3/ }).click();
  await expect(page).toHaveURL(/annual=1/);
  expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  expect(await page.locator("[data-master-detail]").evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  expect(wire.writes()).toEqual([]);
});
