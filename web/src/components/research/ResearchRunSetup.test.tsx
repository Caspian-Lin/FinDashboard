import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import ResearchRunSetup from "./ResearchRunSetup";
import { ApiError } from "@/lib/api";
import { researchRunApi, strategySpecApi } from "@/lib/research";

vi.mock("@/lib/research", async (importOriginal) => {
  const original = await importOriginal<typeof import("@/lib/research")>();
  return {
    ...original,
    researchRunApi: { ...original.researchRunApi, preview: vi.fn(), factorSeriesOptions: vi.fn() },
    strategySpecApi: { ...original.strategySpecApi, list: vi.fn(), version: vi.fn() },
  };
});

const strategy = {
  strategy_id: "published_fixture",
  version: 3,
  published: true,
  status: "published",
  name: "季度组合",
  checksum: "spec",
  created_at: "2026-11-01T00:00:00Z",
  spec: {
    name: "季度组合",
    feature_graph: { nodes: [] },
    validation_plan: { dataset_release_ids: ["DR-bars"], test_start: "2025-01-01", test_end: "2025-12-30", benchmark_symbol: "000300.SH" },
    portfolio_policy: { max_risk_contribution: 0.35 },
    execution_model: { commission_rate: 0.0003 },
  },
};
const receipt = {
  run_id: "RR-fixture",
  manifest_checksum: "a".repeat(64),
  manifest: {
    strategy_spec: strategy.spec,
    strategy_version: 3,
    benchmark_config: { symbol: "000300.SH" },
  },
};

function renderForm(start = vi.fn(), error?: Error, initialVersion?: { strategyId: string; version: number }) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <ResearchRunSetup initialVersion={initialVersion} onStart={start} onCancel={vi.fn()} pending={false} error={error} onRepreview={vi.fn()} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return start;
}

afterEach(() => vi.clearAllMocks());

