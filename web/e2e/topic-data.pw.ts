import { expect, test } from "@playwright/test";
import { evidenceRun, jobId, mockApi, preferences, releaseId, runId, stamp, topicId } from "./fixtures";

const symbol = "600001.SH";
const release = {
  release_id: releaseId, source: "tushare", version: "v2", dataset: "bars", dataset_kind: "bars",
  dataset_name: "合成日线", quality_status: "passed", start_date: "2024-01-02", end_date: "2024-02-29",
  adjustment: "qfq", symbol_count: 1, row_count: 39, coverage_pct: 0.975, published_at: stamp,
  release_checksum: "1".repeat(64),
  denominator: "expected_sessions", expected_sessions: 40, missing_sessions: 1,
  symbols_with_gaps: 1, warnings: [], ready: true,
};
const coverage = {
  topic_id: topicId,
  releases: [release],
  coverage: { release_count: 1, dataset_count: 1, resolved_by: "refs", warnings: [] },
  gaps: [{ ...release, reason: "coverage_gap", message: "1 missing record" }],
  next_step: "fix_gaps",
};
const run = {
  topic_id: topicId, run_id: runId, link_id: 1, goal_version: "v1", run_status: "completed", state: "succeeded",
  job_id: jobId, manifest_checksum: "f".repeat(64), result_checksum: "a".repeat(64), created_at: stamp,
};

