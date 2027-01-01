import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { loadRunPeriods, validPeriod, type PerformanceView } from "@/lib/period-performance";
import { PeriodComparison } from "./PeriodComparison";

const period = {
  status: "completed" as const, anchor_date: "2025-06-26",
  requested_start: "2025-06-27", requested_end: "2026-06-26",
  observed_start: "2025-06-27", observed_end: "2026-06-26", observations: 240,
  net_return: 0.02, max_drawdown: 0.1,
  benchmark_return: null, excess_return: null, cash_returns: { demand: null, treasury: 0.015 },
};
const sample: PerformanceView = {
  schema_version: "performance_v1", run_id: "RR-review", cash_reference: "cn_cash_v1",
  period, years: [], trailing_12m: period,
  previous_12m: { status: "unsupported", reason: "short_history" },
  benchmark: { status: "unavailable", reason: "benchmark_calendar_mismatch",
    source: "frozen_symbol", symbol: "000300.SH", observations: 0, release_id: "DR-frozen" },
  provenance: { result_checksum: "exact" },
};

afterEach(() => vi.unstubAllGlobals());

describe("同期对照的缺失与身份", () => {
  it("现金缺期时不展示假差额，显式切换后用可用利率或零息情景", async () => {
    render(<MemoryRouter initialEntries={["/research/runs?run=RR-review&topic=RT-sale"]}>
      <PeriodComparison data={sample} />
    </MemoryRouter>);
    expect(screen.getByText(/缺少完整利率/)).toBeVisible();
    expect(screen.getByText(/基准日期与账本不齐/)).toBeVisible();
    expect(screen.getByRole("link", { name: "核查基准发布" }))
      .toHaveAttribute("href", "/data?release=DR-frozen&fromRun=RR-review&topic=RT-sale");
    const recent = screen.getByRole("row", { name: /近 12 个月/ });
    expect(within(recent).getAllByText("—")).toHaveLength(4);
    const selector = screen.getByRole("combobox", { name: "现金参照" });
    await userEvent.selectOptions(selector, "treasury");
    expect(within(recent).getByText("+1.50%")).toBeVisible();
    expect(within(recent).getByText("+0.50")).toBeVisible();
    await userEvent.selectOptions(selector, "zero");
    expect(within(recent).getByText("0.00%")).toBeVisible();
    expect(within(recent).getByText("+2.00")).toBeVisible();
    expect(within(recent).getAllByText("—")).toHaveLength(2);
  });

  it("近期跑赢市场但未覆盖所选现金机会成本时，切换参照同步更新提醒", async () => {
    const recent = { ...period, net_return: 0.01, benchmark_return: -0.04, excess_return: 0.05 };
    render(<MemoryRouter initialEntries={["/research/runs?run=RR-review&cash_basis=treasury"]}>
      <PeriodComparison data={{ ...sample, trailing_12m: recent, period: recent,
        benchmark: { ...sample.benchmark, status: "available", reason: null } }} />
    </MemoryRouter>);
    expect(screen.getByText("近 12 个月净收益低于现金参照（3 个月国债）0.50 个百分点。")).toBeVisible();
    expect(screen.queryByText(/落后基准/)).toBeNull();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "现金参照" }), "zero");
    expect(screen.queryByText(/低于现金参照/)).toBeNull();
  });

  it("拒绝区间、运行或校验和错位的响应", async () => {
    const response = vi.fn();
    vi.stubGlobal("fetch", response);
    const load = () => loadRunPeriods("RR-review", "2025-06-27", "2026-06-26", "exact");
    for (const mismatch of [{ run_id: "RR-other" }, { provenance: { result_checksum: "different" } },
      { trailing_12m: { ...period, excess_return: 0 } },
      { trailing_12m: { ...period, benchmark_return: 0, excess_return: 0 } },
      { period: { ...period, cash_returns: {} } },
      { period: { ...period, requested_end: "2026-06-27" } }]) {
      response.mockResolvedValueOnce(new Response(JSON.stringify({ ...sample, ...mismatch })));
      await expect(load()).rejects.toThrow("performance_report_mismatch");
    }
  });

  it("日期必须真实存在，且在归档估值范围内", () => {
    const allowed = (start: string, end: string) => validPeriod(start, end, "2023-01-01", "2026-01-01");
    expect(allowed("2024-02-29", "2024-03-01")).toBe(true);
    expect(allowed("2025-02-29", "2025-03-01")).toBe(false);
    expect(allowed("2024-01-01", "2026-01-02")).toBe(false);
    expect(allowed("2025-01-01", "2025-01-01")).toBe(false);
  });
});
