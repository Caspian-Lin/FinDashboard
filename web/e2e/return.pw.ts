import { expect, test } from "@playwright/test";
import { activeTopic, evidenceRun, mockApi, preferences, releaseId, runId, stamp, topicId } from "./fixtures";

const other = "RT-second";
const topic = "/api/research/topics/" + topicId;
const topics = "/research/topics?topic=" + topicId;
const archive = topics + "&section=runs";
const anotherRun = "RR-previous";
const links = [runId, anotherRun].map((run_id, index) => ({
  run_id, topic_id: topicId, state: "succeeded", run_status: "completed", goal_version: "v1",
  link_id: index + 1, manifest_checksum: "a".repeat(64), result_checksum: "b".repeat(64),
  run_completed_at: stamp, created_at: stamp,
}));

test("return to the verified pinned topic, then the recent topic, without storing study text", async ({ page }, info) => {
  const zh = info.project.name === "full";
  const t = (chinese: string, english: string) => zh ? chinese : english;
  await preferences(page, zh ? "zh" : "en", zh ? "light" : "dark");
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname.endsWith("/coverage")) return { status: 404, json: { detail: "not yet" } };
    if (url.pathname === topic + "/runs") return { json: { items: links, has_more: false } };
    if (url.pathname === "/api/research/topics/" + other) return { json: { ...activeTopic, topic_id: other, title: "Second private topic" } };
    if (url.pathname.startsWith("/api/research/topics/" + other + "/")) return { json: { items: [], has_more: false } };
  });
  await page.goto(topics + "&section=runs");
  await page.getByRole("button", { name: t("置顶到首页", "Pin to Home") }).click();
  await page.getByText(t("怎样让外部助手接手？", "How do I hand off to an external agent?")).click();
  await expect(page.getByText(/解除接入|detach in the manager/)).toBeVisible();
  await page.goto("/research/topics?topic=" + other + "&section=runs");
  await expect(page.getByRole("heading", { name: "Second private topic", exact: true })).toBeVisible();
  await page.goto("/");
  await expect(page.getByRole("heading", { name: t("置顶课题", "Pinned topic") })).toBeVisible();
  await expect(page.getByRole("link", { name: t("打开上次报告", "Open last report") })).toHaveAttribute(
    "href", "/research/runs?run=" + runId + "&tab=report&topic=" + topicId,
  );
  const stored = await page.evaluate(() => Object.entries(localStorage).filter(([k]) => k.startsWith("finboard:workbench:v1:")));
  expect(stored.map(([, v]) => v).sort()).toEqual([other, topicId].sort());
  await page.goto(topics + "&section=runs");
  await page.getByRole("button", { name: t("取消置顶", "Unpin from Home") }).click();
  await page.goto("/");
  await expect(page.getByRole("heading", { name: t("上次打开", "Last opened") })).toBeVisible();
  await page.getByRole("button", { name: t("收起入门引导", "Hide getting started") }).click();
  await page.reload();
  await expect(page.getByRole("link", { name: t("入门练习与离线样例", "Getting started and offline example") })).toHaveCount(0);
  await page.goto("/settings");
  await page.getByLabel(t("在首页显示入门引导", "Show getting started on Home")).check();
  await page.getByRole("button", { name: t("清除首页课题快捷入口", "Clear Home topic shortcuts") }).click();
  await page.goto("/");
  await expect(page.getByRole("link", { name: t("入门练习与离线样例", "Getting started and offline example") })).toBeVisible();
  await expect(page.getByRole("heading", { name: t("上次打开", "Last opened") })).toHaveCount(0);
  expect(wire.writes()).toHaveLength(0);
});

test("a missing shortcut never redirects or silently selects a replacement", async ({ page }) => {
  await preferences(page, "en", "dark");
  await page.addInitScript(() => localStorage.setItem("finboard:workbench:v1:pinned", "RT-no-access"));
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname.endsWith("RT-no-access")) return { status: 403, json: { detail: "Denied" } };
  });
  await page.goto("/");
  await expect(page.getByText("This Home shortcut could not be verified.")).toBeVisible();
  await expect(page).toHaveURL("/");
  await page.getByRole("button", { name: "Remove shortcut" }).click();
  await expect(page.getByText("This Home shortcut could not be verified.")).toHaveCount(0);
  await page.goto("/research/runs?run=" + runId + "&tab=report");
  await expect(page.getByRole("region", { name: "Result overview" })).toBeVisible();
  await expect(page).toHaveURL("/research/runs?run=" + runId + "&tab=report");
  expect(wire.writes()).toHaveLength(0);
});

