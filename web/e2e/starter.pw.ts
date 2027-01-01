import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { mockApi, preferences } from "./fixtures";

const sample = JSON.parse(readFileSync(new URL("../src/lib/starter-reference.json", import.meta.url), "utf8"));
const { release, scope, strategy } = sample;
const registered = { ...release, quality_status: "passed" };
const catalog = "/api/data/catalog/releases/" + release.release_id;
const topics = "/api/research/topics";
const starter = "/api/data/bundles/starter";
const exercise = "/research/starter?practice=1";
const missing = { status: 404, json: { detail: "missing" } };

test("a first visit opens a read-only offline report and a separate blank study", async ({ page }, info) => {
  const zh = info.project.name === "research";
  await preferences(page, zh ? "zh" : "en", zh ? "dark" : "light");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === topics) return { json: { items: [], has_more: false } };
    if (["/api/research/runs", "/api/instruments/datasets/releases"].includes(url.pathname)) return { json: [] };
  });
  await page.goto("/");
  await page.getByRole("link", { name: zh ? "先看样例报告" : "Read the sample report", exact: true }).click();
  await expect(page.getByText(/2\.28/)).toBeVisible();
  await expect(page.getByText("+1.19%", { exact: true })).toBeVisible();
  await expect(page.getByText("+3.47%", { exact: true })).toBeVisible();
  await page.getByText(/核对数据、方法和费用|Inspect data, method and costs/).click();
  await expect(page.getByText(release.release_checksum)).toBeVisible();
  await page.getByText(/查看每日权益|Daily equity/).click();
  await expect(page.getByRole("table").getByRole("row")).toHaveCount(sample.result.equity_curve.length + 1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
  await page.getByRole("link", { name: zh ? "研究自己的问题" : "Use my own question", exact: true }).click();
  await expect(page.getByLabel(zh ? "课题标题" : "Topic title", { exact: true })).toHaveValue("");
  expect(wire.writes()).toHaveLength(0);
});

test("unreadable topics are not mistaken for a new workspace", async ({ page }) => {
  await preferences(page, "zh", "light");
  await mockApi(page, ({ url }) => {
    if (url.pathname === topics) return { status: 403, json: { detail: "permission" } };
    if (url.pathname === "/api/research/runs") return { json: [] };
  });
  await page.goto("/");
  await expect(page.getByText("暂时无法确认课题，请重新检查")).toBeVisible();
  await expect(page.getByText("还没有研究课题")).toHaveCount(0);
  await expect(page.getByRole("link", { name: "入门练习与离线样例" })).toBeVisible();
});

test("no bundle, conflicts and unreadable release do not cause automatic attempts", async ({ page }) => {
  await preferences(page, "en", "dark");
  let mode = "absent";
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === catalog) return mode === "conflict" ? { json: { ...registered, release_checksum: "other" } }
      : mode === "denied" ? { status: 403, json: {} } : missing;
    if (url.pathname === starter) return { json: { available: false } };
  });
  await page.goto(exercise);
  await expect(page.getByText(/This build has no sample/)).toBeVisible();
  mode = "conflict";
  await page.reload();
  await expect(page.getByText(/Registered data differs/)).toBeVisible();
  mode = "denied";
  await page.reload();
  await expect(page.getByText(/Permission is required/)).toBeVisible();
  expect(wire.writes()).toHaveLength(0);
});

