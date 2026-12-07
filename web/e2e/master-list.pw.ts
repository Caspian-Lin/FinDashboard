import { expect, test } from "@playwright/test";
import { activeTopic, evidenceRun, mockApi, preferences } from "./fixtures";

const ids = Array.from({ length: 50 }, (_, i) =>
  ["RR-long", "d".repeat(44), String(i).padStart(2, "0")].join("-"));
const last = ids.at(-1)!;

test("long run list supports keyboard scrolling, collapse and returning to selection", async ({ page }, info) => {
  const mobile = info.project.name === "research";
  await page.setViewportSize(mobile ? { width: 390, height: 520 } : { width: 1400, height: 490 });
  await preferences(page, mobile ? "en" : "zh", mobile ? "light" : "dark");
  await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/research/runs") {
      return { json: ids.map((run_id) => ({ ...evidenceRun, run_id })) };
    }
    if (url.pathname.startsWith("/api/research/runs/RR-long-")) {
      return { json: { ...evidenceRun, run_id: url.pathname.split("/").at(-1) } };
    }
  });
  await page.goto("/research/runs");
  const list = page.getByRole("region", { name: mobile ? /Run list/ : /运行列表/ });
  const filter = page.getByRole("combobox", { name: mobile ? "Status filter" : "状态筛选" });
  const completed = mobile ? "Completed" : "已完成";
  await filter.click();
  await page.getByRole("option", { name: completed, exact: true }).click();
  const row = list.getByRole("button", { name: new RegExp(last) });
  await expect(row).toBeAttached();
  await list.focus();
  await page.keyboard.press("End");
  await expect.poll(() => list.evaluate((element) => element.scrollTop + element.clientHeight >= element.scrollHeight - 2)).toBe(true);
  await expect(filter).toBeInViewport();
  await row.click();
  const detail = page.locator("[data-master-detail]");
  const main = page.getByRole("main");
  await expect(main).toHaveCSS("overflow-y", "clip");

  if (mobile) {
    await expect(list).toBeHidden();
    await expect(detail).toBeFocused();
    await page.getByRole("button", { name: "Back to list" }).click();
    await expect(row).toBeFocused();
  }
  await expect(list).toBeVisible();
  await expect(row).toHaveAttribute("aria-pressed", "true");
  const scroll = await list.evaluate((element) => element.scrollTop);
  expect(scroll).toBeGreaterThan(0);

  if (!mobile) {
    const before = (await detail.boundingBox())!;
    const sidebar = (await page.locator("[data-master-sidebar]").boundingBox())!;
    expect(before.y).toBe(sidebar.y);
    expect(before.height).toBe(sidebar.height);
    await detail.focus();
    await page.keyboard.press("End");
    await expect.poll(() => detail.evaluate((element) => element.scrollTop)).toBeGreaterThan(0);
    await expect.poll(() => list.evaluate((element) => element.scrollTop)).toBeCloseTo(scroll, 0);
    await expect(filter).toBeInViewport();

    const collapse = page.getByRole("button", { name: "折叠列表" });
    await expect(collapse).toBeInViewport();
    await collapse.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("button", { name: "展开列表" })).toBeFocused();
    await expect(list).toBeHidden();
    await expect.poll(() => detail.evaluate((element) => element.clientWidth)).toBeGreaterThan(before.width + 200);
    await page.keyboard.press("Enter");
    await expect(list).toBeVisible();
    await expect.poll(() => list.evaluate((element) => element.scrollTop)).toBeCloseTo(scroll, 0);
  }

  await page.reload();
  if (mobile) {
    await expect(detail).toBeVisible();
    await expect(list).toBeHidden();
    await expect(page.locator('[data-master-sidebar] [aria-pressed="true"]')).toBeAttached();
    await page.getByRole("button", { name: "Back to list" }).click();
    await expect(row).toBeFocused();
  }
  await expect(row).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => list.evaluate((element) => element.scrollTop)).toBeCloseTo(scroll, 0);
  await expect.poll(() => main.evaluate((element) => ({
    top: element.scrollTop,
    horizontalOverflow: element.scrollWidth - element.clientWidth,
  }))).toEqual({ top: 0, horizontalOverflow: 0 });

  await page.goto("/");
  await page.goto("/research/runs");
  await expect(row).toHaveAttribute("aria-pressed", "true");
  await expect(filter).toHaveText(completed);
  await expect.poll(() => list.evaluate((element) => element.scrollTop)).toBeCloseTo(scroll, 0);
});

