import { chromium } from "@playwright/test";
import { writeFile } from "node:fs/promises";
import { parseArgs } from "node:util";

const { values: options } = parseArgs({
  options: {
    url: { type: "string", default: "http://127.0.0.1:8067" },
    samples: { type: "string", default: "7" },
    output: { type: "string" },
    "check-budget": { type: "boolean" },
    case: { type: "string", multiple: true },
    "worker-job": { type: "string" },
  },
});

const origin = new URL(options.url);
if (!["127.0.0.1", "localhost", "[::1]"].includes(origin.hostname) || origin.protocol !== "http:") {
  throw new Error("Use the loopback benchmark server.");
}
const sampleCount = Number(options.samples);
if (!Number.isInteger(sampleCount) || sampleCount < 1) throw new Error("--samples must be a positive integer.");
const runPath = "/api/research/runs/RR-web-read-benchmark-0000";

function requestIs(path, queryName, queryValue) {
  return (url) => url.pathname === path && (!queryName || url.searchParams.get(queryName) === queryValue);
}

function navigate(path, apiPath, ready) {
  return { run: (page) => page.goto(path), response: requestIs(apiPath), ready };
}

const data = navigate("/data", "/api/data/catalog");
const jobs = navigate("/jobs", "/api/jobs", (page) =>
  page.getByText("BJ-web-read-benchmark-0000", { exact: true }).waitFor());
const cases = {
  "data-cold": data,
  "data-datasets": {
    setup: data,
    run: (page) => page.getByRole("tab", { name: "Datasets", exact: true }).click(),
    response: requestIs("/api/data/catalog"),
  },
  "topics-cold": navigate("/research/topics", "/api/research/topics", (page) =>
    page.getByText("Benchmark research topic 0000", { exact: true }).first().waitFor()),
  "topic-deep-link": navigate("/research/topics?topic=RT-web-read-benchmark-0000",
    "/api/research/topics/RT-web-read-benchmark-0000"),
  "jobs-cold": jobs,
  "jobs-page-2": {
    setup: jobs,
    run: (page) => page.getByRole("button", { name: "Next page", exact: true }).click(),
    response: requestIs("/api/jobs", "offset", "10"),
    ready: (page) => page.getByText("BJ-web-read-benchmark-0010", { exact: true }).waitFor(),
  },
  "jobs-failed": {
    setup: jobs,
    run: async (page) => {
      await page.getByRole("combobox", { name: "Filter by status" }).click();
      await page.getByRole("option", { name: "Failed", exact: true }).click();
    },
    response: requestIs("/api/jobs", "status", "failed"),
  },
  "runs-cold": navigate("/research/runs", "/api/research/runs", (page) =>
    page.getByText("RR-web-read-benchmark-0000", { exact: true }).waitFor()),
  "run-overview": navigate("/research/runs?run=RR-web-read-benchmark-0000", runPath, (page) =>
    page.getByRole("tab", { name: "Overview", exact: true }).waitFor()),
};

if (options["worker-job"]) {
  const id = options["worker-job"];
  const path = "/api/jobs/" + encodeURIComponent(id);
  cases["worker-job-refresh"] = {
    setup: navigate("/jobs?status=succeeded&job=" + encodeURIComponent(id), "/api/jobs"),
    run: (page) => page.reload(),
    response: requestIs(path),
    checkBody: (job) => job.status === "running",
  };
}

async function execute(page, scenario) {
  const responsePromise = page.waitForResponse((response) => scenario.response(new URL(response.url())));
  const [response] = await Promise.all([responsePromise, scenario.run(page)]);
  if (!response.ok()) throw new Error("HTTP " + response.status() + " on " + new URL(response.url()).pathname);
  if (scenario.checkBody && !scenario.checkBody(await response.json())) {
    throw new Error("The benchmark worker did not return a running job.");
  }
  await page.locator("main").getByRole("heading", { level: 1 }).waitFor();
  if (scenario.ready) await scenario.ready(page);
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
}

function responseTiming(header) {
  return Object.fromEntries((header ?? "").split(/,\s*/).flatMap((part) => {
    const match = /^([\w-]+);(?:dur|desc)=([0-9.]+)$/.exec(part);
    return match ? [[match[1], Number(match[2])]] : [];
  }));
}

