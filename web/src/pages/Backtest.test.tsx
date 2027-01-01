import type { ReactElement } from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api, DEFAULT_FACTOR_SELECTION, type BacktestHistoryDetail, type BacktestHistoryItem, type JobOut } from "../lib/api";
import Backtest from "./Backtest";

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: {
      getStrategies: vi.fn(),
      getInstruments: vi.fn(),
      getWatchlists: vi.fn(),
      getBacktestHistory: vi.fn(),
      getBacktestHistoryDetail: vi.fn(),
      getJob: vi.fn(),
      previewBacktest: vi.fn(),
      runBacktest: vi.fn(),
      deleteBacktestHistory: vi.fn(),
    },
  };
});

// 同参数重复运行:字段几乎一致,仅创建时刻与成交/夏普可区分
function makeHistory(id: number, createdAt: string): BacktestHistoryItem {
  return {
    id,
    strategy: "ma_cross",
    symbols: Array.from({ length: 47 }, (_, i) => `0000${i}.SZ`),
    start: "2018-01-01",
    end: "2026-07-31",
    capital: "100000",
    adjust: "qfq",
    metrics: { total_return: 0, trade_count: 2, sharpe_ratio: 1.234 },
    factor_version: null,
    created_at: createdAt,
  };
}

function renderWithProviders(ui: ReactElement, url = "/backtest") {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[url]}>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  sessionStorage.clear();
  vi.clearAllMocks();
  vi.mocked(api.getStrategies).mockResolvedValue([]);
  vi.mocked(api.getInstruments).mockResolvedValue({
    items: [],
    total: 0,
    limit: 200,
    offset: 0,
  });
  vi.mocked(api.getBacktestHistory).mockResolvedValue([
    makeHistory(1, "2026-09-17T10:05:00"),
    makeHistory(2, "2026-09-17T23:36:00"),
  ]);
  vi.mocked(api.deleteBacktestHistory).mockResolvedValue({
    ok: true,
    status: 204,
  } as Response);
});

function archived(id: number): BacktestHistoryDetail {
  return {
    ...makeHistory(id, "2026-09-18T09:00:00"), symbols: ["510300.SH"], adjust: "none",
    selection: DEFAULT_FACTOR_SELECTION, params: {}, equity_curve: [], selection_snapshots: [],
    fills: [], summary: "", dataset_versions: {},
    benchmark_config: { symbol: "000300.SH", equal_weight_universe: true },
    fee_assumptions: { commission_rate: "0.0002", commission_min: "5", stamp_tax_rate: "0", slippage_bps: "2" },
    metrics: { initial_capital: "100000", final_equity: "101000", total_return: 0.01,
      annualized_return: 0.02, max_drawdown: -0.01, sharpe_ratio: 1.1, sharpe_rf0: 1.7,
      risk_free_annual: 0.03, benchmark_return: 0.03, excess_return: -0.02, win_rate: null,
      benchmark_source: "explicit_symbol:000300.SH", commission_paid: "5", stamp_tax_paid: "0",
      turnover: 1, trade_count: 1 },
  };
}

