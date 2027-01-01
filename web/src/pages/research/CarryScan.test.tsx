import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { scanCarry } from "@/lib/carry-scan";
import { carryBatch } from "@/test/single-report";
import { CarryScan } from "./CarryScan";

afterEach(() => vi.unstubAllGlobals());

function show() {
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
    <CarryScan returnDay="2024-01-05" />
  </MemoryRouter></QueryClientProvider>);
}

const final = carryBatch(80);
it("指定复盘日后不接受服务端默认日期，清空日期才可以取最新", async () => {
  const user = userEvent.setup();
  const requests = vi.fn()
    .mockResolvedValueOnce(Response.json(carryBatch(0)))
    .mockResolvedValueOnce(Response.json(carryBatch(0)))
    .mockResolvedValueOnce(Response.json(final));
  vi.stubGlobal("fetch", requests);
  show();
  await user.click(screen.getByRole("button", { name: "带入复盘日" }));
  expect(screen.getByLabelText("复排日期")).toHaveValue("2024-01-05");
  expect(requests).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "按指定日复排" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("已停止合并");
  expect(requests).toHaveBeenCalledTimes(1);
  expect(JSON.parse(requests.mock.calls[0][1].body)).toEqual({ as_of: "2024-01-05" });
  await user.click(screen.getByRole("button", { name: "清除日期" }));
  expect(screen.queryByRole("alert")).toBeNull();
  await user.click(screen.getByRole("button", { name: "用本地最新数据复排" }));
  expect(await screen.findByText(/2025-04-16 · 假设空仓/)).toBeVisible();
  expect(JSON.parse(requests.mock.calls[1][1].body)).toEqual({});
  await user.click(screen.getByRole("button", { name: "带入复盘日" }));
  expect(screen.queryByText(/2025-04-16 · 假设空仓/)).toBeNull();
  expect(requests).toHaveBeenCalledTimes(3);
});

it.each([
  { as_of: "2025-04-17" },
  { releases: ["sample", "other", "limits", "dividends"] },
  { checksums: ["bars1", "changed", "limits1", "actions1"] },
  { verified: true },
  { total: 82 },
  { next_offset: 80 },
  { ranking: { ...final.ranking, complete: false } },
])("拒绝非连续批次和变更的冻结输入 %o", async change => {
  vi.stubGlobal("fetch", vi.fn()
    .mockResolvedValueOnce(Response.json(carryBatch(0)))
    .mockResolvedValueOnce(Response.json({ ...final, ...change })));
  const progress = vi.fn();
  await expect(scanCarry(new AbortController().signal, progress)).rejects.toThrow(/carry_/);
  expect(progress).toHaveBeenCalledExactlyOnceWith({ as_of: final.as_of, completed: 80, total: 81 });
});

it("取消终止后续请求，迟到的末批不会覆盖界面", async () => {
  const user = userEvent.setup();
  let finish!: (value: Response) => void;
  const requests = vi.fn()
    .mockResolvedValueOnce(Response.json(carryBatch(0)))
    .mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve; }));
  vi.stubGlobal("fetch", requests);
  show();
  expect(requests).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "用本地最新数据复排" }));
  expect(await screen.findByText(/已核对 80 \/ 81/)).toBeVisible();
  expect(screen.getByRole("progressbar", { name: "本地复排进度" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "取消复排" }));
  expect(requests.mock.calls[1][1].signal.aborted).toBe(true);
  await act(async () => { finish(Response.json(final)); });
  expect(screen.getByText(/已停止请求/)).toBeVisible();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});

it("旧服务、缺少分红发布和有效空排名可分辨并允许手动重试", async () => {
  const user = userEvent.setup();
  const requests = vi.fn()
    .mockResolvedValueOnce(Response.json({ detail: "Not Found" }, { status: 404 }))
    .mockResolvedValueOnce(Response.json({ detail: "opportunity_release_missing" }, { status: 404 }))
    .mockResolvedValueOnce(Response.json({ ...final, total: 1, ranking: { ...final.ranking, top: [], matched: 0 } }));
  vi.stubGlobal("fetch", requests);
  show();
  const button = () => screen.getByRole("button", { name: "用本地最新数据复排" });
  await user.click(button());
  expect(await screen.findByRole("alert")).toHaveTextContent("当前服务未提供本地复排");
  await user.click(button());
  expect(await screen.findByRole("alert")).toHaveTextContent("分红送转");
  expect(screen.getByRole("link", { name: "查看数据" })).toHaveAttribute("href", expect.stringContaining("opportunity=carry"));
  await user.click(button());
  expect(await screen.findByText(/没有足够候选/)).toBeVisible();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(requests).toHaveBeenCalledTimes(3);
});
