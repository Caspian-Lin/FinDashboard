import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { failedJob, mockApi, preferences, releaseId, topicId } from "./fixtures";

test("the desktop workbench adds its window controls to the Web toolbar", async ({ page }, info) => {
  test.skip(info.project.name !== "research", "The desktop workbench runs the research edition.");
  await preferences(page, "en", "dark");
  await mockApi(page);
  await page.goto("/research/strategy");
  const header = page.locator("[data-finboard-workbench-header]");
  const tools = header.getByRole("button", { name: "Research tools" });
  await expect(tools).toBeVisible();
  await expect(header).toHaveCSS("padding-right", "16px");
  await expect(page.locator("finboard-window-frame")).toHaveCount(0);

  const bootstrap = readFileSync(new URL("../../desktop/ui/window-frame.js", import.meta.url), "utf8");
  const stylesheet = readFileSync(new URL("../../desktop/ui/window-frame.css", import.meta.url), "utf8");
  await page.addInitScript({ content: `
    const workbench = new EventTarget();
    let maximized = false;
    workbench.postMessage = (action) => {
      if (action === "finboard-window:toggle_maximize") maximized = !maximized;
      if (action === "finboard-window:toggle_maximize" || action === "finboard-window:is_maximized") {
        setTimeout(() => workbench.dispatchEvent(new MessageEvent("message", {
          data: maximized ? "finboard-window:maximized" : "finboard-window:normal"
        })));
      }
    };
    Object.defineProperty(window.chrome ??= {}, "webview", { value: workbench });
    (${bootstrap})({ window: "research", origin: location.origin, stylesheet: ${JSON.stringify(stylesheet)} });
  ` });
  await page.reload();
  await expect(tools).toBeVisible();
  const minimize = header.getByRole("button", { name: "Minimize", exact: true });
  const maximize = header.getByRole("button", { name: "Maximize", exact: true });
  const close = header.getByRole("button", { name: "Close", exact: true });
  await expect(close).toBeVisible();
  await expect(header).toHaveCSS("-webkit-app-region", "drag");
  await tools.click();
  await expect(tools).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("Escape");

  for (const width of [1020, 800, 390, 330]) {
    await page.setViewportSize({ width, height: 800 });
    const theme = header.getByRole("button", { name: "Toggle theme" });
    const boxes = await Promise.all([tools, theme, minimize, maximize, close].map((button) => button.boundingBox()));
    const first = boxes[0];
    if (!first) throw new Error("Missing embedded toolbar bounds");
    let right = first.x;
    for (const box of boxes) {
      if (!box) throw new Error("Missing embedded toolbar bounds");
      expect(box.x).toBeGreaterThanOrEqual(right - 1);
      expect(Math.abs(box.y + box.height / 2 - first.y - first.height / 2)).toBeLessThan(2);
      right = box.x + box.width;
    }
    expect(right).toBeLessThanOrEqual(width - 7);
  }
  await maximize.click();
  const restore = header.getByRole("button", { name: "Restore", exact: true });
  await expect(restore).toBeVisible();
  await restore.click();
  await expect(maximize).toBeVisible();
  await tools.click();
  await expect(tools).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("Escape");
  await header.getByRole("button", { name: "Toggle theme" }).click();
  await expect(page.locator("html")).toHaveClass("light");

  // An installed desktop may reconnect to the previous image's Web markup.
  await header.evaluate((row) => {
    row.removeAttribute("data-finboard-workbench-header");
    const help = row.querySelector("[data-finboard-research-help]");
    help?.removeAttribute("data-finboard-research-help");
    help?.removeAttribute("aria-label");
    const label = help?.querySelector("span");
    if (label) label.replaceWith(document.createTextNode(label.textContent ?? ""));
  });
  await page.getByRole("button", { name: "Open menu" }).click();
  const menu = page.getByRole("dialog", { name: "Navigation menu" });
  await expect(menu).toBeVisible();
  const embeddedMaximize = page.locator('finboard-window-frame button[data-action="toggle_maximize"]');
  await embeddedMaximize.click();
  await expect(embeddedMaximize).toHaveAttribute("aria-label", "Restore");
  await expect(menu).toBeVisible();
});

