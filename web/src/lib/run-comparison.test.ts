import { describe, expect, it, vi, afterEach } from "vitest";
import { compareInputs, archivedMetrics, type ReviewRecord } from "./run-comparison";
import { readShortcut, saveShortcut } from "./study-preferences";

function example(id: string): ReviewRecord {
  const digests = { manifest_checksum: (id === "RR-a" ? "a" : "b").repeat(64), result_checksum: "c".repeat(64) };
  return {
    link: { ...digests, topic_id: "RT-a", goal_version: "v1", run_id: id, run_status: "completed" } as ReviewRecord["link"],
    run: {
      ...digests, run_id: id, status: "completed", strategy_id: "study", strategy_kind: "multi_factor", requested_by: "web",
      created_at: "2026-09-01", result: {
        benchmark_symbol: "B.SH", strategy_return: .1, benchmark_return: .07, excess_return: .03, max_drawdown: .12,
      },
      manifest: {
        strategy_spec: { strategy_id: "study", universe: { markets: ["SH"] } }, strategy_version: 2, strategy_spec_checksum: "a".repeat(64),
        dataset_releases: [{ artifact_id: "data", version: "v3", checksum: "b".repeat(64) }],
        benchmark_config: { symbol: "B.SH" }, initial_capital: "100000",
        portfolio_config: { overrides: {} }, risk_config: { overrides: {} },
        fee_config: { commission_rate: .0003, minimum_commission: 5, sell_tax_rate: .0005, slippage_bps: 5, overrides: {} },
        parameters: { decision_schedule: { kind: "weekly" }, fee_policy_version: "explicit_overrides_v2",
          research_window: { warmup_start: "2024-01-01", decision_start: "2024-02-01", decision_end: "2024-08-01", valuation_end: "2024-08-02" } },
        factor_snapshots: [], factor_series: [], code_version: "v1", execution_config: {},
      },
    },
  };
}

describe("同课题冻结报告的比较口径", () => {
  it("不同运行号不影响可比性，费用、发布和版本发生变化时逐项列出", () => {
    const a = example("RR-a");
    const b = example("RR-b");
    expect(compareInputs(a, b, "zh").matched).toBe(true);
    Object.assign(b.run.manifest!, {
      fee_config: { commission_rate: .0003, minimum_commission: 5, sell_tax_rate: .0005, slippage_bps: 5, overrides: { minimum_commission: 8 } },
      dataset_releases: [{ artifact_id: "data", version: "v3", checksum: "d".repeat(64) }],
      initial_capital: "200000", strategy_version: 3,
    });
    b.link.goal_version = "v2";
    const review = compareInputs(a, b, "zh");
    expect(review.matched).toBe(false);
    const costs = review.differences.find((r) => r.name === "费用与滑点");
    expect(costs?.first).toContain("最低佣金 5 元");
    expect(costs?.second).toContain("最低佣金 8 元");
    expect(costs?.second).toContain("佣金 3 基点");
    expect(review.differences.map((r) => r.name)).toEqual(["目标版本", "策略和版本", "数据发布及校验和", "初始资金", "费用与滑点"]);
  });

  it("只比较生效范围与决策输入，某次预览的标识和警告不改变口径", () => {
    const a = example("RR-a");
    const b = example("RR-b");
    for (const { run } of [a, b]) {
      run.manifest!.data_scope = { scope: { universe: { markets: ["SH"] } }, resolver_version: "v3",
        execution_symbols: ["S1", "S2"], resolution_id: "SC-" + run.run_id, warnings: [run.run_id] };
    }
    expect(compareInputs(a, b, "zh").matched).toBe(true);
    Object.assign(b.run.manifest!.data_scope!, { scope: { universe: { explicit_symbols: ["S1", "S2"] } } });
    const byMethod = compareInputs(a, b, "zh").differences;
    expect(byMethod).toHaveLength(1);
    expect(byMethod[0].note).toContain("最终入选的标的相同");
    expect(byMethod[0].first).toContain("按范围筛选");
    expect(byMethod[0].second).toContain("按代码指定");
    Object.assign(b.run.manifest!.data_scope!, { execution_symbols: ["S2", "S3"] });
    expect(compareInputs(a, b, "en").differences[0].note).toBe("1 in both, 1 only in A, 1 only in B.");
    Object.assign(b.run.manifest!.parameters!, { decision_schedule: { kind: "monthly" } });
    expect(compareInputs(a, b, "zh").differences.map((r) => r.name)).toEqual(["候选范围与筛选", "决策频率"]);
  });

  it("缺少归档校验和或基准互相矛盾时不宣称一致", () => {
    const a = example("RR-a");
    const b = example("RR-b");
    b.link.result_checksum = null;
    expect(compareInputs(a, b, "zh")).toMatchObject({ verified: false, matched: false });
    b.run.result!.benchmark_symbol = "DIFFERENT";
    expect(compareInputs(a, b, "zh").missing.map((row) => row.name)).toEqual(["基准"]);
  });

  it("两份证据同样缺失也不等于相同，不采用当前目录补旧数据", () => {
    const a = example("RR-a");
    const b = example("RR-b");
    for (const item of [a, b]) {
      delete item.run.manifest!.parameters;
      delete item.run.manifest!.fee_config;
      delete item.run.result!.benchmark_symbol;
    }
    const review = compareInputs(a, b, "en");
    expect(review.matched).toBe(false);
    expect(review.missing.find((r) => r.name === "Fees and slippage")).toMatchObject({ first: null, second: null });
    expect(review.missing.map((r) => r.name)).toEqual(expect.arrayContaining([
      "Fees and slippage", "Schedule", "Decisions and valuation", "Benchmark",
    ]));
    a.run.result = { strategy_return: 0, benchmark_return: null, excess_return: 0 };
    expect(archivedMetrics(a.run)).toEqual({ portfolio: 0, benchmark: null, relative: null, drawdown: null });
  });
});

describe("首页只保留课题快捷引用", () => {
  afterEach(() => { vi.restoreAllMocks(); localStorage.clear(); });
  it("拒绝正文和伪造路径", () => {
    expect(saveShortcut("recent", "RT-a/../orders")).toBe(false);
    expect(saveShortcut("pinned", "private question")).toBe(false);
    expect(readShortcut("pinned")).toBeNull();
    expect(saveShortcut("recent", "RT-verified-id")).toBe(true);
    expect(readShortcut("recent")).toBe("RT-verified-id");
    expect(saveShortcut("recent", null)).toBe(true);
    expect(readShortcut("recent")).toBeNull();
  });
  it("浏览器拒绝存储时读取和写入均可恢复", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("denied"); });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("denied"); });
    expect(readShortcut("recent")).toBeNull();
    expect(saveShortcut("pinned", "RT-denied")).toBe(false);
  });
});