describe("研究运行配置及预检", () => {
  it("选择发布版本后先预检，确认后使用同一冻结摘要排队", async () => {
    const user = userEvent.setup();
    vi.mocked(strategySpecApi.list).mockResolvedValue([strategy]);
    vi.mocked(researchRunApi.preview).mockResolvedValue(receipt);
    const start = renderForm();
    const submit = screen.getByRole("button", { name: "启动研究运行" });
    expect(submit).toBeDisabled();
    await screen.findByRole("option", { name: "季度组合 · v3" });
    await user.selectOptions(screen.getByLabelText("已发布策略版本"), "published_fixture@3");
    await user.click(screen.getByRole("button", { name: "预览生效输入" }));
    expect(await screen.findByText("预检通过")).toBeInTheDocument();
    expect(researchRunApi.preview).toHaveBeenCalledWith(expect.objectContaining({
      strategy_id: "published_fixture",
      strategy_version: 3,
      dataset_release_ids: ["DR-bars"],
      fee_config: {}, portfolio_config: {},
    }), expect.anything());
    expect(start).not.toHaveBeenCalled();
    await user.click(submit);
    expect(start).toHaveBeenCalledWith(expect.objectContaining({
      strategy_version: 3,
      expected_manifest_checksum: receipt.manifest_checksum,
    }));
    await user.clear(screen.getByLabelText("初始资金（元）"));
    await user.type(screen.getByLabelText("初始资金（元）"), "200000");
    expect(submit).toBeDisabled();
    expect(screen.queryByText("预检通过")).not.toBeInTheDocument();
  });

  it("预览和启动都提交扁平分区，显式零值与未填写分开，佣金仅换算一次", async () => {
    const user = userEvent.setup();
    vi.mocked(strategySpecApi.list).mockResolvedValue([strategy]);
    const overrides = { commission_rate: 0.00025, slippage_bps: 0 };
    const limits = { max_risk_contribution: 0.35 };
    vi.mocked(researchRunApi.preview).mockResolvedValue({
      ...receipt,
      manifest: { ...receipt.manifest, portfolio_config: { overrides: limits },
        fee_config: { commission_rate: 0.0003, slippage_bps: 5, overrides } },
    });
    const start = renderForm();
    await screen.findByRole("option", { name: "季度组合 · v3" });
    await user.selectOptions(screen.getByLabelText("已发布策略版本"), "published_fixture@3");
    await user.click(screen.getByText("组合约束和费用覆盖"));
    await user.type(screen.getByLabelText("风险贡献上限（比例）"), "0.35");
    await user.type(screen.getByLabelText("佣金（基点）"), "2.5");
    await user.type(screen.getByLabelText("滑点（基点）"), "0");
    await user.click(screen.getByRole("button", { name: "预览生效输入" }));
    await screen.findByText("预检通过");
    const body = vi.mocked(researchRunApi.preview).mock.calls[0][0];
    expect(body.fee_config).toEqual(overrides);
    expect(body.portfolio_config).toEqual(limits);
    expect(screen.getByText("风险贡献上限 35%")).toBeInTheDocument();
    expect(screen.getByText(/佣金 2\.5 基点/)).toHaveTextContent("滑点 0 基点");
    expect(screen.getByText(/commission_rate 0\.00025/)).toHaveTextContent("slippage_bps 0");
    expect(start).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "启动研究运行" }));
    expect(start).toHaveBeenCalledWith({ ...body, expected_manifest_checksum: receipt.manifest_checksum });
  });

  it("旧链接版本失效时允许手动选定发布版本，不自动替换", async () => {
    const user = userEvent.setup();
    vi.mocked(strategySpecApi.list).mockResolvedValue([strategy]);
    vi.mocked(strategySpecApi.version).mockRejectedValue(new Error("gone"));
    const start = renderForm(vi.fn(), undefined, { strategyId: strategy.strategy_id, version: 1 });
    await screen.findByText(/指定版本未发布/);
    const preview = screen.getByRole("button", { name: "预览生效输入" });
    expect(preview).toBeDisabled();
    await user.selectOptions(screen.getByLabelText("已发布策略版本"), "published_fixture@3");
    expect(preview).toBeEnabled();
    expect(screen.queryByText(/指定版本未发布/)).not.toBeInTheDocument();
    expect(start).not.toHaveBeenCalled();
  });

  it.each([new ApiError(409, {}, "drift"), new TypeError("disconnected")])("提交未确认时旧预检不再可用 %s", async (error) => {
    const user = userEvent.setup();
    vi.mocked(strategySpecApi.list).mockResolvedValue([strategy]);
    vi.mocked(researchRunApi.preview).mockResolvedValue(receipt);
    const start = renderForm(vi.fn(), error);
    await screen.findByRole("option", { name: "季度组合 · v3" });
    await user.selectOptions(screen.getByLabelText("已发布策略版本"), "published_fixture@3");
    await user.click(screen.getByRole("button", { name: "预览生效输入" }));
    expect(researchRunApi.preview).toHaveBeenCalledOnce();
    expect(screen.queryByText("预检通过")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "启动研究运行" })).toBeDisabled();
    expect(start).not.toHaveBeenCalled();
  });

  it("命名的预检拒绝保留可重试入口并禁止启动", async () => {
    const user = userEvent.setup();
    vi.mocked(strategySpecApi.list).mockResolvedValue([strategy]);
    vi.mocked(researchRunApi.preview).mockRejectedValue(new ApiError(422, {}, "数据发布不可用"));
    const start = renderForm();
    await screen.findByRole("option", { name: "季度组合 · v3" });
    await user.selectOptions(screen.getByLabelText("已发布策略版本"), "published_fixture@3");
    const preview = screen.getByRole("button", { name: "预览生效输入" });
    await user.click(preview);
    expect(await screen.findByRole("alert")).toHaveTextContent("数据发布不可用");
    expect(preview).toBeEnabled();
    expect(screen.getByRole("button", { name: "启动研究运行" })).toBeDisabled();
    expect(start).not.toHaveBeenCalled();
  });
});