test("home, keyboard skip, edition boundaries, and old URLs", async ({ page }, info) => {
  const research = info.project.name === "research";
  await preferences(page, research ? "en" : "zh", research ? "light" : "dark");
  const wire = await mockApi(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: research ? "Research overview" : "工作总览", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
  await expect(page.getByRole("link", { name: "Check exposure drift" })).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("lang", research ? "en" : "zh-CN");
  await page.keyboard.press("Tab");
  await expect(page.locator(":focus")).toHaveAttribute("href", "#main-content");
  await page.keyboard.press("Enter");
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);

  if (research) {
    await page.getByRole("button", { name: "Open menu" }).click();
    const menu = page.getByRole("dialog", { name: "Navigation menu" });
    await expect(menu).toBeVisible();
    await expect(menu.getByRole("link", { name: "Live trading", exact: true })).toHaveCount(0);
    await menu.getByRole("link", { name: "Settings", exact: true }).click();
    await expect(menu).toBeHidden();
    await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();

    for (const path of ["/live", "/positions", "/orders", "/fills", "/control"]) {
      await page.goto(`${path}?order=OD-fixture#detail`);
      await expect(page.getByRole("heading", { name: "Live trading requires the full edition" })).toBeVisible();
      expect(new URL(page.url()).search + new URL(page.url()).hash).toBe("?order=OD-fixture#detail");
    }
    await page.goto("/research/simulation?session=SIM-S-fixture");
    await expect(page.getByRole("heading", { level: 1 })).toContainText("full edition");
    expect(wire.requests.filter((entry) => /^\/api\/(account|orders|positions|fills|control|health|simulation)(\/|$)/.test(entry.url.pathname))).toEqual([]);
  } else {
    await page.getByRole("link", { name: "实盘", exact: true }).click();
    await expect(page).toHaveURL(/\/live$/);
  }

  await page.goto('/data?tab=datasets&dataset=bars&release=' + releaseId + '#data');
  const data = new URL(page.url());
  expect(data.searchParams.get("dataset")).toBe("bars");
  expect(data.searchParams.get("release")).toBe(releaseId);
  expect(data.hash).toBe("#data");

  await page.goto("/backtest?preset=example#saved");
  await expect(page).toHaveURL(/\/backtest\?preset=example#saved$/);

  await page.goto("/research?from=old#saved");
  await expect(page.getByRole("heading", { name: research ? "Research overview" : "研究总览", exact: true })).toBeVisible();
  await expect(page).toHaveURL(/\/research\?from=old#saved$/);
  for (const legacy of [
    '/research/workbench?topic=' + topicId + '#handoff',
    "/research/agent-connect",
    "/research/data?tab=releases",
    "/strategies?preset=example#saved",
  ]) {
    await page.goto(legacy);
    await expect(page.getByRole("main").getByText("404", { exact: true })).toBeVisible();
  }
  await page.goto("/fixture-route-missing");
  await expect(page.getByRole("heading", { level: 1 })).toContainText(research ? /does not exist|has been moved/i : /不存在|已被移动/);
  await expect(page.getByRole("main").getByRole("link", { name: research ? /Research/i : /研究/ })).toHaveAttribute("href", "/");
  expect(wire.unexpected).toEqual([]);
});

test("settings guides empty research instances and resumes after an import", async ({ page }, info) => {
  test.skip(info.project.name !== "research", "The empty-instance guide belongs to the research edition.");
  await preferences(page, "zh", "dark");
  let imported = false;
  await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/data/catalog") return { json: imported
      ? { total: 1, items: [{ status: "stale", release: { release_id: "synthetic-starter-v1" } }] }
      : { total: 0, items: [] } };
  });
  await page.goto("/settings");
  await expect(page.getByText(/当前没有可用发布/)).toBeVisible();
  await expect(page.getByRole("link", { name: "导入研究数据" })).toHaveAttribute("href", "/data?tab=sync#release-bundles");
  await expect(page.getByText("未配置", { exact: true })).toBeVisible();
  await page.getByLabel("界面语言").selectOption("en");
  await page.getByRole("combobox", { name: /Theme/ }).selectOption("light");
  await expect(page.locator("html")).toHaveClass("light");
  await expect(page.getByRole("heading", { name: "System Diagnostics", exact: true })).toBeVisible();
  imported = true;
  await page.getByRole("button", { name: "Refresh Diagnostics" }).click();
  await expect(page.getByRole("link", { name: "Open Research Topics" })).toHaveAttribute("href", "/research/topics");
  await expect(page.getByRole("link", { name: "Open Strategy Studio" })).toHaveAttribute("href", "/research/strategy");
});

test("bundle cancellation survives a reload while the worker is cleaning up", async ({ page }, info) => {
  test.skip(info.project.name !== "research", "Exercise the installed workbench layout.");
  await preferences(page, "zh", "dark");
  const importId = "BJ-fixture-bundle-import";
  const path = `/api/jobs/${importId}`;
  const job = {
    ...failedJob, job_id: importId, kind: "release_bundle", queue: "data", status: "running",
    phase: "bundle_extract", attempt: 1, finished_at: null, archived_at: null,
    error_code: null, error_summary: null,
  };
  await page.addInitScript((id) => localStorage.setItem("finboard-release-bundle-import-job", id), importId);
  const wire = await mockApi(page, ({ method, url }) => {
    if (url.pathname === `${path}/cancel` && method === "POST") {
      job.status = "cancel_requested";
      return { json: job };
    }
    if (url.pathname === path) return { json: job };
  });
  await page.goto("/data?tab=sync#release-bundles");
  const panel = page.getByRole("region", { name: "冻结发布包" });
  await expect(panel.getByRole("status")).toContainText("正在解包并校验文件");
  await panel.getByRole("button", { name: "取消", exact: true }).click();
  await expect(panel.getByRole("status")).toContainText("取消中");
  await page.reload();
  await expect(panel.getByRole("status")).toContainText("取消中");
  job.status = "cancelled";
  await expect(panel.getByRole("status")).toContainText("已取消");
  await page.reload();
  await expect(panel.getByRole("status")).toContainText("已取消");
  await expect(panel.getByRole("button", { name: "取消", exact: true })).toHaveCount(0);
  expect(wire.writes().map(({ method, url }) => [method, url.pathname])).toEqual([["POST", `${path}/cancel`]]);
});

