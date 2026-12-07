import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { FeatureSnapshotProgress } from "./FeatureSnapshotProgress";
import { formatJobElapsed } from "@/lib/jobs";
import type { JobOut } from "@/lib/api";

function makeJob(overrides: Partial<JobOut> = {}): JobOut {
  return {
    job_id: "BJ-TEST",
    kind: "feature_snapshot",
    queue: "research",
    status: "running",
    priority: 0,
    payload: {},
    payload_checksum: "abc",
    idempotency_key: "feature_snapshot:test",
    progress_total: 100,
    progress_done: 25,
    phase: null,
    result_ref: null,
    error_code: null,
    error_summary: null,
    attempt: 0,
    max_attempts: 3,
    worker_id: null,
    heartbeat_at: null,
    lease_until: null,
    requested_by: "test",
    created_at: "2026-08-08T00:00:00+00:00",
    started_at: "2026-08-08T00:00:01+00:00",
    finished_at: null,
    archived_at: null,
    updated_at: "2026-08-08T00:00:01+00:00",
    run_status: null,
    timing: null,
    ...overrides,
  };
}

afterEach(() => vi.restoreAllMocks());

describe("FeatureSnapshotProgress", () => {
  it("显示标的进度与状态标签", () => {
    render(<FeatureSnapshotProgress job={makeJob()} />);

    expect(screen.getByRole("progressbar")).toHaveAttribute(
      "aria-valuenow",
      "25",
    );
    expect(screen.getByText("25 / 100 · 25%")).toBeInTheDocument();
    expect(screen.getByText("执行中")).toBeInTheDocument();
  });

  it("失败时显示服务端错误,不显示预计剩余时间", () => {
    render(
      <FeatureSnapshotProgress
        job={makeJob({
          status: "failed",
          finished_at: "2026-08-08T00:01:06+00:00",
          error_summary: "冻结发布文件读取失败",
        })}
      />,
    );

    expect(screen.getByText("冻结发布文件读取失败")).toBeInTheDocument();
    expect(screen.getByText("运行耗时 1 分 5 秒")).toBeInTheDocument();
    expect(screen.queryByText("剩余时间暂无法估算")).not.toBeInTheDocument();
  });
});

describe("共享任务进度", () => {
  it("已知总量显示零进度，未知总量只显示已处理数", () => {
    const { rerender } = render(<FeatureSnapshotProgress job={makeJob({ progress_done: 0 })} />);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "0");
    rerender(<FeatureSnapshotProgress job={makeJob({ progress_done: 7, progress_total: null })} />);
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
    expect(screen.getByText("已处理 7 · 总量未知")).toBeInTheDocument();
  });

  it("阶段切换和陈旧样本没有数值估时，进入重试等待后定格耗时", () => {
    vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-08-08T00:08:01Z"));
    const job = makeJob({ updated_at: "2026-08-08T00:00:11Z", phase: "reading" });
    const { rerender } = render(<FeatureSnapshotProgress job={job} />);
    expect(screen.getByText("reading")).toBeInTheDocument();
    expect(screen.getByText("剩余时间暂无法估算")).toBeInTheDocument();
    expect(screen.getByText(/最后更新/)).toHaveAttribute("datetime", job.updated_at);

    rerender(<FeatureSnapshotProgress job={{ ...job, status: "retry_waiting", phase: "waiting" }} />);
    expect(screen.getByText("等待重试")).toBeInTheDocument();
    expect(screen.getByText("运行耗时 10 秒")).toBeInTheDocument();
    expect(screen.queryByText("剩余时间暂无法估算")).not.toBeInTheDocument();

    rerender(<FeatureSnapshotProgress job={{
      ...job, attempt: 2, progress_done: 0, phase: "research_run:decision_load 1/5",
      started_at: "2026-08-08T00:08:00Z", updated_at: "2026-08-08T00:08:00Z",
    }} />);
    expect(screen.getByText(/加载.*1.*5/)).toBeInTheDocument();
    expect(screen.getByText("已运行 1 秒")).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "0");
  });

  it("格式化小时级耗时并拒绝无效服务端时间", () => {
    expect(formatJobElapsed("2026-08-08T00:00:00Z", "zh", Date.parse("2026-08-08T01:01:01Z"))).toBe("1 小时 1 分 1 秒");
    expect(formatJobElapsed("2026-08-08T00:00:00Z", "zh", Number.NaN)).toBeNull();
  });
});
