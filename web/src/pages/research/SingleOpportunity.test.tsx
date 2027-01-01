import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { decisionAt, largestLead, singleReport, studyFrom, type SingleReport } from "@/lib/single-opportunity";
import { carryFixture, singleFixture as data } from "@/test/single-report";
import Opportunities from "./Opportunities";

afterEach(() => vi.unstubAllGlobals());

function show(report: SingleReport = data, search = "?mode=single&study=original") {
  const requests = vi.fn(async () => Response.json(report));
  vi.stubGlobal("fetch", requests);
  render(<QueryClientProvider client={new QueryClient()}>
    <MemoryRouter initialEntries={["/research/opportunities" + search]}><Opportunities /></MemoryRouter>
  </QueryClientProvider>);
  return requests;
}

it("默认探索 D，既有日期链接进入 O，显式方案优先", () => {
  expect(studyFrom(new URLSearchParams())).toBe("carry");
  expect(studyFrom(new URLSearchParams("mode=single&date=2024-01-02"))).toBe("original");
  expect(studyFrom(new URLSearchParams("mode=single&study=carry&date=2026-11-27"))).toBe("carry");
});

it("旧服务忽略探索参数时明确展示 O，不能冒充 D", async () => {
  const requests = show(data, "");
  expect(await screen.findByText(/当前服务未提供 D/)).toBeVisible();
  expect(screen.getByRole("button", { name: /O · 市场转强/ })).toHaveAttribute("aria-pressed", "true");
  expect(requests).toHaveBeenCalledTimes(1);
  expect(requests).toHaveBeenCalledWith("/api/research/opportunities/single?study=carry&budget=50000", expect.anything());
});

it("旧服务拒绝 study 参数时回到原始接口，服务异常不静默改用另一份报告", async () => {
  const requests = vi.fn()
    .mockResolvedValueOnce(Response.json({ detail: "unknown_parameter" }, { status: 422 }))
    .mockResolvedValueOnce(Response.json(data))
    .mockResolvedValueOnce(Response.json({ detail: "unavailable" }, { status: 503 }));
  vi.stubGlobal("fetch", requests);
  await expect(singleReport("carry")).resolves.toMatchObject({ selected: { id: "O" } });
  await expect(singleReport("carry")).rejects.toMatchObject({ status: 503 });
  expect(requests.mock.calls.map(args => args[0])).toEqual([
    "/api/research/opportunities/single?study=carry", "/api/research/opportunities/single", "/api/research/opportunities/single?study=carry",
  ]);
});

it("探索报告分开续持与开仓，并说明冻结日空仓假设", async () => {
  const user = userEvent.setup();
  const requests = show(carryFixture, "?mode=single&study=carry");
  expect(await screen.findByText(/尚未正式验证/)).toBeVisible();
  expect(screen.queryByText(/未通过历史检验|早期检验未通过/)).not.toBeInTheDocument();
  expect(screen.getByText(/资金与持仓均未重置/)).toBeVisible();
  expect(screen.getByText(/计划最长 60 个交易日/)).toBeVisible();
  expect(screen.getByText(/0 笔收盘确认止盈/)).toHaveTextContent("扣费后净收益达到 5% 的有 1 笔");
  await user.click(screen.getByRole("button", { name: "首次续持" }));
  expect(screen.getByLabelText("复盘日期")).toHaveValue("2024-01-05");
  expect(screen.getByText(/到期仍未确认止盈/)).toHaveTextContent("¥5,180.00");
  expect(screen.getByRole("link", { name: /续持日行情/ }).getAttribute("href")).toContain("date=2024-01-05");
  expect(screen.queryByText("后续执行试算")).not.toBeInTheDocument();
  await user.click(screen.getByText(/冻结日空仓排名/));
  expect(await screen.findByText(/不能另开仓/)).toHaveTextContent("600010.SH");
  expect(screen.getByRole("link", { name: /第 1 名/ })).toHaveAttribute("href", carryFixture.watch!.top[0].link);
  expect(requests).toHaveBeenCalledTimes(1);
});