test("long research run tabs scroll in a single detail pane", async ({ page }) => {
  await page.setViewportSize({ width: page.viewportSize()!.width, height: 640 });
  await preferences(page, "en", "light");
  const detailPath = `/api/research/runs/${evidenceRun.run_id}`;
  await mockApi(page, ({ url }) => {
    if (url.pathname === detailPath) {
      return { json: {
        ...evidenceRun,
        result: { ...evidenceRun.result, equity_curve: [
          { trade_date: "2026-10-29", equity: "100000" },
          { trade_date: "2026-10-30", equity: "102200" },
        ] },
      } };
    }
    if (url.pathname === `${detailPath}/artifacts`) {
      return { json: [{
        artifact_id: "fixture-artifact", sequence: 1, stage: "signals",
        decision_id: null, trace_id: "fixture-trace", parent_trace_ids: [], checksum: "fixture",
        payload: { points: Array.from({ length: 40 }, (_, index) => `fixture-point-${index}`) },
      }] };
    }
  });

  const detail = page.locator("[data-master-detail]");
  const main = page.getByRole("main");
  const tabs = [
    { id: "overview", name: "Overview", end: page.getByRole("button", { name: "Replay", exact: true }) },
    { id: "report", name: "Performance report", end: page.getByRole("heading", { name: "Trade summary", exact: true }) },
  ];
  for (const { id, name, end } of tabs) {
    await page.goto(`/research/runs?run=${evidenceRun.run_id}&tab=${id}`);
    const content = page.getByRole("tabpanel", { name, exact: true });
    await expect(content.getByRole("region", { name: "Result overview" })).toBeVisible();
    if (id === "overview") {
      await content.getByRole("button", { name: "Decision artifacts", exact: true }).click();
      await content.getByRole("row", { name: /signals/ }).click();
      const payload = content.locator("pre").filter({ hasText: "fixture-point-39" });
      await payload.hover({ position: { x: 16, y: 16 } });
      const beforeWheel = await detail.evaluate((element) => element.scrollTop);
      await page.mouse.wheel(0, 180);
      await expect.poll(() => detail.evaluate((element) => element.scrollTop)).toBeGreaterThan(beforeWheel);
    }
    const extraScrollbars = await detail.evaluate((element) => Array.from(element.querySelectorAll("*"))
      .filter((node) => node.clientHeight > 0 && node.scrollHeight > node.clientHeight + 1 &&
        /^(auto|scroll)$/.test(getComputedStyle(node).overflowY))
      .map((node) => node.getAttribute("class")));
    expect.soft(extraScrollbars, `${name} has nested vertical scrollbars`).toEqual([]);
    await detail.focus();
    await page.keyboard.press("End");
    await expect(end).toBeInViewport();
    expect(await main.evaluate((element) => element.scrollTop)).toBe(0);
  }
});

test("run overview fetches decision artifacts only when the user opens the section", async ({ page }) => {
  await preferences(page, "en", "light");
  const path = "/api/research/runs/" + evidenceRun.run_id + "/artifacts";
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === path) return { json: [] };
  });
  await page.goto("/research/runs?run=" + evidenceRun.run_id);
  const show = page.getByRole("button", { name: "Decision artifacts", exact: true });
  await expect(show).toBeVisible();
  await expect(show).toHaveAttribute("aria-expanded", "false");
  expect(wire.requests.filter(({ url }) => url.pathname === path)).toHaveLength(0);
  await show.click();
  await expect(show).toHaveAttribute("aria-expanded", "true");
  await expect.poll(() => wire.requests.filter(({ url }) => url.pathname === path).length).toBe(1);
});

test("an unavailable report deep link can still open artifacts in the overview", async ({ page }) => {
  await preferences(page, "en", "light");
  const detailPath = "/api/research/runs/" + evidenceRun.run_id;
  const wire = await mockApi(page, ({ url }) => {
    if (url.pathname === detailPath) return { json: { ...evidenceRun, status: "failed" } };
    if (url.pathname === detailPath + "/artifacts") return { json: [] };
  });
  await page.goto("/research/runs?run=" + evidenceRun.run_id + "&tab=report");
  await expect(page.getByRole("tab", { name: "Performance report", exact: true })).toBeDisabled();
  await page.getByRole("button", { name: "Decision artifacts", exact: true }).click();
  await expect.poll(() => wire.requests.filter(({ url }) => url.pathname === detailPath + "/artifacts").length).toBe(1);
});

