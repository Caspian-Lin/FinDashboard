import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { matchesBudgetReview, type TargetPeriod, type TargetReview } from "@/lib/opportunities";
import { reviewFixture } from "@/test/target-quote";
import { PairedReturns, TargetHistory } from "./TargetHistory";

const paid = 4815.806;
const profit = 245.042;
const invested = profit / paid;
const whole = profit / 5000;
const hold = 167.198 / paid;
const budgetHold = 167.198 / 5000;
const missing = { paired: 0, mean: null, excess: null, beats: null };
const budgetPeriod: TargetPeriod = {
  start: "2022-01-04", end: "2022-02-28", last_signal: "2022-01-28", last_exit: "2022-02-09",
  total: 1, paths: 1, touched: 1, confirmed: 1, closed: 1, wins: 1,
  confirmed_closed: 1, confirmed_met: 1, met: 1, met_rate: 1,
  mean_net: invested, mean_hold: hold, mean_delta: invested - hold, worst_net: invested,
  comparisons: {
    market: { paired: 1, mean: 0.05, excess: invested - 0.05, beats: 1 },
    demand: { paired: 1, mean: 0.00001, excess: invested - 0.00001, beats: 1 },
    treasury: missing,
  },
  on_budget: {
    met: 0, met_rate: 0, confirmed_met: 0, mean_unspent: 1 - paid / 5000,
    mean_net: whole, mean_hold: budgetHold, mean_delta: whole - budgetHold, worst_net: whole,
    comparisons: {
      market: { paired: 1, mean: 0.05, excess: whole - 0.05, beats: 0 },
      demand: { paired: 1, mean: 0.00001, excess: whole - 0.00001, beats: 1 },
      treasury: missing,
    },
  },
};
const report: TargetReview = {
  ...reviewFixture, budget: 5000, all: budgetPeriod, recent: budgetPeriod, earlier: null,
};

it("切换分母同时重算达标、到期与配对超额，保持触价、确认和配对覆盖", async () => {
  const user = userEvent.setup();
  render(<TargetHistory report={report} budget={5000} />);
  const selector = screen.getByRole("combobox", { name: "净收益分母" });
  const market = screen.getByRole("row", { name: /沪深 300/ });
  expect(market).toHaveTextContent("+0.09 · 1/1");
  expect(screen.getByText(/1 笔退出中有 1 笔达标/)).toHaveTextContent("5.09%");
  await user.selectOptions(selector, "budget");
  expect(market).toHaveTextContent("-0.10 · 0/1");
  expect(screen.getByRole("row", { name: /3 个月国债/ })).toHaveTextContent("覆盖 0/1");
  expect(screen.getByText(/1 笔退出中有 0 笔达标/)).toHaveTextContent("4.90%");
  expect(screen.getByText(/收盘确认且完成退出的 1 笔/)).toHaveTextContent("0 笔扣费后达标");
  expect(screen.getByRole("row", { name: /平均未投入/ })).toHaveTextContent("3.68%");
  expect(screen.getByRole("row", { name: /到期均值/ })).toHaveTextContent("3.34%");
  expect(screen.getByText(/平均净收益差/)).toHaveTextContent("+1.56 个百分点");
  expect(screen.getByRole("row", { name: /活期/ })).toHaveTextContent("+4.90 · 1/1");
  await user.selectOptions(selector, "invested");
  expect(market).toHaveTextContent("+0.09 · 1/1");
});

it("历史表拒绝不同预算、错误超额和不完整分段，旧服务仍显示原始投入收益", () => {
  const { rerender } = render(<TargetHistory report={report} budget={50000} />);
  expect(screen.getByText(/预算数据与筛查不符/)).toBeInTheDocument();
  expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  const broken = structuredClone(report);
  broken.all.on_budget!.comparisons.market.excess = 0;
  expect(matchesBudgetReview(broken, 5000)).toBe(false);
  expect(matchesBudgetReview({ ...report, earlier: reviewFixture.earlier }, 5000)).toBe(false);
  rerender(<TargetHistory report={reviewFixture} budget={5000} />);
  expect(screen.queryByText(/预算数据与筛查不符/)).not.toBeInTheDocument();
  expect(screen.getByText(/2 笔退出中有 0 笔达标/)).toBeInTheDocument();
});

it("跟进和案例同时区分投入达标与预算未达标，配对不全不填数", () => {
  const row = { status: "closed", net: invested, hold, invested: paid, budget_return: whole,
    budget_hold: budgetHold, budget_met: false };
  const { rerender, container } = render(<PairedReturns row={row} budget={5000} target={5} />);
  expect(screen.getByText(/含费投入/)).toHaveTextContent("5.09% 达标 · 持有到期 3.47%");
  expect(screen.getByText(/全部预算/)).toHaveTextContent("4.90% 未达标 · 持有到期 3.34%");
  rerender(<PairedReturns row={row} budget={50000} target={5} />);
  expect(screen.getByText(/无法核对预算收益/)).toBeInTheDocument();
  expect(container).not.toHaveTextContent("4.90%");
  rerender(<PairedReturns row={{ ...row, status: "pending" }} budget={5000} target={5} />);
  expect(container).toBeEmptyDOMElement();
});
