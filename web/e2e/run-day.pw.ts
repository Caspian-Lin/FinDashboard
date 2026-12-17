import { expect, test } from "@playwright/test";
import { evidenceRun, mockApi, preferences, runId } from "./fixtures";

const curve = [
  { trade_date: "2026-10-26", equity: "100000" },
  { trade_date: "2026-10-27", equity: "92000" },
  { trade_date: "2026-10-28", equity: "93000" },
];
const rejection = { stage: "orders", trace_id: "order-trace", checksum: "checksum-original",
  item: { symbol: "000001.SZ", action: "open_long", quantity: "100", status: "rejected", reject_reason: "可用现金不足一手" } };
const signal = { stage: "signals", trace_id: "signal-trace", checksum: "checksum-signal",
  item: { symbol: "000001.SZ", action: "buy", score: 0.83, rule_id: "rank_top", rationale: "动量达到入选分位" } };

test("report review follows the selected day to frozen decisions, fills and a symbol", async ({ page, isMobile }) => {
  await preferences(page, "zh", "light");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/research/runs/" + runId) return {
      json: { ...evidenceRun, result: { ...evidenceRun.result, equity_curve: curve, decision_count: 2 },
        manifest: { ...evidenceRun.manifest, strategy_spec: { execution_model: { timing: "next_open" } },
          parameters: { decision_schedule: { kind: "weekly" } } } },
    };
    if (url.pathname === "/api/research/diagnostics/" + runId + "/day") {
      const stage = url.searchParams.get("stage") ?? "orders";
      const date = url.searchParams.get("trade_date") ?? "2026-10-28";
      const prior = date < "2026-10-28";
      const decisionDate = prior ? "2026-10-26" : "2026-10-28";
      const offset = Number(url.searchParams.get("offset"));
      const rows = stage === "orders" ? [offset ? { ...rejection, item: { ...rejection.item, symbol: "600000.SH" } } : rejection] : [];
      return { json: {
        trade_date: date, ledger_available: true,
        ledger: { equity: curve.find((point) => point.trade_date === date)?.equity, cash: "2000",
          corporate_action_receivable: "0", corporate_action_events: ["分红已到账"] },
        decision: { decision_id: "D-" + decisionDate, business_date: decisionDate, decision_at: decisionDate + "T15:00+08:00" },
        on_decision_date: date === decisionDate, previous_date: prior ? null : "2026-10-26",
        next_date: prior ? "2026-10-28" : null, stage, stage_recorded: stage !== "ledger",
        projection: stage === "ledger" ? null : { items: rows, total: rows.length ? 11 : 0, offset,
          next_offset: rows.length && !offset ? 10 : null, limit: 10 },
      } };
    }
    if (url.pathname === "/api/research/explanation/" + runId + "/decisions") return {
      json: { items: [signal, rejection], has_more: false },
    };
  });
  await page.goto("/research/runs?run=" + runId + "&tab=report");
  const review = page.locator("#run-day");
  await expect(page.getByText("每周 · 实际 2 次")).toBeVisible();
  await expect(review.getByText(/当日决策 · 2026-10-28/)).toBeVisible();
  await review.getByRole("button", { name: "最大回撤日" }).click();
  await expect(review.getByText("92,000.00")).toBeVisible();
  await expect(review.getByText(/最近一次决策 · 2026-10-26/)).toBeVisible();
  await expect(page).toHaveURL(/date=2026-10-27/);
  await review.getByText(/公司行动 · 1/).click();
  await expect(review.getByText("分红已到账")).toBeVisible();
  await review.getByRole("button", { name: "下一页" }).click();
  await expect(review.getByRole("button", { name: /600000.SH/ })).toBeVisible();
  await review.getByRole("button", { name: "上一页" }).click();
  await review.getByRole("button", { name: /000001.SZ.*可用现金不足一手/ }).click();
  await expect(review.getByText(/动量达到入选分位/).first()).toBeVisible();
  const details = wire.requests.find(({ url }) => url.pathname.endsWith("/decisions"));
  expect(details?.url.searchParams.get("decision_id")).toEqual("D-2026-10-26");
  const link = review.getByRole("link", { name: "查看行情与财务" });
  await expect(link).toHaveAttribute("href", "/research/symbol?run=" + runId + "&date=2026-10-26&symbol=000001.SZ");
  await review.getByText(/动量达到入选分位/).first().click();
  await expect(review.getByText(/signal-trace/)).toBeVisible();
  await review.getByLabel("执行阶段").selectOption("fills");
  await expect(review.getByText(/这次决策没有研究成交/)).toBeVisible();
  await review.getByLabel("执行阶段").selectOption("ledger");
  await expect(review.getByText(/没有可用归档/)).toBeVisible();
  await review.getByRole("button", { name: "下次决策" }).click();
  await expect(review.getByLabel("观察日")).toHaveValue("2026-10-28");
  await review.getByLabel("观察日").fill("2026-10-26");
  await expect(review.getByText(/当日决策 · 2026-10-26/)).toBeVisible();
  for (const [selector, fraction, target] of [
    [".recharts-line-curve", 0.5, "2026-10-27"],
    [".recharts-area-curve", 0.05, "2026-10-26"],
  ] as const) {
    const plot = page.locator(selector).first();
    await plot.scrollIntoViewIfNeeded();
    const box = await plot.boundingBox();
    if (!box) throw new Error("Missing chart");
    const x = box.x + box.width * fraction;
    const y = box.y + box.height / 2;
    if (isMobile) await page.touchscreen.tap(x, y);
    else await page.mouse.click(x, y);
    await expect(review.getByLabel("观察日")).toHaveValue(target);
    await expect(review).toBeInViewport();
  }
  expect(wire.requests.filter(({ url }) => url.pathname === "/api/research/runs/" + runId)).toHaveLength(1);
  expect(wire.requests.find(({ url }) => url.pathname === "/api/research/runs")?.url.searchParams.get("compact")).toBe("true");
  await page.goto("/research/runs?run=" + runId + "&tab=report&date=2026-10-27&stage=orders&symbol=000001.SZ");
  await expect(review.getByText(/动量达到入选分位/).first()).toBeVisible();
  await expect(link).toHaveAttribute("href", "/research/symbol?run=" + runId + "&date=2026-10-26&symbol=000001.SZ");
  expect(wire.writes()).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
});

