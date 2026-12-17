import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { decisionAt, largestLead, type SingleReport } from "@/lib/single-opportunity";
import { singleFixture as data } from "@/test/single-report";
import Opportunities from "./Opportunities";

afterEach(() => vi.unstubAllGlobals());

function show(report: SingleReport = data, search = "") {
  const requests = vi.fn(async () => Response.json(report));
  vi.stubGlobal("fetch", requests);
  render(<QueryClientProvider client={new QueryClient()}>
    <MemoryRouter initialEntries={["/research/opportunities" + search]}><Opportunities /></MemoryRouter>
  </QueryClientProvider>);
  return requests;
}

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
