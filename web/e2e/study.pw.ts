import { expect, test } from "@playwright/test";
import { activeTopic, evidenceRun, expId, failedJob, jobId, mockApi, preferences, releaseId, runId, stamp, topicId } from "./fixtures";

const studio = "/api/research/strategy-specs";
const version = {
  strategy_id: "weekly-study", strategy_kind: "multi_factor", name: "weekly-study", published: true, version: 3,
  spec: { strategy_id: "weekly-study", strategy_kind: "multi_factor", name: "weekly-study",
    validation_plan: { dataset_release_ids: [releaseId], benchmark_symbol: "000001.SH", test_start: "2024-01-02", test_end: "2024-02-23" } },
  created_at: stamp, checksum: "e".repeat(64),
};
const path = "/api/research/topics/" + topicId;
const runs = "/research/topics?topic=" + topicId + "&section=runs";
const release = {
  release_id: releaseId, version: "v1", dataset_kind: "bars", dataset_name: "Daily", source: "tushare",
  quality_status: "passed", release_checksum: "c".repeat(64), start_date: "2022-01-01", end_date: "2026-01-01",
};

test("question template uses a real document and never imports the exercise", async ({ page }) => {
  await preferences(page, "zh", "light");
  let saved: Record<string, unknown> | undefined;
  let sourceExists = false;
  const wire = await mockApi(page, ({ url, body, method }) => {
    const p = url.pathname;
    if (p === "/api/research/topics" && method === "POST") {
      saved = { ...activeTopic, ...body, status: "draft", goal: null };
      return { json: saved };
    }
    if (p === path) return { json: saved ?? activeTopic };
    if (p.endsWith("/coverage")) return { json: { topic_id: topicId, gaps: [] } };
    if (p === "/api/research/docs") return { json: { docs: [
      { path: "study-questions.md", title: "研究问题与判断标准" },
      { path: "starter-exercise.md", title: "随版练习" },
    ] } };
    if (p === "/api/research/docs/study-questions.md") return sourceExists
      ? { json: { path: "study-questions.md", content: "判断标准" } } : { status: 404, json: { detail: "missing" } };
    if (p === path + "/activate") {
      saved = { ...saved, goal: body.goal, status: "active" };
      return { json: saved };
    }
    if (p === studio) return { status: 403, json: { detail: "forbidden" } };
    if (p === "/api/instruments/datasets/releases") return { status: 503, json: {} };
  });
  await page.goto("/research/topics?new=1");
  await page.getByRole("button", { name: "比较同期基准", exact: true }).click();
  await expect(page.getByLabel("研究问题", { exact: true })).toHaveValue(/扣除费用/);
  expect(wire.writes()).toHaveLength(0);
  await page.getByRole("button", { name: "保存草稿", exact: true }).click();
  await page.getByRole("button", { name: "补齐目标并激活" }).click();
  await expect(page.getByLabel("目标版本", { exact: true })).toHaveValue("v1");
  await page.getByRole("button", { name: "采用这条标准和来源" }).click();
  await expect(page.getByRole("combobox", { name: /目标来源/ })).toHaveValue("study-questions.md");
  await page.getByRole("button", { name: "激活课题", exact: true }).click();
  await expect(page.getByText(/未能核实目标来源/)).toBeVisible();
  expect(wire.writes()).toHaveLength(1);
  sourceExists = true;
  await page.getByRole("button", { name: "激活课题", exact: true }).click();
  const check = page.getByRole("region", { name: "研究准备" });
  await expect(check.getByText(/当前权限无法查看/)).toBeVisible();
  await expect(page.getByText("无法核对本课题的数据范围")).toBeVisible();
  await expect(check.getByText(/暂时无法确认/)).toBeVisible();
  expect(wire.writes()).toHaveLength(2);
  expect(JSON.stringify(wire.writes().map((x) => x.body))).not.toMatch(/synthetic-starter|starter-exercise|FBDEMO/);
});