describe("历史定位和回测输入", () => {
  beforeEach(() => {
    vi.mocked(api.getStrategies).mockResolvedValue([
      { kind: "ma_cross", name: "均线测试", description: "", supports_backtest: true, params: [] },
    ]);
    vi.mocked(api.getBacktestHistoryDetail).mockImplementation(async id => archived(id));
  });

  it("优先按链接读取列表外的记录，带回复权、基准和费用，只在显式操作后预检", async () => {
    sessionStorage.setItem("finboard-workbench:backtest:selected-history", "1");
    vi.mocked(api.previewBacktest).mockImplementation(async request => ({
      request, provider_name: "fixture", preview_checksum: "x",
      benchmark: { symbol: "000905.SH", equal_weight_universe: true },
      matching: { matching_model_version: "v2", asset_rules_version: "v4" },
    }));
    renderWithProviders(<Backtest />, "/backtest?history=491");
    expect(await screen.findByText("探索回测结果 · #491")).toBeVisible();
    expect(api.getBacktestHistoryDetail).toHaveBeenCalledTimes(1);
    expect(api.previewBacktest).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "查看或修改配置" }));
    const benchmark = screen.getByLabelText("对照基准代码（选填）");
    expect(benchmark).toHaveValue("000300.SH");
    expect(screen.getByLabelText("行情口径")).toHaveValue("none");
    expect(screen.getByText(/各买卖一次至少 ¥10.00/)).toBeVisible();
    await userEvent.clear(benchmark);
    await userEvent.type(benchmark, "000905.sh");
    await userEvent.click(screen.getByRole("button", { name: "预检探索回测" }));
    await screen.findByText("核对探索回测输入");
    expect(api.previewBacktest).toHaveBeenCalledWith(expect.objectContaining({
      symbols: ["510300.SH"], adjust: "none", commission_rate: "0.0002", commission_min: "5",
      stamp_tax_rate: "0", slippage_bps: "2", benchmark: { symbol: "000905.SH", equal_weight_universe: true },
    }));
    expect(api.runBacktest).not.toHaveBeenCalled();
  });

  it("历史费用缺项在折叠状态也明确标识，切换记录不继承上一次的费用", async () => {
    vi.mocked(api.getBacktestHistoryDetail).mockImplementation(async id => id === 1
      ? { ...archived(1), fee_assumptions: { commission_rate: "0.0001" } } : archived(id));
    renderWithProviders(<Backtest />, "/backtest?history=2");
    await screen.findByText("探索回测结果 · #2");
    await userEvent.click(screen.getByText("09-17 10:05"));
    expect(await screen.findByText(/缺项已用表单默认值填入/)).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "预检探索回测" }));
    expect(api.previewBacktest).toHaveBeenCalledWith(expect.objectContaining({
      commission_rate: "0.0001", commission_min: "1", stamp_tax_rate: "0.0005", slippage_bps: "0",
    }));
    expect(api.runBacktest).not.toHaveBeenCalled();
  });

  it("刷新时只续查原来的回测任务并打开同一条结果", async () => {
    vi.mocked(api.getJob).mockResolvedValue({
      job_id: "BJ-resume", status: "succeeded", kind: "backtest_run", result_ref: "87",
    } as JobOut);
    renderWithProviders(<Backtest />, "/backtest?job=BJ-resume");
    expect(await screen.findByText("探索回测结果 · #87")).toBeVisible();
    expect(api.getJob).toHaveBeenCalledWith("BJ-resume");
    expect(api.runBacktest).not.toHaveBeenCalled();
    expect(api.previewBacktest).not.toHaveBeenCalled();
  });

  it("其他任务不能被当作回测记录，也不退回上次选择", async () => {
    sessionStorage.setItem("finboard-workbench:backtest:selected-history", "1");
    vi.mocked(api.getJob).mockResolvedValue({
      job_id: "BJ-another", status: "succeeded", kind: "research_run", result_ref: "87",
    } as JobOut);
    renderWithProviders(<Backtest />, "/backtest?job=BJ-another");
    await screen.findByText("找不到对应的回测结果");
    expect(api.getBacktestHistoryDetail).not.toHaveBeenCalled();
    expect(api.runBacktest).not.toHaveBeenCalled();
  });

  it("详情错位时只重试当前编号", async () => {
    vi.mocked(api.getBacktestHistoryDetail).mockResolvedValueOnce(archived(1));
    renderWithProviders(<Backtest />, "/backtest?history=2");
    await screen.findByText("无法读取回测记录");
    expect(screen.queryByText("探索回测结果 · #1")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText("探索回测结果 · #2")).toBeVisible();
    expect(api.getBacktestHistoryDetail).toHaveBeenCalledTimes(2);
    expect(api.runBacktest).not.toHaveBeenCalled();
  });

  it("按 #编号可定位列表之外的归档，输入过滤词不发请求", async () => {
    renderWithProviders(<Backtest />);
    const filter = await screen.findByRole("searchbox", { name: "筛选回测历史" });
    await userEvent.type(filter, "#891");
    expect(api.getBacktestHistoryDetail).not.toHaveBeenCalled();
    await userEvent.click(await screen.findByRole("button", { name: "按编号查回测 #891" }));
    expect(await screen.findByText("探索回测结果 · #891")).toBeVisible();
    expect(api.getBacktestHistoryDetail).toHaveBeenCalledTimes(1);
    expect(api.runBacktest).not.toHaveBeenCalled();
  });

  it("删除失败时保留原记录和确认框", async () => {
    vi.mocked(api.deleteBacktestHistory).mockResolvedValueOnce({ ok: false, status: 503 } as Response);
    renderWithProviders(<Backtest />);
    await userEvent.click((await screen.findAllByRole("button", { name: "删除" }))[0]);
    await userEvent.click(screen.getByRole("button", { name: "确认删除" }));
    expect(await screen.findByText("未能删除记录，请重试。")).toBeVisible();
    expect(screen.getByRole("dialog")).toBeVisible();
    expect(api.getBacktestHistory).toHaveBeenCalledTimes(1);
  });
});

describe("回测历史行内区分度", () => {
  it("展示成交笔数、夏普与创建时刻,同参数记录可区分", async () => {
    renderWithProviders(<Backtest />);

    expect(await screen.findAllByText("成交 2 笔 · 夏普 1.23")).toHaveLength(2);
    expect(screen.getByText("09-17 10:05")).toBeInTheDocument();
    expect(screen.getByText("09-17 23:36")).toBeInTheDocument();
  });
});

describe("回测历史删除防护", () => {
  it("点击删除只打开二次确认,取消不发请求", async () => {
    renderWithProviders(<Backtest />);
    await screen.findAllByText("成交 2 笔 · 夏普 1.23");

    await userEvent.click(screen.getAllByRole("button", { name: "删除" })[0]);
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("确认删除回测记录")).toBeInTheDocument();
    expect(api.deleteBacktestHistory).not.toHaveBeenCalled();

    await userEvent.click(
      within(dialog).getByRole("button", { name: "取消" }),
    );
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.deleteBacktestHistory).not.toHaveBeenCalled();
  });

  it("确认后按该条 id 发送一次删除请求", async () => {
    renderWithProviders(<Backtest />);
    await screen.findAllByText("成交 2 笔 · 夏普 1.23");

    await userEvent.click(screen.getAllByRole("button", { name: "删除" })[1]);
    const dialog = screen.getByRole("dialog");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "确认删除" }),
    );

    await waitFor(() =>
      expect(api.deleteBacktestHistory).toHaveBeenCalledTimes(1),
    );
    expect(api.deleteBacktestHistory).toHaveBeenCalledWith(2);
  });
});