test("navigate from a topic to a gap and a frozen report without starting work", async ({ page }, info) => {
  const mobile = info.project.name === "research";
  await preferences(page, "zh", mobile ? "light" : "dark");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === `/api/data/catalog/topics/${topicId}/coverage`) return { json: coverage };
    if (url.pathname === `/api/data/catalog/releases/${releaseId}`) return { json: release };
    if (url.pathname.endsWith("/coverage")) return { json: release };
    if (url.pathname.endsWith("/references")) return { json: { items: [] } };
    if (url.pathname.endsWith("/instruments")) return { json: {
      items: [{ ...release, code: symbol, name: "样例股票", issues: [] }], total: 1,
    } };
    if (url.pathname === `/api/research/topics/${topicId}/runs`) return { json: { items: [run] } };
    if (url.pathname === "/api/research/topics/source") return { json: { status: "matched" } };
    if (url.pathname === "/api/research/topics/memories") return { json: { items: [], has_more: false } };
  });
  await page.goto(`/research/topics?topic=${topicId}&section=data`);
  await page.getByRole("link", { name: "定位缺失标的" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("checkbox", { name: "仅看缺口" })).toBeChecked();
  await expect(dialog.getByRole("link", { name: "用这份行情准备策略" })).toHaveAttribute(
    "href", "/research/strategy?" + new URLSearchParams({ topic: topicId, release: releaseId, checksum: release.release_checksum }),
  );
  await expect(dialog.getByText(/样例股票/)).toBeInViewport();
  await expect.poll(() => dialog.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  await expect(dialog).not.toContainText("样例与字段字典");
  expect(wire.requests.find(({ url }) => url.pathname.endsWith("/instruments"))?.url.searchParams.get("missing_only")).toBe("true");
  await page.keyboard.press("Escape");
  await page.getByRole("link", { name: /返回课题/ }).click();
  await expect(page).toHaveURL(`/research/topics?topic=${topicId}&section=data`);
  const sections = page.getByRole("navigation", { name: "课题内容" });
  await sections.getByRole("link", { name: "回测" }).click();
  await expect(page.getByRole("link", { name: "查看报告" })).toHaveAttribute(
    "href", `/research/runs?run=${runId}&tab=report&topic=${topicId}`,
  );
  await page.getByRole("button", { name: "研究记忆", exact: true }).click();
  await page.getByRole("button", { name: "课题与轮次" }).click();
  await expect(sections.getByRole("link", { name: "回测" })).toHaveAttribute("aria-current", "page");
  await page.getByRole("button", { name: "引用到新轮次" }).click();
  await expect(page.getByRole("heading", { name: "追加轮次，保留本次结果" })).toBeInViewport();
  await expect(page.getByLabel("产物ID1")).toHaveValue(runId);
  await expect(page.getByText(/冻结输入校验和/)).toContainText(run.manifest_checksum);
  await expect(page.getByText(/自动来源核验/)).toBeVisible();
  expect(wire.requests.find(({ url }) => url.pathname.endsWith("/source"))?.url.searchParams.get("checksum")).toBe(run.manifest_checksum);
  expect(wire.writes()).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("screen and carry require distinct releases, and backfill only previews their stock subset", async ({ page }, info) => {
  const carry = info.project.name === "research";
  if (carry) await page.setViewportSize({ width: 360, height: 780 });
  const opportunity = carry ? "carry" : "screen";
  const original = carry ? "/research/opportunities?mode=single&study=carry&capital=50000&watch=1"
    : "/research/opportunities?mode=study&symbols=" + symbol + "&sessions=20&target=8&date=2026-09-30";
  await preferences(page, "zh", carry ? "light" : "dark");
  await page.addInitScript((origin) => {
    if (location.pathname === "/data") history.replaceState({ usr: origin, key: "origin", idx: 0 }, "");
  }, { opportunity: original, budget: 50000, account: "carry" });
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/data/catalog/releases/" + releaseId) return { json: release };
    if (url.pathname.endsWith("/coverage")) return { json: release };
    if (url.pathname.endsWith("/references")) return { json: { items: [] } };
    if (url.pathname.endsWith("/" + releaseId + "/instruments")) return { json: { items: [], total: 0 } };
    if (url.pathname === "/api/data/catalog/instruments/" + symbol) return { json: {
      code: symbol, total: 0, items: [], warnings: [],
    } };
    if (url.pathname === "/api/data/instruments") return { json: { items: [
      { code: symbol, name: "示例股票", market: "a_share", instrument_type: "stock" },
    ] } };
    if (url.pathname === "/api/data/backfills/preview") return { json: {
      plan_checksum: "a".repeat(64), warnings: [], blockers: [], quota: { estimated_total: 2 },
      overlaps: [], publish_impact: { new_releases: 0 }, items: [],
    } };
  });
  await page.goto(`/data?tab=datasets&view=instruments&opportunity=${opportunity}&lookup=${symbol}&lookupStart=2026-09-30&lookupEnd=2026-09-30`);
  await expect(page.getByRole("button", { name: "股票日频执行约束" })).toBeVisible();
  await expect(page.getByText(carry ? /2023–2025 年.*121/ : /至少要有 21 个交易日/)).toBeVisible();
  await expect(page.getByRole("button", { name: "股票公司行动" })).toHaveCount(carry ? 1 : 0);
  await expect(page.getByRole("link", { name: "返回原复盘" })).toHaveAttribute("href", original);
  await expect(page.getByText("没有匹配的发布")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.getByRole("link", { name: "查看部分补数选项" }).click();
  const panel = page.getByRole("region", { name: "共享数据补数" });
  await expect(panel.getByLabel("日线价格口径")).toHaveValue("none");
  await expect(panel.getByLabel("补数决策开始")).toHaveValue(carry ? "2023-01-01" : "2026-09-30");
  await expect(panel.getByLabel("补数决策结束")).toHaveValue("2026-09-30");
  await expect(panel.getByText(/当前仅同步/)).toBeVisible();
  const metrics = panel.getByRole("checkbox", { name: "同时补每日指标（全市场）" });
  await expect(metrics).not.toBeChecked();
  if (!carry) await metrics.check();
  const preview = panel.getByRole("button", { name: "范围预检", exact: true });
  await expect(preview).toBeDisabled();
  await panel.getByRole("button", { name: "选择标的 示例股票" }).click();
  expect(wire.writes()).toEqual([]);
  await preview.click();
  await expect(panel.getByText("预检结果")).toBeVisible();
  expect(wire.writes()[0].body.spec).toMatchObject({
    scope: { bars_adjustment: "none", warmup_sessions: carry ? 0 : 20, tail_sessions: 0, universe: { explicit_symbols: [symbol] } },
    datasets: [
      { dataset: "bars", source: "tushare", adjustment: "none", publish: false },
      ...(!carry ? [{ dataset: "daily_metrics", source: "tushare", adjustment: "none", publish: false }] : []),
    ],
  });
  await panel.getByRole("link", { name: "返回核对所需发布" }).click();
  await expect(page.getByRole("link", { name: "返回原复盘" })).toHaveAttribute("href", original);
  await expect(page.getByLabel("完整标的代码")).toHaveValue(symbol);
  expect(await page.evaluate(() => history.state.usr)).toEqual({ opportunity: original, budget: 50000, account: "carry" });
  expect(page.url()).not.toContain("50000");
  await page.getByRole("link", { name: "核对并导入发布包" }).click();
  await expect(page.getByRole("heading", { name: "冻结发布包" })).toBeInViewport();
  expect(wire.writes().map(({ url }) => url.pathname)).toEqual(["/api/data/backfills/preview"]);
  // A report may go directly to the modal and start without a catalog tab.
  await page.goto(`/data?release=${releaseId}&releaseQ=${symbol}`);
  await expect(page).toHaveURL(/tab=datasets/);
  const back = page.getByRole("dialog").getByRole("link", { name: "返回原复盘" });
  await expect(back).toHaveAttribute("href", original);
  await back.click();
  await expect(page).toHaveURL(original);
  expect(await page.evaluate(() => history.state.usr)).toEqual({ budget: 50000, account: "carry" });
});

test("search exact symbol with dates, inspect one release, recover filters and return", async ({ page }, info) => {
  await preferences(page, "en", info.project.name === "full" ? "light" : "dark");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/data/catalog/instruments/" + symbol) return { json: {
      code: symbol, total: 1, items: [release], warnings: [],
    } };
    if (url.pathname === "/api/research/topics/source") return { json: {
      status: "matched", facts: { version: release.version, checksum: release.release_checksum },
    } };
    if (url.pathname === "/api/data/catalog/releases/" + releaseId) return { json: release };
    if (url.pathname.endsWith("/coverage")) return { json: release };
    if (url.pathname.endsWith("/references") || url.pathname.endsWith("/instruments")) return { json: { items: [], total: 0 } };
    if (url.pathname === "/api/data/catalog/sample") return { json: {
      source: { ...release, kind: "bars", symbol, name: "Sample" }, as_of: url.searchParams.get("as_of"),
      rows: [{ close: 13 }], visible_rows: 1, fields: [{ key: "close", label: "收盘", type: "double" }],
    } };
  });
  await page.goto(`/data?topic=${topicId}&fromRun=${runId}&tab=datasets&view=instruments`);
  await page.getByRole("searchbox", { name: "Full symbol" }).fill(symbol.toLowerCase());
  await page.getByLabel("Start date (optional)").fill("2024-01-01");
  await page.getByLabel("End date (optional)").fill("2024-02-05");
  await page.getByRole("button", { name: "Find releases" }).click();
  await expect(page.getByText("Partial date range")).toBeVisible();
  await page.getByRole("link", { name: /Check sample/ }).click();
  await expect(page.getByRole("dialog").getByText(/Sample 600001\.SH/)).toBeVisible();
  const sample = wire.requests.find(({ url }) => url.pathname.endsWith("/sample"))?.url;
  expect(sample?.searchParams.get("as_of")).toBe("2024-02-05T23:59:59.999+08:00");
  expect(sample?.searchParams.get("symbol")).toBe(symbol);
  await page.keyboard.press("Escape");
  await page.reload();
  await expect(page.getByRole("searchbox", { name: "Full symbol" })).toHaveValue(symbol);
  await expect(page.getByLabel("End date (optional)")).toHaveValue("2024-02-05");
  await expect(page.getByRole("link", { name: /Back to report/ })).toHaveAttribute(
    "href", `/research/runs?run=${runId}&tab=report&topic=${topicId}`,
  );
  await page.getByRole("link", { name: /Check sample/ }).click();
  await page.getByRole("link", { name: "Verify in topic" }).click();
  await page.getByRole("button", { name: "Cite this release in a new round" }).click();
  await expect(page.getByLabel("Artifact ID 1")).toHaveValue(releaseId);
  await expect(page.getByLabel("Version 1", { exact: true })).toHaveValue(release.version);
  await expect(page.getByText(/Release checksum/)).toContainText(release.release_checksum);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(wire.writes()).toEqual([]);
});

