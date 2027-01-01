import { describe, expect, it } from "vitest";
import { describeOutcome, interpretReturn } from "./research-conclusions";
import { guidance } from "./research-progress";

describe("研究进度以原运行和任务回执为准", () => {
  it("排队、等待恢复和取消请求都不能重放", () => {
    for (const job of ["queued", "running", "cancel_requested", "retry_waiting", "interrupted"]) {
      const info = guidance({ state: "interrupted", job, run: "interrupted", attempt: 1, limit: 3 }, "zh");
      expect(info.finished).toBe(false);
      expect(info.replay).toBe(false);
    }
    expect(guidance({ state: "queued" }, "en").title).toBe("Queued");
    expect(guidance({ state: "running", job: "retry_waiting" }, "zh").title).toContain("恢复");
  });

  it("只在已确认的终态和有效回执允许重放", () => {
    expect(guidance({ state: "interrupted", run: "interrupted" }, "en").replay).toBe(false);
    expect(guidance({ state: "interrupted", run: "interrupted", job: "interrupted", attempt: 3, limit: 3 }, "en").replay).toBe(true);
    const completed = { state: "succeeded", run: "completed" };
    expect(guidance(completed, "zh").replay).toBe(true);
    expect(guidance({ ...completed, unavailable: true }, "zh").replay).toBe(false);
    expect(guidance({ state: "failed", code: "data_scope_drift" }, "zh").hint).toContain("重新预览");
    expect(guidance({ state: "failed", code: "other" }, "en").title).toBe("Task incomplete");
    expect(guidance({ state: "succeeded", run: "running" }, "en").title).toContain("unconfirmed");
  });

  it("已揭盲窗口优先于失败、恢复和连接状态", () => {
    for (const f of [{ finalUsed: true }, { code: "already_unsealed" }, { code: "test_window_already_used" }]) {
      const info = guidance({ ...f, state: "interrupted", job: "retry_waiting", unavailable: true }, "zh");
      expect(info.title).toContain("最终窗口已使用");
      expect(info.replay).toBe(false);
    }
    expect(guidance({ state: "failed", validation: true }, "en").hint).toContain("cannot be reopened");
  });
});

describe("报告基准和样本外结论", () => {
  it("亏损也可能领先，收益为正也可能跑输", () => {
    expect(interpretReturn(.01, .03, -.02, "zh").title).toContain("有盈利，但落后基准 2.00 个百分点");
    expect(interpretReturn(-.02, -.03, .01, "en").title).toContain("lost money but led");
    expect(interpretReturn(0, 0, 0, "zh").title).toContain("持平");
    expect(interpretReturn(0, -.00001, .00001, "en").title).toContain("less than 0.01");
  });

  it("缺少、异常或互相矛盾的指标不作比较", () => {
    expect(interpretReturn(0, null, 0, "en").comparable).toBe(false);
    expect(interpretReturn(null, .03, .03, "zh").comparable).toBe(false);
    expect(interpretReturn(0, .03, null, "zh").comparable).toBe(false);
    expect(interpretReturn(0, NaN, .01, "zh").comparable).toBe(false);
    expect(interpretReturn(0, .01, .01, "zh").title).toContain("核对");
  });

  it("实验流程完成不构成支持", () => {
    expect(describeOutcome("not_supported", "en")).toContain("did not support");
    expect(describeOutcome("inconclusive", "zh")).toContain("证据有限");
    expect(describeOutcome("validated_oos", "zh")).toContain("没有可确认");
    expect(describeOutcome(undefined, "en")).toContain("unknown");
  });
});