test("data imports and the job list use the same progress presentation", async ({ page }, info) => {
  const research = info.project.name === "research";
  await preferences(page, "en", research ? "light" : "dark");
  const importId = "BJ-fixture-import-progress";
  const job = {
    ...failedJob, job_id: importId, kind: "release_bundle", queue: "data", status: "running",
    phase: "bundle_extract", progress_done: 2, progress_total: 4 as number | null,
    finished_at: null, archived_at: null, error_code: null, error_summary: null,
  };
  await page.addInitScript((id) => localStorage.setItem("finboard-release-bundle-import-job", id), importId);
  await mockApi(page, ({ url }) => {
    if (url.pathname === "/api/jobs/" + importId) return { json: job };
    if (url.pathname === "/api/jobs/" + importId + "/research-links") {
      return { json: { topic_ids: [], run_ids: [] } };
    }
    if (url.pathname === "/api/jobs") return { json: [job], headers: { "X-Total-Count": "1" } };
  });
  await page.goto("/data?tab=sync#release-bundles");
  const bundle = page.locator("#release-bundles [data-job-progress]");
  const bundleBar = bundle.getByRole("progressbar");
  await expect(bundleBar).toHaveAttribute("aria-valuetext", "2 / 4 · 50%");
  await expect(bundle).toContainText("Extracting and verifying files");
  await expect(bundleBar).toHaveCSS("height", "6px");
  const getBarStyle = (el: Element) => [
    getComputedStyle(el).borderRadius,
    getComputedStyle(el).backgroundColor,
    getComputedStyle(el.firstElementChild!).backgroundColor,
  ];
  const style = await bundleBar.evaluate(getBarStyle);
  await page.locator("#release-bundles").getByRole("link", { name: "View job" }).click();
  const row = page.getByRole("row", { name: new RegExp(importId) }).locator('[data-variant="row"]');
  const rowBar = row.getByRole("progressbar");
  await expect(rowBar).toHaveCSS("height", "6px");
  await expect(rowBar).toHaveAttribute("aria-valuetext", "2 / 4 · 50%");
  await expect(row).toContainText("Extracting and verifying files");
  expect(await rowBar.evaluate(getBarStyle)).toEqual(style);
  const details = page.locator('[data-job-progress][data-variant="detail"]');
  await expect(details.getByRole("progressbar")).toHaveAttribute("aria-valuetext", "2 / 4 · 50%");
  expect(await details.getByRole("progressbar").evaluate(getBarStyle)).toEqual(style);
  if (research) {
    const tableViewport = page.getByRole("table").locator("..");
    await expect(tableViewport).toHaveCSS("scrollbar-width", "thin");
    await tableViewport.evaluate((el) => { el.scrollLeft = el.scrollWidth; });
    await expect.poll(() => tableViewport.evaluate((el) => el.scrollLeft)).toBeGreaterThan(0);
  }

  job.progress_total = null;
  await page.reload();
  await expect(row).toContainText("Extracting and verifying files");
  await expect(rowBar).toHaveCount(0);
  await page.goto("/data?tab=sync#release-bundles");
  await expect(bundle).toContainText("Extracting and verifying files");
  await expect(bundleBar).toHaveCount(0);
});

test("live pages only read fixtures and dismiss a cancellation confirmation", async ({ page }, info) => {
  test.skip(info.project.name !== "full", "Only the full edition displays the existing live surfaces.");
  await preferences(page, "zh", "dark");
  const wire = await mockApi(page);
  await page.goto("/orders");
  await expect(page.getByRole("row", { name: /510300.SH/ })).toHaveCount(1);
  await page.getByRole("row", { name: /510300.SH/ }).getByRole("button", { name: "撤单", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("ORD-FIXTURE-ONLY");
  await expect(dialog.getByRole("button", { name: /确认撤/ })).toBeVisible();
  expect(wire.writes()).toEqual([]);
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  for (const path of ["/live", "/positions", "/fills", "/control"]) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
  }
  expect(wire.writes()).toEqual([]);
  expect(wire.unexpected).toEqual([]);
});

test("direct navigation renders the remaining shared routes with one page heading", async ({ page }, info) => {
  const research = info.project.name === "research";
  await preferences(page, research ? "en" : "zh", research ? "light" : "dark");
  const wire = await mockApi(page);
  for (const path of [
    "/", "/research/tools", "/research/factors", "/research/strategy", "/research/strategy-explanation",
    "/research/portfolio", "/research/docs", "/backtest",
  ]) {
    await test.step(path, async () => {
      await page.goto(path);
      await expect(page).toHaveURL(path);
      const heading = page.getByRole("main").getByRole("heading", { level: 1 });
      await expect(heading).toBeVisible();
      await expect(heading).not.toContainText(/页面出错了|Something went wrong/);
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    });
  }
  expect(wire.writes()).toEqual([]);
});