async function capture(response) {
  const pathname = new URL(response.url()).pathname;
  const headers = response.headers();
  const sizes = await response.request().sizes();
  const timing = response.request().timing();
  return {
    pathname,
    status: response.status(),
    requestId: headers["x-finboard-benchmark-id"],
    bytes: sizes.responseBodySize,
    ttfbMs: timing.responseStart - timing.requestStart,
    ...responseTiming(headers["server-timing"]),
  };
}

function percentile(values, p) {
  if (!values.length) return null;
  const sorted = [...values].sort((left, right) => left - right);
  return Math.round(sorted[Math.ceil(sorted.length * p) - 1] * 100) / 100;
}

function aggregate(samples) {
  const passing = samples.filter((sample) => !sample.error);
  const metrics = {
    readyMs: (sample) => sample.readyMs,
    apiRequests: (sample) => sample.requests.length,
    bytes: (sample) => sample.requests.reduce((sum, response) => sum + response.bytes, 0),
    artifactRequests: (sample) => sample.requests.filter((request) => request.pathname === runPath + "/artifacts").length,
    sqlQueries: (sample) => sample.requests.reduce((sum, response) => sum + response.queries, 0),
    apiTotalMs: (sample) => sample.requests.reduce((sum, response) => sum + response.api, 0),
    sqlTotalMs: (sample) => sample.requests.reduce((sum, response) => sum + response.sql, 0),
    checkoutTotalMs: (sample) => sample.requests.reduce((sum, response) => sum + response.checkout, 0),
    maxTtfbMs: (sample) => Math.max(...sample.requests.map((response) => response.ttfbMs)),
  };
  return {
    count: samples.length,
    failed: samples.length - passing.length,
    failureRate: (samples.length - passing.length) / samples.length,
    ...Object.fromEntries(Object.entries(metrics).map(([key, accessor]) => {
      const values = passing.map(accessor);
      return [key, { p50: percentile(values, 0.5), p95: percentile(values, 0.95) }];
    })),
  };
}

const selection = options.case ?? Object.keys(cases);
for (const name of selection) {
  if (!cases[name]) throw new Error("Unknown case: " + name);
}
const browser = await chromium.launch();
const perCase = Object.fromEntries(selection.map((name) => [name, []]));
try {
  for (let i = 0; i < sampleCount; i++) {
    for (const name of selection) {
      const scenario = cases[name];
      const context = await browser.newContext({ viewport: { width: 1440, height: 820 }, baseURL: origin.origin });
      try {
        await context.addInitScript(() => localStorage.setItem("finboard-lang", "en"));
        const page = await context.newPage();
        page.setDefaultTimeout(10_000);
        if (scenario.setup) {
          await execute(page, scenario.setup);
          await page.waitForLoadState("networkidle");
        }
        const captures = [];
        page.on("response", (response) => {
          if (new URL(response.url()).pathname.startsWith("/api/")) {
            captures.push(capture(response).catch(() => ({ error: "Response body interrupted" })));
          }
        });
        const started = performance.now();
        await execute(page, scenario);
        const readyMs = performance.now() - started;
        await page.waitForLoadState("networkidle");
        const requests = await Promise.all(captures);
        const failed = requests.filter((request) =>
          !request.requestId || request.status >= 400 || request.error ||
          ![request.api, request.sql, request.queries, request.checkout, request.checkouts].every(Number.isFinite));
        if (failed.length) throw new Error("Unsuccessful read or missing timing: " + JSON.stringify(failed));
        if (options["check-budget"] && name === "run-overview") {
          const bytes = requests.reduce((total, response) => total + response.bytes, 0);
          const queries = requests.reduce((total, response) => total + response.queries, 0);
          if (requests.length > 2 || queries > 2 || bytes > 70_000 ||
              requests.some((request) => request.pathname === runPath + "/artifacts")) {
            throw new Error("Run overview exceeds the fixture's request, query or payload budget.");
          }
        }
        perCase[name].push({ readyMs, requests });
      } catch (error) {
        perCase[name].push({ error: error.message });
        console.error(name, error.message);
      } finally {
        await context.close();
      }
    }
  }
  const summaries = Object.fromEntries(Object.entries(perCase).map(([name, samples]) => [name, aggregate(samples)]));
  const result = { chromium: browser.version(), summaries, samples: perCase };
  if (options.output) await writeFile(options.output, JSON.stringify(result, null, 2) + "\n");
  console.log(JSON.stringify(summaries));
  if (Object.values(summaries).some(({ failed }) => failed)) process.exitCode = 1;
} finally {
  await browser.close();
}