it("展示账户年化与夏普，并将次日平开示例和持仓价分列", async () => {
  const user = userEvent.setup();
  const report = structuredClone(carryFixture);
  Object.assign(report.selected, {
    annualized_return: 0.12209, annualized_return_calendar: 0.117261, sharpe_rf0_ddof1: 0.7850889,
    stress_metrics: { annualized_return: 0.07821, sharpe_rf0_ddof1: 0.54471 },
  });
  report.baseline.annualized_return = -0.12365;
  report.baseline.sharpe_rf0_ddof1 = -0.423761;
  report.baseline.stress_metrics = { annualized_return: -0.19489, sharpe_rf0_ddof1: -0.66644 };
  report.fee_model = {
    basis: "fixed_research", buy_lot: 100, commission_rate: 0.0003, minimum_commission: 5,
    transfer_rate: 0.00001, slippage_rate: 0.001, sell_stamp_rate: 0.001, stress_multiplier: 2,
  };
  show(report, "?mode=single&study=carry&watch=1");
  const table = within(await screen.findByRole("table", { name: "综合分与代码顺序对照" }));
  expect(table.getByRole("row", { name: /年化净收益/ })).toHaveTextContent("+12.21%-12.37%");
  expect(table.getByRole("row", { name: /日历年化/ })).toHaveTextContent("+11.73%—");
  expect(table.getByRole("row", { name: /夏普比率/ })).toHaveTextContent("0.785-0.424");
  expect(table.getByRole("row", { name: /双倍成本夏普/ })).toHaveTextContent("0.545-0.666");
  expect(screen.getByText(/空仓示例/)).toHaveTextContent("收盘确认价 ¥10.45");
  expect(screen.getByText(/持仓账本/)).toHaveTextContent("收盘确认价 ¥10.50");
  expect(screen.getByText(/此处未成交/)).toHaveTextContent("预计买入费用 ¥10.02");
  await user.click(screen.getByText(/评分规则、续持与成本/));
  expect(screen.getByText(/全期用固定假设/)).toHaveTextContent("过户费 0.001%");
  expect(screen.getByText(/全期用固定假设/)).toHaveTextContent("印花税 0.10%");
});

it("旧响应缺少年化和夏普时保留缺失标记", async () => {
  show();
  const table = within(await screen.findByRole("table", { name: "综合分与代码顺序对照" }));
  expect(table.getByRole("row", { name: /夏普比率/ })).toHaveTextContent("——");
  expect(table.getByRole("row", { name: /年化净收益/ })).toHaveTextContent("——");
});

it("用原始顺序比较加权贡献，保留候选缺失与单一候选的边界", () => {
  const { top } = data.trades[0];
  expect(largestLead(top)).toEqual({ index: 0, points: 9.5 });
  expect(largestLead([])).toBeUndefined();
  expect(largestLead([top[0]])).toBeUndefined();
  expect(largestLead([top[0], top[0]])).toBeUndefined();
  expect(largestLead([top[0], { ...top[1], parts: [] }])).toBeUndefined();
});

it("同分仅说明按代码决定先后，不能声称有评分优势", async () => {
  const [trade] = data.trades;
  const [a, b] = trade.top;
  show({ ...data, trades: [{ ...trade, top: [{ ...b, score: a.score, parts: a.parts }, a] }] });
  expect(await screen.findByText(/并列，按证券代码决定先后/)).toBeVisible();
  expect(screen.queryByText(/拉开了最大差距|领先第二名/)).not.toBeInTheDocument();
});

it("按收盘资金区分持有、卖出当日再决策、空仓和交易日外", () => {
  expect(decisionAt(data, "2024-01-03")).toMatchObject({ holding: "600010.SH", ranking: null });
  expect(decisionAt(data, "2024-01-06").holding).toBeNull();
  expect(decisionAt(data, "2024-01-08")).toMatchObject({ holding: null, ranking: { pool: 1 } });
  expect(decisionAt(data, "2024-01-09")).toMatchObject({ holding: null, ranking: null });
});

it("默认展示单只滚动结果，标出最大差距和退出等候，选日不重新请求", async () => {
  const requests = show();
  const user = userEvent.setup();
  const match = await screen.findByRole("table", { name: "综合分与代码顺序对照" });
  expect(within(match).getByText("+4.20%")).toBeInTheDocument();
  expect(within(match).getByText("-1.00%")).toBeInTheDocument();
  expect(screen.getByText(/完成笔数不足/)).toBeInTheDocument();
  expect(screen.getByText(/估值拉开了最大差距，多 9.50 分/)).toBeInTheDocument();
  expect(screen.getByText("1 个交易日")).toBeInTheDocument();
  expect(screen.getByText("+210.00 元")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /第 2 名/ })).toHaveAttribute("href", data.trades[0].top[1].link);
  await user.click(screen.getByRole("button", { name: "下一次选股" }));
  expect(screen.getByText("跳空超限")).toBeInTheDocument();
  expect(screen.getByText(/不改买第二名/)).toBeInTheDocument();
  expect(screen.queryByText("扣费后盈亏")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /样本末日/ }));
  expect(screen.getByText(/当日空仓/)).toBeInTheDocument();
  expect(screen.queryByRole("table", { name: "候选股得分明细" })).not.toBeInTheDocument();
  expect(requests).toHaveBeenCalledTimes(1);
  expect(requests).toHaveBeenCalledWith("/api/research/opportunities/single", expect.not.objectContaining({ method: "POST" }));
});