test("reuse the originating run's raw scope and invalidate the preview on a basis change", async ({ page }, info) => {
  test.skip(info.project.name !== "research", "Same backfill form in both editions.");
  await preferences(page, "zh", "light");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === `/api/research/runs/${runId}`) return { json: {
      ...evidenceRun, manifest: { data_scope: { scope: {
        universe: { explicit_symbols: [symbol] }, decision: { start: "2024-01-02", end: "2024-02-29" },
        bars_adjustment: "none", benchmarks: [], datasets: { required: ["bars"] },
      } } },
    } };
    if (url.pathname === "/api/data/backfills/preview") return { json: {
      plan_checksum: "d".repeat(64), blockers: [], warnings: [], items: [], quota: { estimated_total: 2 },
      publish_impact: { new_releases: 1 },
    } };
  });
  await page.goto(`/data?tab=sync&fromRun=${runId}&topic=${topicId}`);
  const panel = page.getByRole("region", { name: "共享数据补数" });
  await panel.getByRole("button", { name: "预填来源运行的范围" }).click();
  await expect(panel.getByLabel("日线价格口径")).toHaveValue("none");
  await panel.getByRole("button", { name: "范围预检", exact: true }).click();
  const submit = panel.getByRole("button", { name: "确认提交补数请求" });
  await expect(submit).toBeEnabled();
  await panel.getByLabel("搜索标的或基准").press("Enter");
  await panel.getByLabel("日线价格口径").selectOption("qfq");
  await expect(submit).toBeDisabled();
  await expect(panel.getByText("补数条件已修改，提交前请重新预检。")).toBeVisible();
  expect(wire.writes()).toHaveLength(1);
  expect(wire.writes()[0].body.spec).toMatchObject({
    scope: { bars_adjustment: "none", universe: { explicit_symbols: [symbol] } },
    datasets: [{ dataset: "bars", source: "tushare", adjustment: "none" }],
  });
  expect(wire.requests.some(({ url }) => url.pathname.endsWith("/runs"))).toBe(false);
});

