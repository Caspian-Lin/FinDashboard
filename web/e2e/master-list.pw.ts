import { expect, test } from "@playwright/test";
import { evidenceRun, mockApi, preferences } from "./fixtures";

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
  await expect(row).toHaveAttribute("aria-pressed", "true");
  const scroll = await list.evaluate((element) => element.scrollTop);

  const detail = page.locator("[data-master-detail]");
  const oldWidth = await detail.evaluate((element) => element.clientWidth);
  const collapse = page.getByRole("button", { name: mobile ? "Collapse lists" : "折叠列表" });
  await collapse.focus();
  await page.keyboard.press("Enter");
  const expand = page.getByRole("button", { name: mobile ? "Expand lists" : "展开列表" });
  await expect(expand).toBeFocused();
  await expect(list).toBeHidden();
  if (!mobile) {
    await expect.poll(() => detail.evaluate((element) => element.clientWidth)).toBeGreaterThan(oldWidth + 200);
  }
  await page.keyboard.press("Enter");
  await expect(row).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => list.evaluate((element) => element.scrollTop)).toBeCloseTo(scroll, 0);

  await page.reload();
  await expect(row).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => list.evaluate((element) => element.scrollTop)).toBeCloseTo(scroll, 0);
  const main = page.getByRole("main");
  await expect.poll(() => main.evaluate((element) => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
  await main.evaluate((element) => { element.scrollTop = element.scrollHeight; });
  await expect.poll(() => main.evaluate((element) => element.scrollTop)).toBeGreaterThan(0);
  await expect.poll(() => list.evaluate((element) => element.scrollTop)).toBeCloseTo(scroll, 0);

  await page.goto("/");
  await page.goto("/research/runs");
  await expect(row).toHaveAttribute("aria-pressed", "true");
  await expect(filter).toHaveText(completed);
  await expect.poll(() => list.evaluate((element) => element.scrollTop)).toBeCloseTo(scroll, 0);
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

  await saved.getByRole("button", { name: lastSaved }).click();
  await expect(saved.getByRole("button", { name: lastSaved })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Collapse lists" }).click();
  await expect(saved).toBeHidden();
  await expect(types).toBeHidden();
  await page.keyboard.press("Enter");
  await expect(saved.getByRole("button", { name: lastSaved })).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => types.evaluate((element) => element.scrollTop + element.clientHeight >= element.scrollHeight - 2)).toBe(true);
});
