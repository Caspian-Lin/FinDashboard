import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import type { VisibleProgress } from "@/lib/opportunities";
import { ObservedProgress } from "./ObservedProgress";

const visible: VisibleProgress = {
  basis: "daily_postcheck", filled: false, as_of: "2024-02-22", state: "exit_reference",
  entry_day: "2024-02-06", checked_sessions: 3, touch: "2024-02-07", confirmation: "2024-02-08",
  trigger: "confirmation", reference_day: "2024-02-19", reference_open: 10.25, blocked_at: null, blocked_by: null,
};

it("尚无配对时保留当时已知的确认与开盘参考，不提前断言盈利", () => {
  render(<ObservedProgress data={visible} paired="pending" cutoff={visible.as_of} />);
  const progress = screen.getByRole("group");
  expect(progress).toHaveTextContent("盘中触价 2024-02-07");
  expect(progress).toHaveTextContent("收盘确认 2024-02-08");
  expect(progress).toHaveTextContent("退出开盘参考 2024-02-19 · ¥10.25");
  expect(progress).toHaveTextContent("不计入净收益和达标率");
  expect(progress).not.toHaveTextContent("%");
});

it("拒绝日期错配和通过后续窗口回填原观察的参考价", () => {
  const { rerender } = render(<ObservedProgress data={visible} paired="pending" cutoff="2024-02-20" />);
  expect(screen.getByRole("alert")).toHaveTextContent("截止日不符");
  rerender(<ObservedProgress data={{ ...visible, as_of: "2024-02-08" }} paired="pending" cutoff="2024-02-08" />);
  expect(screen.getByRole("alert")).toHaveTextContent("截止日不符");
  expect(screen.queryByText(/10.25/)).not.toBeInTheDocument();
});

it("除权引起的中断不擦除之前的确认", () => {
  render(<ObservedProgress data={{ ...visible, state: "exit_blocked", reference_day: null, reference_open: null,
    blocked_at: "2024-02-19", blocked_by: "factor_changed" }} paired="incomplete_path" cutoff={visible.as_of} />);
  const progress = screen.getByRole("group");
  expect(progress).toHaveTextContent("收盘确认 2024-02-08");
  expect(progress).toHaveTextContent("2024-02-19 · 复权因子变化");
  expect(progress).not.toHaveTextContent("退出开盘参考");
});