test("standalone strategy explanation opens exact version or run without starting research", async ({ page }) => {
  await preferences(page, "zh", "light");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/research/strategy-specs") return {
      json: [{ strategy_id: "alpha", name: "红利策略", version: 3, status: "published" }],
    };
    if (url.pathname === "/api/research/explanation") return {
      json: { provenance: {}, spec: { name: url.searchParams.has("run_id") ? "运行归档" : "冻结版本" },
        factors: [], effective_policies: {}, overrides: {}, schedule: {}, gaps: [], warnings: [], mechanism_hypotheses: [] },
    };
    if (url.pathname.endsWith("/decisions")) return { json: { items: [], has_more: false } };
  });
  await page.goto("/research/strategy-explanation");
  await expect(page.getByRole("link", { name: /红利策略 · v3/ })).toBeVisible();
  await page.getByRole("searchbox").fill("红利");
  await page.getByRole("link", { name: /红利策略 · v3/ }).click();
  await expect(page.getByRole("heading", { name: "策略说明书 · 冻结版本" })).toBeVisible();
  await page.getByRole("link", { name: "重新选择运行或策略" }).click();
  await page.getByRole("link", { name: /frozen-paper-strategy/ }).click();
  await expect(page.getByRole("heading", { name: "策略说明书 · 运行归档" })).toBeVisible();
  await expect(page.getByRole("link", { name: "按日浏览标的与成交" })).toHaveAttribute("href", "/research/runs?run=" + runId + "&tab=report");
  expect(wire.requests.filter(({ url }) => url.pathname === "/api/research/explanation")
    .map(({ url }) => url.searchParams.toString())).toEqual(["strategy_id=alpha&version=3", "run_id=" + runId]);
  expect(wire.writes()).toEqual([]);
});