test("a strategy chosen for a topic returns to the same goal and invalidates changed inputs", async ({ page }, info) => {
  await preferences(page, "en", info.project.name === "research" ? "dark" : "light");
  const wire = await mockApi(page, ({ url, body }) => {
    if (url.pathname.endsWith("/coverage")) return { json: { topic_id: topicId, releases: [], gaps: [], coverage: { dataset_count: 0, release_count: 0, warnings: [] } } };
    if (url.pathname === studio) return { json: [version] };
    if (url.pathname === studio + "/weekly-study/history") return { json: [version] };
    if (url.pathname === studio + "/registry") return { json: { strategies: [] } };
    if (url.pathname === "/api/instruments/datasets/releases") return { json: [release] };
    if (url.pathname === "/api/research/runs/preflight") {
      expect(body.strategy_id).toBe(version.strategy_id);
      expect(body.strategy_version).toBe(version.version);
      expect(body.dataset_release_ids).toEqual([releaseId]);
      return { json: { manifest_checksum: "b".repeat(64), manifest: evidenceRun.manifest } };
    }
  });
  await page.goto("/research/topics?topic=" + topicId);
  await page.getByRole("link", { name: "Select or create a strategy" }).click();
  await expect(page).toHaveURL("/research/strategy?topic=" + topicId + "&goal=v1");
  await page.getByRole("button", { name: /weekly-study/ }).first().click();
  await page.getByRole("link", { name: "Configure a Run with This Version" }).first().click();
  await expect(page).toHaveURL(runs + "&goal=v1&configure=1&strategy=weekly-study&version=3");
  const selection = page.getByLabel("Published strategy version", { exact: true });
  await expect(selection).toHaveValue("weekly-study@3");
  await page.reload();
  await expect(selection).toHaveValue("weekly-study@3");
  await page.getByRole("button", { name: "Preview effective inputs" }).click();
  await expect(page.getByText("Preflight passed")).toBeVisible();
  await page.getByLabel("Decision schedule").selectOption("weekly");
  await expect(page.getByText("Preflight passed")).toHaveCount(0);
  await page.goto(runs + "&goal=old&configure=1&strategy=weekly-study&version=3");
  await expect(page.getByText(/The goal changed/)).toBeVisible();
  await expect(selection).toHaveCount(0);
  expect(wire.writes().map((request) => request.url.pathname)).toEqual(["/api/research/runs/preflight"]);
});

test("recovering jobs keep the original task and consumed experiments keep the original evidence", async ({ page }) => {
  await preferences(page, "zh", "dark");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === path + "/runs") return { json: { items: [{
      topic_id: topicId, run_id: runId, link_id: 1, goal_version: "v1", state: "interrupted", run_status: "interrupted",
      job_id: jobId, job_status: "retry_waiting", job_attempt: 1, job_max_attempts: 3,
    }], has_more: false } };
    if (url.pathname === "/api/jobs/" + jobId) return { json: {
      ...failedJob, kind: "validation_experiment", payload: { experiment_id: expId },
    } };
  });
  await page.goto(runs);
  await expect(page.getByText("正在等待恢复")).toBeVisible();
  await expect(page.getByRole("button", { name: "重放运行" })).toHaveCount(0);
  await page.getByRole("link", { name: jobId }).click();
  await expect(page.getByText("最终窗口已使用", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "检查原实验及揭盲记录" }).click();
  await expect(page.getByText(/本次样本外证据未支持/)).toBeVisible();
  await expect(page.getByText(/即使任务中断也无法重新揭盲/)).toBeVisible();
  expect(wire.writes()).toHaveLength(0);
});

test("a profitable losing strategy is explained above raw evidence", async ({ page }) => {
  await preferences(page, "en", "light");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/research/runs/" + runId) return { json: {
      ...evidenceRun, result: { strategy_return: .01, benchmark_return: .03, excess_return: -.02, max_drawdown: .04 },
    } };
  });
  await page.goto("/research/runs?run=" + runId + "&tab=report&topic=" + topicId);
  const summary = page.getByRole("region", { name: "Result overview" });
  await expect(summary.getByText(/gained but trailed by 2.00 percentage points/)).toBeVisible();
  await expect(summary.getByText(/Maximum drawdown was 4.00%/)).toBeVisible();
  await expect(summary.getByRole("link", { name: "Record findings in the topic" })).toHaveAttribute("href", "/research/topics?topic=" + topicId + "&section=timeline");
  await summary.getByRole("link", { name: "Check benchmark and inputs" }).click();
  await expect(page.locator("#run-inputs")).toBeFocused();
  expect(wire.writes()).toHaveLength(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
});