test("explicit import, goal, version, preview drift, lost receipt and reopening the same report", async ({ page }, info) => {
  test.setTimeout(100_000);
  await preferences(page, "zh", info.project.name === "full" ? "dark" : "light");
  const topicId = "RT-practice";
  const jobId = "BJ-import";
  const topicPath = topics + "/" + topicId;
  const version = "/api/research/strategy-specs/" + strategy.strategy_id;
  const runId = "RR-practice";
  const link = {
    run_id: runId, topic_id: topicId, goal_version: "v1", job_id: "BJ-exercise",
    operation_id: "OP-starter-" + topicId, state: "succeeded", run_status: "completed",
  };
  let imported = false;
  let submitted = false;
  let attempts = 0;
  let topic: Record<string, unknown> | undefined;
  let spec: Record<string, unknown> | undefined;
  const wire = await mockApi(page, ({ url, body, method }) => {
    const p = url.pathname;
    if (p === catalog) return imported ? { json: registered } : missing;
    if (p === starter) return { json: { available: true } };
    if (p === starter + "/preview") return { json: {
      releases: [release], bundle_id: "DB-one", checksum: "bundle-hash", release_conflicts: [], calendar_conflict: false,
    } };
    if (p === "/api/data/bundles/imports") {
      expect(body).toEqual({ bundle_id: "DB-one", checksum: "bundle-hash" });
      return { status: 202, json: { job_id: jobId } };
    }
    if (p === "/api/jobs/" + jobId) return { json: { job_id: jobId, kind: "release_bundle", status: "running", payload: { action: "import" } } };
    if (p === topics && method === "POST") {
      topic = { ...body, topic_id: topicId, revision: 1, status: "draft", goal: null };
      return { json: topic };
    }
    if (p === topicPath) return { json: topic };
    if (p === "/api/research/docs/starter-exercise.md") return { json: { path: "starter-exercise.md", content: "exercise" } };
    if (p === topicPath + "/activate") {
      expect(body.expected_revision).toBe(1);
      topic = { ...topic, status: "active", goal: body.goal, revision: 2 };
      return { json: topic };
    }
    if (p === version + "/versions/1") return spec ? { json: spec } : missing;
    if (p === "/api/research/strategy-specs/drafts") {
      expect(body.spec).toEqual(strategy);
      spec = { ...body, strategy_id: strategy.strategy_id, version: 1, checksum: "spec-a", status: "draft" };
      return { json: spec };
    }
    if (p === version + "/publish") {
      spec = { ...spec, status: "published" };
      return { json: spec };
    }
    if (p === "/api/data/scopes/preview") return { json: {
      resolution_id: "DS-" + attempts, blockers: [], warnings: [],
      window: { decision_start: scope.decision.start, decision_end: scope.decision.end, valuation_end: "2024-02-26" },
      releases: [{ role: "bars_primary", artifact_id: release.release_id, checksum: release.release_checksum }],
      universe: { resolved_count: 8, symbols_preview: scope.universe.explicit_symbols },
    } };
    if (p === "/api/research/runs/preflight") return { json: {
      run_id: runId, manifest_checksum: "check-" + attempts,
      manifest: { strategy_spec_checksum: "spec-a", parameters: { fee_policy_version: sample.fee_policy_version } },
    } };
    if (p === topicPath + "/runs" && method === "POST") {
      expect(body.data_scope_resolution_id).toBe("DS-" + attempts);
      expect(body.expected_manifest_checksum).toBe("check-" + attempts);
      expect(body.data_scope).toEqual(scope);
      expect(body.parameters).toEqual({ decision_schedule: { kind: "weekly" } });
      attempts++;
      if (attempts === 1) return { status: 409, json: { detail: "data_scope_drift" } };
      submitted = true;
      return { status: 503, json: { detail: "lost response" } };
    }
    if (p === topicPath + "/runs") return { json: { items: submitted ? [link] : [], has_more: false } };
    if (p === topicPath + "/runs/" + runId) return { json: link };
  });
  const click = (name: string) => page.getByRole("button", { name, exact: true }).click();
  await page.goto(exercise);
  await click("预览样例包");
  await click("确认导入");
  await expect(page.getByText(/正在导入，离开后可继续/)).toBeVisible();
  await page.reload();
  await expect(page.getByText(/正在导入，离开后可继续/)).toBeVisible();
  imported = true;
  await click("重新核对进度");
  await click("保存练习草稿");
  await page.reload();
  await click("激活练习目标");
  await click("保存策略草稿");
  await click("发布策略 v1");
  await page.reload();
  expect(attempts).toBe(0);
  await click("预检研究输入");
  await click("确认运行一次");
  await expect(page.getByText(/输入或版本有变化/)).toBeVisible();
  await click("重新核对");
  await click("预检研究输入");
  await click("确认运行一次");
  await expect(page.getByText(/暂时无法确认这一步/)).toBeVisible();
  await click("重新核对");
  const report = page.getByRole("link", { name: "打开我的报告" });
  await expect(report).toHaveAttribute("href", "/research/runs?run=" + runId + "&tab=report&topic=" + topicId);
  await page.reload();
  await expect(report).toBeVisible();
  expect(attempts).toBe(2);
  expect(wire.writes().filter((r) => r.url.pathname === "/api/data/bundles/imports")).toHaveLength(1);
  expect(wire.unexpected).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
});
