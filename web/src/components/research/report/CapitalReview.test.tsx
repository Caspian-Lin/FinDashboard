import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { capitalReview } from "@/test/capital-review";
import { CapitalReview } from "./CapitalReview";

const runId = "RR-capital", start = "2025-01-02", end = "2025-12-31";
const sample = capitalReview(runId, start, end, "frozen");
afterEach(() => vi.unstubAllGlobals());

function show() {
  const pickDay = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}>
    <CapitalReview runId={runId} start={start} end={end} checksum="frozen" pickDay={pickDay} />
  </QueryClientProvider>);
  return pickDay;
}

it("展开才加载，只对照有完整证据的档位，受阻日期能回到账本", async () => {
  const fetch = vi.fn<(path: string) => Promise<Response>>().mockResolvedValue(Response.json(sample));
  vi.stubGlobal("fetch", fetch);
  const pickDay = show();
  expect(fetch).not.toHaveBeenCalled();
  await userEvent.click(screen.getByText(/资金能否买到目标组合/));
  const table = await screen.findByRole("table");
  expect(fetch.mock.calls[0][0]).toContain("RR-capital/interval?start=2025-01-02&end=2025-12-31&view=capital");
  expect(screen.getByText(/可配对 2 \/ 4/)).toHaveTextContent("缺记录 1 次，证据不一致 1 次");
  expect(screen.getByText(/全程另有 1 次/)).toBeVisible();
  expect(within(table).getByRole("row", { name: /200,000/ })).toHaveTextContent("1 / 0");
  expect(within(table).getByRole("row", { name: /500,000/ })).toHaveTextContent("1 / 1");
  await userEvent.click(within(table).getByRole("button", { name: /2025-01-02/ }));
  expect(pickDay).toHaveBeenCalledWith(start);
});

it("证据错位可重试，空记录不视为零阻塞", async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json({ ...sample, provenance: { status: "completed", result_checksum: "wrong" } }))
    .mockResolvedValueOnce(Response.json({ ...sample, assessed: 0, decisions: 2, tiers: [] }));
  vi.stubGlobal("fetch", fetch);
  show();
  await userEvent.click(screen.getByText(/资金能否买到目标组合/));
  await userEvent.click(await screen.findByRole("button", { name: "重试资金核对" }));
  expect(await screen.findByText(/无法判断资金是否足够/)).toBeVisible();
  expect(screen.queryByRole("table")).toBeNull();
});