test("an empty lookup can carry its search criteria to a blocked preview", async ({ page }, info) => {
  test.skip(info.project.name !== "research", "Same controls in both editions.");
  await preferences(page, "zh", "light");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/data/catalog/instruments/" + symbol) return { json: {
      code: symbol, items: [], total: 0, warnings: [],
    } };
    if (url.pathname === "/api/data/instruments") return { json: { items: [
      { code: symbol, name: "样例股票", market: "a_share", instrument_type: "stock" },
    ] } };
    if (url.pathname === "/api/data/backfills/preview") return { json: {
      plan_checksum: "b".repeat(64), warnings: [], blockers: [], quota: { estimated_total: 1 },
      overlaps: [{ request_id: "BF-previous", reuse: "ranges" }], publish_impact: { new_releases: 0 },
      items: [{ dataset: "bars", source: "tushare", adjustment: "qfq", missing_ranges: [],
        missing_symbols: { count: 1, preview: [symbol] }, action: "sync", blockers: [
          { code: "fixture_blocked", message: "样例数据源不可用" },
        ] }],
    } };
  });
  const panel = page.getByRole("region", { name: "共享数据补数" });
  const preview = panel.getByRole("button", { name: "范围预检", exact: true });
  await page.goto(`/data?tab=sync&lookup=${symbol}&lookupStart=2024-02-30&lookupEnd=2024-04-30`);
  await panel.getByRole("button", { name: "选择标的 样例股票" }).click();
  await expect(panel.getByLabel("补数决策开始")).toHaveValue("");
  await expect(preview).toBeDisabled();
  await page.goto(`/data?tab=datasets&view=instruments&lookup=${symbol}&lookupStart=2024-01-02&lookupEnd=2024-01-12`);
  await page.getByRole("link", { name: "带入补数搜索" }).click();
  await expect(panel.getByLabel("搜索标的或基准")).toHaveValue(symbol);
  await expect(panel.getByLabel("补数决策开始")).toHaveValue("2024-01-02");
  await expect(panel.getByLabel("补数决策结束")).toHaveValue("2024-01-12");
  await expect(preview).toBeDisabled();
  await panel.getByRole("button", { name: "选择标的 样例股票" }).click();
  expect(wire.writes()).toEqual([]);
  await preview.click();
  await expect(panel.getByRole("alert")).toContainText("样例数据源不可用");
  await expect(panel.getByText(/存在缺口的标的/)).toContainText(symbol);
  await expect(panel.getByRole("button", { name: "确认提交补数请求" })).toBeDisabled();
  await expect(panel.getByRole("link", { name: "BF-previous" })).toHaveAttribute("href", "/data?tab=sync&backfill=BF-previous");
  expect(wire.writes().map(({ url }) => url.pathname)).toEqual(["/api/data/backfills/preview"]);
});