test("the strategy type and saved strategy lists scroll separately in a short window", async ({ page }, info) => {
  const mobile = info.project.name === "research";
  await page.setViewportSize(mobile ? { width: 390, height: 520 } : { width: 1400, height: 490 });
  await preferences(page, "en", mobile ? "dark" : "light");
  const longIds = Array.from({ length: 35 }, (_, index) => "specification-" + "d".repeat(40) + "-" + index);
  await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/research/strategy-specs/registry") {
      return { json: { strategies: longIds.map((kind, index) => ({ kind, name: "Strategy type " + index })) } };
    }
    if (url.pathname === "/api/research/strategy-specs") {
      return { json: longIds.map((strategy_id) => ({ strategy_id, version: 1, spec: { strategy_id } })) };
    }
  });
  await page.goto("/research/strategy");
  const types = page.getByRole("region", { name: /Strategy Type/ });
  const saved = page.getByRole("region", { name: /Saved Strategies/ });
  const lastSaved = new RegExp(longIds.at(-1)!);
  for (const [list, lastRow] of [[types, /Strategy type 34/], [saved, lastSaved]] as const) {
    await expect(list.getByRole("button", { name: lastRow })).toBeAttached();
    await list.focus();
    await page.keyboard.press("End");
    await expect.poll(() => list.evaluate((element) => element.scrollTop + element.clientHeight >= element.scrollHeight - 2)).toBe(true);
  }

  const row = saved.getByRole("button", { name: lastSaved });
  await row.click();
  if (!mobile) await page.getByRole("button", { name: "Collapse lists" }).click();
  await expect(saved).toBeHidden();
  await expect(types).toBeHidden();
  if (mobile) {
    await page.getByRole("button", { name: "Back to list" }).click();
    await expect(row).toBeFocused();
  } else {
    await page.keyboard.press("Enter");
  }
  await expect(row).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => types.evaluate((element) => element.scrollTop + element.clientHeight >= element.scrollHeight - 2)).toBe(true);
});


test("a long topic detail leaves filtering, pagination and list position in place", async ({ page }, info) => {
  const mobile = info.project.name === "research";
  await page.setViewportSize(mobile ? { width: 390, height: 520 } : { width: 1400, height: 600 });
  await preferences(page, "en", mobile ? "light" : "dark");
  const topics = Array.from({ length: 40 }, (_, index) => ({
    ...activeTopic, topic_id: "RT-layout-" + index, title: "Research question " + index,
  }));
  const selected = {
    ...topics[39], topic_id: activeTopic.topic_id,
    question: "What happened in the frozen period? ".repeat(170),
  };
  topics[39] = selected;
  await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/research/topics") {
      const offset = Number(url.searchParams.get("offset") ?? 0);
      return { json: { items: topics.slice(offset, offset + 20), has_more: offset + 20 < topics.length } };
    }
    if (url.pathname === "/api/research/topics/" + selected.topic_id) return { json: selected };
    if (url.pathname.endsWith("/coverage")) return { status: 404, json: { detail: "No coverage fixture" } };
  });
  await page.goto("/research/topics");
  const list = page.getByRole("region", { name: "Topic list" });
  const filter = page.getByRole("combobox", { name: "Filter by status" });
  await filter.selectOption("active");
  await expect(list.getByRole("button", { name: /Research question 0/ })).toBeVisible();
  await page.getByRole("button", { name: "Next page" }).click();
  const pageNumber = page.getByText("Page 2", { exact: true });
  await expect(pageNumber).toBeInViewport();
  const row = list.getByRole("button", { name: new RegExp(selected.title) });
  await row.focus();
  await expect(row).toBeInViewport();
  const position = await list.evaluate((el) => el.scrollTop);
  expect(position).toBeGreaterThan(0);
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL("/research/topics?topic=" + selected.topic_id);
  const detail = page.locator("[data-master-detail]");
  await expect(detail.getByRole("heading", { name: selected.title })).toBeVisible();
  await detail.focus();
  await page.keyboard.press("End");
  await expect.poll(() => detail.evaluate((el) => el.scrollTop)).toBeGreaterThan(200);
  expect(await page.getByRole("main").evaluate((el) => el.scrollTop)).toBe(0);
  expect(await page.evaluate(() => window.scrollY)).toBe(0);
  if (mobile) {
    await expect(list).toBeHidden();
    await page.getByRole("button", { name: "Back to list" }).click();
    await expect(row).toBeFocused();
  }
  await expect(filter).toBeInViewport();
  await expect(filter).toHaveValue("active");
  await expect(pageNumber).toBeInViewport();
  await expect(row).toHaveAttribute("aria-pressed", "true");
  await expect(row).toBeInViewport();
  await expect.poll(() => list.evaluate((el) => el.scrollTop)).toBeCloseTo(position, 0);
});

test("each list and detail route uses the aligned workbench panes", async ({ page }, info) => {
  await page.setViewportSize({ width: 1400, height: 510 });
  await preferences(page, "en", "light");
  await mockApi(page);
  const routes = [
    "/research/topics", "/research/docs", "/research/runs", "/research/experiments",
    "/research/strategy", "/backtest",
  ];
  if (info.project.name === "full") routes.push("/research/simulation");

  for (const route of routes) {
    await test.step(route, async () => {
      await page.goto(route);
      await expect(page.getByRole("main")).toHaveCSS("overflow-y", "clip");
      const sidebar = page.locator("[data-master-sidebar]");
      const detail = page.locator("[data-master-detail]");
      await expect(sidebar).toBeVisible();
      await expect(detail).toBeVisible();
      const left = (await sidebar.boundingBox())!;
      const right = (await detail.boundingBox())!;
      expect(left.y).toBe(right.y);
      expect(left.height).toBe(right.height);
      expect(right.y + right.height).toBeLessThanOrEqual(510);
    });
  }
});