it("末期持有与未确认不伪造现金、胜率或退出", async () => {
  const holding: SingleReport = {
    ...data,
    trades: [{ ...data.trades[0], status: "open", exit_day: null, exit_price: null, confirmed: null, delay: 0, cash_after: null, profit: null }],
    latest: { ...data.latest, holding: "600010.SH" },
    selected: { ...data.selected, signals: 1, skipped: 0, open: true, closed: 0, wins: 0, win_rate: null, mean_net: null },
    validation: [],
  };
  const user = userEvent.setup();
  show(holding, "?mode=single&date=2024-01-10");
  expect(await screen.findByText("资金已占用，持有期间不再另选。")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "上一次选股" }));
  expect(screen.getByText("未确认")).toBeInTheDocument();
  expect(screen.getByText("期末仍持有")).toBeInTheDocument();
  expect(screen.queryByText("退出后现金")).not.toBeInTheDocument();
  expect(screen.getByText("0 / 0")).toBeInTheDocument();
});

it("分红送股、分次卖出和年度现金变化单列，不把缺失年度对照填成零", async () => {
  const user = userEvent.setup();
  show({
    ...data,
    selected: { ...data.selected, by_year: { 2024: { closed: 1, wins: 1, return: 0.042 } } },
    trades: [{
      ...data.trades[0], invested: 4009, net: 210 / 4009, initial_target: 10.5, target: 9.46,
      distributions: [{ day: "2024-01-04", cash: 40, shares: 40 }],
      sales: [{ day: "2024-01-05", shares: 400, price: 9.5, charge: 16 }, { day: "2024-01-08", shares: 40, price: 10, charge: 5 }],
    }],
  });
  expect(await screen.findByText(/按八成计/)).toHaveTextContent("40 股");
  expect(screen.getByText("初始目标价").parentElement).toHaveTextContent("¥10.50");
  expect(screen.getByText("确认时目标价").parentElement).toHaveTextContent("¥9.46");
  expect(screen.getByText("卖出 2024-01-05")).toBeInTheDocument();
  expect(screen.getByText("卖出 2024-01-08")).toBeInTheDocument();
  expect(screen.getByText(/210.00 元/)).toHaveTextContent("+5.24%");
  await user.click(screen.getByText("逐年胜率与账户收益"));
  const year = screen.getByRole("row", { name: /2024 1 \/ 1/ });
  expect(within(year).getByText("+4.20%")).toBeInTheDocument();
  expect(within(year).getByText("—")).toBeInTheDocument();
});

it("未达标提示、最大单笔损失与同日同资金配对对照分别可查", async () => {
  const user = userEvent.setup();
  show({
    ...data,
    historical_passed: false, quality: "warnings",
    paired: { paired: 1, excluded: 1, rank_wins: 0, code_wins: 1, mean_profit_delta: -150 },
    trades: [{ ...data.trades[0], exit_price: 9.7, profit: -150, cash_after: 4850 }, data.trades[1]],
  }, "?mode=single&date=2024-01-08");
  expect(await screen.findByText(/未通过历史检验/)).toBeVisible();
  expect(screen.getByText(/数据质量存在警告/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "亏损最大" }));
  expect(screen.getByLabelText("复盘日期")).toHaveValue("2024-01-02");
  expect(screen.getByText("-150.00 元")).toBeVisible();
  await user.click(screen.getByText("评分规则、成本与早期方案"));
  expect(screen.getByText(/平均净盈亏差为 -150.00 元/)).toBeVisible();
});

it("无记录时保留所选日期，不自动改成相邻交易日", async () => {
  show(data, "?mode=single&date=2024-01-06");
  expect(await screen.findByText(/这天没有复盘记录/)).toBeInTheDocument();
  expect(screen.getByLabelText("复盘日期")).toHaveValue("2024-01-06");
  expect(screen.queryByText("首选依据")).not.toBeInTheDocument();
});

it("服务未升级时仍能进入自选股功能，不触发旧的信号报告请求", async () => {
  const user = userEvent.setup();
  const requests = show({} as SingleReport);
  expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法读取");
  await user.click(screen.getByRole("tab", { name: "自选与扫描" }));
  expect(screen.getByRole("button", { name: "复盘这些股票" })).toBeVisible();
  expect(requests).toHaveBeenCalledTimes(1);
});