test("a fully covered scope links to frozen inputs without losing the preview", async ({ page }, info) => {
  if (info.project.name === "research") await page.setViewportSize({ width: 360, height: 780 });
  await preferences(page, "en", "light");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/data/instruments") return { json: { items: [
      { code: symbol, name: "Example", market: "a_share", instrument_type: "stock" },
    ] } };
    if (url.pathname === "/api/data/backfills/preview") return { json: {
      plan_checksum: "c".repeat(64), warnings: [], blockers: [], quota: { estimated_total: 0 },
      overlaps: [], publish_impact: { new_releases: 0 },
      items: [{ dataset: "bars", source: "tushare", adjustment: "qfq", missing_ranges: [],
        action: "noop", blockers: [], covered_by: [{
          kind: "release", id: releaseId, status: "passed", ranges: [["2024-01-02", "2024-01-12"]], symbols: 1,
        }],
      }],
    } };
    if (url.pathname === "/api/data/catalog/releases/" + releaseId) return { json: release };
    if (url.pathname.endsWith("/coverage")) return { json: release };
    if (url.pathname.endsWith("/references")) return { json: { items: [] } };
    if (url.pathname.endsWith("/instruments")) return { json: { items: [], total: 0 } };
    if (url.pathname === "/api/data/catalog/sample") return { json: {
      source: { ...release, kind: "bars", symbol, name: "Example" }, as_of: stamp,
      rows: [{ close: 14 }], visible_rows: 1, fields: [{ key: "close", label: "收盘", type: "double" }],
    } };
  });
  await page.goto(`/data?tab=sync&lookup=${symbol}&lookupStart=2024-01-02&lookupEnd=2024-01-12&topic=${topicId}`);
  const panel = page.getByRole("region", { name: "Shared data backfill" });
  await panel.getByRole("button", { name: "Select instrument Example" }).click();
  await panel.getByRole("button", { name: "Preview Scope" }).click();
  await expect(panel.getByText("The requested range is already covered.", { exact: false })).toBeVisible();
  await panel.getByText("Check existing coverage", { exact: false }).click();
  await panel.getByRole("link", { name: releaseId }).click();
  await expect(page.getByRole("dialog").getByText("合成日线")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(panel.getByRole("link", { name: releaseId })).toBeVisible();
  await expect(panel.getByLabel("Backfill decision start")).toHaveValue("2024-01-02");
  await expect(panel.getByText("The requested range is already covered.", { exact: false })).toBeVisible();
  await expect(page.getByRole("link", { name: /Back to topic/ })).toHaveAttribute("href", `/research/topics?topic=${topicId}&section=data`);
  expect(wire.writes().map(({ url }) => url.pathname)).toEqual(["/api/data/backfills/preview"]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
