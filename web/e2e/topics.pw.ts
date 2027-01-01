import { expect, test } from "@playwright/test";
import { activeTopic, mockApi, preferences, topicId } from "./fixtures";

test("create and activate a manual topic without starting work", async ({ page }, info) => {
  test.skip(info.project.name !== "research", "Exercise the empty path in the research edition.");
  await preferences(page, "zh", "light");
  const manualId = "RT-manual-draft";
  let draft: Record<string, unknown> | undefined;
  const wire = await mockApi(page, ({ method, url, body }) => {
    if (url.pathname === "/api/research/topics" && method === "POST") {
      draft = { ...activeTopic, ...body, topic_id: manualId, status: "draft", goal: null, revision: 1 };
      return { status: 201, json: draft };
    }
    if (url.pathname === `/api/research/topics/${manualId}/activate` && method === "POST") {
      expect(body.goal).toEqual(expect.objectContaining({ source: { kind: "document", ref_id: "ROADMAP.md" } }));
      draft = { ...draft, status: "active", goal: body.goal, revision: 2 };
      return { json: draft };
    }
    if (url.pathname === "/api/research/docs/ROADMAP.md") return { json: { path: "ROADMAP.md", content: "研究路线" } };
    if (url.pathname === "/api/research/docs") return { json: { docs: [{ path: "ROADMAP.md", title: "研究路线" }] } };
    if (url.pathname === `/api/research/topics/${manualId}/context`) return { status: 404, json: { detail: "No historical rounds" } };
    if (url.pathname === `/api/research/topics/${manualId}/artifacts`) return { json: { items: [], total: 0 } };
    if (url.pathname === `/api/research/topics/${manualId}/runs`) return { json: { items: [], has_more: false } };
    if (url.pathname === "/api/research/topics") return { json: { items: draft ? [draft] : [], total: draft ? 1 : 0 } };
    if (url.pathname === `/api/research/topics/${manualId}`) return { json: draft };
    if (url.pathname === `/api/research/topics/${manualId}/entries`) return { json: { items: [], total: 0 } };
    if (url.pathname.endsWith("/coverage")) return { status: 404, json: { detail: "The draft has no source data yet." } };
  });
  await page.goto("/research/topics");
  await expect(page.getByRole("heading", { name: "研究课题", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "新建课题" }).click();
  await page.getByLabel("课题标题", { exact: true }).fill("空库首个研究问题");
  await page.getByLabel("研究问题", { exact: true }).fill("组合集中度变化能否解释观察到的收益差?");
  await page.getByRole("button", { name: "保存草稿", exact: true }).click();
  await expect(page).toHaveURL(`/research/topics?topic=${manualId}`);
  await expect(page.getByRole("heading", { name: "空库首个研究问题", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "补齐目标并激活", exact: true }).click();
  const editor = page.locator("form").filter({ has: page.getByRole("button", { name: "激活课题", exact: true }) });
  await expect(editor).toBeFocused();
  await expect(editor).toBeInViewport();
  await page.getByRole("button", { name: "稍后再说", exact: true }).click();
  const activate = page.getByRole("button", { name: "补齐目标并激活", exact: true });
  await expect(activate).toBeFocused();
  await activate.press("Enter");
  await expect(editor).toBeFocused();
  await page.getByLabel("目标版本", { exact: true }).fill("v1");
  const source = page.getByRole("combobox", { name: /目标来源/ });
  await expect(source).toBeVisible();
  await page.getByRole("button", { name: "使用其他仓库文档路径" }).click();
  await expect(page.getByRole("textbox", { name: /目标来源/ })).toBeEditable();
  await page.getByRole("button", { name: "从文档列表选择" }).click();
  await source.selectOption({ label: "研究路线" });
  await page.getByLabel("目标和验收门槛", { exact: true }).fill("评估冻结样例在两段窗口的风险变化。");
  await page.getByRole("button", { name: "激活课题", exact: true }).click();
  await expect(page.getByRole("button", { name: "发起研究运行", exact: true })).toBeVisible();
  expect(wire.writes().map((request) => request.url.pathname)).toEqual([
    "/api/research/topics", `/api/research/topics/${manualId}/activate`,
  ]);
});

test("resume an interview in an external assistant without copying private answers", async ({ page, context }) => {
  await preferences(page, "zh", "light");
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === `/api/research/topics/${topicId}`) {
      return {
        json: {
          ...activeTopic, goal: null, status: "draft", title: "自选股未来走势", summary: "待核对",
          question: "接下来 20 个交易日里，这只股票有多大比例触及目标？",
          next_step: "你通常什么时候方便看行情？",
          interview: {
            schema_version: "investor_interview_v1", ready: false,
            answers: { symbols: ["000001.SZ"], budget_cny: 34567 },
            review: { 范围: "000001.SZ", 观察期: "20 个交易日", 单笔预算: "34,567 元" },
            assumptions: ["期间触及目标价格不能证明能以该价格卖出。"],
          },
        },
      };
    }
  });
  await page.goto(`/research/topics?topic=${topicId}`);
  await expect(page.getByRole("heading", { name: "访谈草稿" })).toBeVisible();
  await expect(page.getByText("34,567 元")).toBeVisible();
  await page.getByText("检验假设与限制").click();
  await expect(page.getByText(/期间触及目标价格/)).toBeVisible();
  await page.getByRole("button", { name: "复制续谈指令" }).click();
  const text = await page.evaluate(() => navigator.clipboard.readText());
  expect(text).toContain(`finboard_topic_interview_preview(topic_id="${topicId}")`);
  expect(text).not.toMatch(/34567|34,567|000001/);
  await expect(page.getByRole("link", { name: "查看 000001.SZ 走势" })).toHaveAttribute(
    "href", "/research/symbol?symbol=000001.SZ",
  );
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  expect(wire.writes()).toEqual([]);
});

test("topic handoff copies context from a direct topic link", async ({ page, context }) => {
  await preferences(page, "zh", "dark");
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname.endsWith("/coverage")) {
      return { status: 404, json: { detail: "Fixture coverage has not been recorded." } };
    }
  });
  await page.goto(`/research/topics?topic=${topicId}`);
  await expect(page.getByRole("heading", { name: activeTopic.title, exact: true })).toBeVisible();
  await page.getByRole("button", { name: "复制课题交接指令" }).click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
    'finboard_topic_read(topic_id="' + topicId + '", view="context")',
  );
  expect(wire.writes()).toEqual([]);
});