test("compare two linked reports and reject missing references on reload", async ({ page }, info) => {
  const zh = info.project.name === "research";
  const t = (chinese: string, english: string) => zh ? chinese : english;
  await preferences(page, zh ? "zh" : "en", zh ? "light" : "dark");
  let removed = false;
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === topic + "/runs") return { json: { items: [...links, {
      ...links[0], link_id: 3, run_id: "RR-incomplete", run_status: "failed", state: "failed",
    }], has_more: false } };
    for (const link of links) {
      if (url.pathname === topic + "/runs/" + link.run_id) {
        return removed && link.run_id === anotherRun ? { status: 404, json: { detail: "gone" } } : { json: link };
      }
      if (url.pathname === "/api/research/runs/" + link.run_id) {
        return { json: { ...evidenceRun, run_id: link.run_id, result_checksum: link.result_checksum, manifest_checksum: link.manifest_checksum,
          manifest: { ...evidenceRun.manifest, run_id: link.run_id, initial_capital: link.run_id === runId ? "100000" : "200000",
            data_scope: {
              execution_symbols: ["A", "B"], resolver_version: "v3",
              scope: { bars_adjustment: "qfq", universe: link.run_id === runId
                ? { explicit_symbols: ["A", "B"] } : { markets: ["a_share"] } },
            },
            dataset_releases: [{ artifact_id: releaseId, version: "v1", checksum: "c".repeat(64) }] },
        } };
      }
    }
  });
  await page.goto(archive);
  await page.getByRole("button", { name: t("对照两次运行", "Compare two runs") }).click();
  const section = page.getByRole("region", { name: t("同课题报告对照", "Compare reports in this topic") });
  const selects = section.getByRole("combobox");
  await expect(selects.first().getByRole("option")).toHaveCount(3);
  await selects.first().selectOption(runId);
  await expect(selects.nth(1).locator("option[value='" + runId + "']")).toHaveJSProperty("disabled", true);
  await selects.nth(1).selectOption(anotherRun);
  expect(wire.requests.some((q) => q.url.pathname.startsWith("/api/research/runs/"))).toBe(false);
  await section.getByRole("button", { name: t("核对两份报告", "Check both reports") }).click();
  await expect(section.getByText(t("不能直接按收益排名", "Returns alone are not comparable"))).toBeVisible();
  await expect(section.getByText(/存在差异.*初始资金|Different.*Initial capital/)).toBeVisible();
  await expect(section.getByText(/证据不足.*费用|Missing evidence.*Fees/)).toBeVisible();
  await expect(section.getByText("¥100,000", { exact: false })).toBeVisible();
  await expect(section.getByText(/最终入选的标的相同|final set of instruments is identical/)).toBeVisible();
  await expect(section.getByText(t("目标版本", "Goal version"), { exact: true })).toBeHidden();
  await section.getByText(/查看一致的输入|Review matching inputs/).click();
  await expect(section.getByText(t("目标版本", "Goal version"), { exact: true })).toBeVisible();
  await expect(section.getByRole("link", { name: /报告 B|Report B/ })).toHaveAttribute("href", "/research/runs?run=" + anotherRun + "&tab=report&topic=" + topicId);
  await expect(section.getByRole("link", { name: t("回到课题工作记录", "Back to topic notes") })).toHaveAttribute("href", topics + "&section=timeline");
  expect(await section.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(1);
  removed = true;
  const count = () => wire.requests.filter((q) => q.url.pathname.startsWith("/api/research/runs/")).length;
  const before = count();
  await page.reload();
  await expect(section.getByText(t("无法核实这两份原报告", "Could not verify both original reports"))).toBeVisible();
  expect(count()).toBe(before);
  await page.goto(archive + "&compareA=" + runId + "&compareA=RR-other&compareB=" + anotherRun);
  await expect(section.getByText(/链接不完整或重复|incomplete or duplicated/)).toBeVisible();
  expect(count()).toBe(before);
  expect(wire.writes()).toHaveLength(0);
});

test("a changed goal cannot borrow a previous report, and blocked preferences keep research usable", async ({ page }) => {
  await preferences(page, "en", "dark");
  await page.addInitScript((id) => {
    localStorage.setItem("finboard:workbench:v1:pinned", id);
    const write = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key: string, value: string) {
      if (key.startsWith("finboard:workbench:v1:")) throw new DOMException("Storage denied", "SecurityError");
      write.call(this, key, value);
    };
  }, topicId);
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === topic + "/runs") return { json: { items: [{ ...links[0], goal_version: "old" }], has_more: false } };
  });
  await page.goto("/");
  await expect(page.getByText(/last record does not match/)).toBeVisible();
  await expect(page.getByRole("link", { name: "Open last report" })).toHaveCount(0);
  await page.getByRole("button", { name: "Hide getting started" }).click();
  await expect(page.getByText(/preference only applies/)).toBeVisible();
  await page.getByRole("link", { name: "Resume topic", exact: true }).click();
  await expect(page).toHaveURL(topics);
  expect(wire.writes()).toHaveLength(0);
});
