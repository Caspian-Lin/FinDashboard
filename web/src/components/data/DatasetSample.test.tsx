import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { symbolApi } from "@/lib/symbol-review";
import { DatasetSample } from "./DatasetSample";

it("只在本地报告异常样例，重试拒绝错发布与错标的后可恢复", async () => {
  const row = {
    as_of: "2024-01-03T16:00:00+08:00", visible_rows: 1, url: "/data?release=DR-target",
    source: {
      release_id: "DR-target", source: "tushare", kind: "bars", version: "v1", adjustment: "none",
      start_date: "2024-01-02", end_date: "2024-01-05", quality_status: "passed", release_checksum: "checksum",
      name: "样例", symbol: "000642.SZ", market: "a_share", instrument_type: "stock",
      listing_board: "szse_main", first_date: "2024-01-02", last_date: "2024-01-05", row_count: 4,
    },
    fields: [{ key: "close", label: "收盘", type: "double", unit: "元" }],
    rows: [{ close: 12.5 }],
  };
  const sample = vi.spyOn(symbolApi, "sample")
    .mockResolvedValueOnce([] as unknown as typeof row)
    .mockResolvedValueOnce({ ...row, source: { ...row.source, release_id: "DR-other" } })
    .mockResolvedValueOnce({ ...row, source: { ...row.source, symbol: "000999.SZ" } })
    .mockResolvedValueOnce(row);
  const client = new QueryClient();
  render(<QueryClientProvider client={client}>
    <MemoryRouter><DatasetSample release={row.source.release_id} symbol={row.source.symbol} /></MemoryRouter>
  </QueryClientProvider>);
  for (let i = 0; i < 3; i++) {
    expect(await screen.findByText(/样例格式异常/)).toBeInTheDocument();
    expect(screen.queryByText("12.5")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /重试/ }));
    await waitFor(() => expect(client.isFetching()).toBe(0));
  }
  expect(await screen.findByText("12.5")).toBeInTheDocument();
  expect(sample).toHaveBeenCalledTimes(4);
  sample.mockRestore();
});

it("按中文过滤真实样例，保留空值和零，链接携带日期和发布", async () => {
  const asOf = "2024-01-03T16:00:00+08:00";
  const source = {
    release_id: "DR-642", source: "tushare", kind: "bars", version: "1", adjustment: "none",
    start_date: "2024-01-02", end_date: "2024-01-05", quality_status: "passed", release_checksum: "checksum",
    name: "测试银行", symbol: "000642.SZ", market: "a_share", instrument_type: "stock",
    listing_board: "szse_main", first_date: "2024-01-02", last_date: "2024-01-05", row_count: 4,
  };
  const sample = vi.spyOn(symbolApi, "sample").mockResolvedValue({
    as_of: asOf, source, visible_rows: 2, rows: [{ volume: 0, amount: null }],
    fields: [
      { key: "volume", label: "成交量", type: "double", unit: "股" },
      { key: "amount", label: "成交额", type: "double", unit: "元" },
    ],
    url: "/data?release=DR-642",
  });
  render(<QueryClientProvider client={new QueryClient()}>
    <MemoryRouter><DatasetSample release={source.release_id} symbol={source.symbol} asOf={asOf} /></MemoryRouter>
  </QueryClientProvider>);
  expect(await screen.findByText("成交量")).toBeInTheDocument();
  expect(screen.getByText("0")).toBeInTheDocument();
  expect(screen.getByText("—")).toBeInTheDocument();
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "成交额" } });
  expect(screen.queryByText("成交量")).not.toBeInTheDocument();
  expect(screen.getByText("成交额")).toBeInTheDocument();
  expect(sample).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("link")).toHaveAttribute("href", "/research/symbol?symbol=000642.SZ&release=DR-642&date=2024-01-03");
  sample.mockRestore();
});
