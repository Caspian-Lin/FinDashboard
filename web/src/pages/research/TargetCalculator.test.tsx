import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { matchesTarget, type TargetQuote } from "@/lib/opportunities";
import { quote5k, quote50k, reviewFixture } from "@/test/target-quote";
import { TargetCalculator } from "./TargetCalculator";
import { TargetHistory } from "./TargetHistory";

afterEach(() => vi.unstubAllGlobals());

async function show(preview?: TargetQuote) {
  const user = userEvent.setup();
  render(<QueryClientProvider client={new QueryClient()}>
    <TargetCalculator close={10} budget={5000} target={5} costModel="screen" preview={preview} />
  </QueryClientProvider>);
  await user.click(screen.getByText(/调整入场价/));
  return { user, submit: screen.getByRole("button", { name: "计算卖价" }), price: screen.getByLabelText("参考入场价（元）") };
}

it("沿用平开行，切换本金按新手数重算且不携带股票或日期", async () => {
  const requests = vi.fn(async () => Response.json(quote50k));
  vi.stubGlobal("fetch", requests);
  const { user } = await show(quote5k);
  expect(requests).not.toHaveBeenCalled();
  expect(screen.getByRole("status")).toHaveTextContent("400 股 · 含费投入 ¥4,009.00");
  expect(screen.getByRole("status")).toHaveTextContent("预算收益 4.03%");
  expect(screen.getByRole("status")).toHaveTextContent("投入净收益 5.03%");
  expect(screen.getByRole("status")).toHaveTextContent("¥10.56");
  expect(screen.getByRole("status")).toHaveTextContent("全部本金净赚 5% 的最低卖价¥10.69");
  const presets = screen.getByRole("group", { name: "常用本金" });
  expect(within(presets).getAllByRole("button")).toHaveLength(5);
  await user.click(within(presets).getByRole("button", { name: "¥5万" }));
  expect((await screen.findByRole("status"))).toHaveTextContent("4,900 股");
  expect(screen.getByRole("status")).toHaveTextContent("¥10.54");
  expect(screen.getByRole("status")).toHaveTextContent("全部本金净赚 5% 的最低卖价¥10.55");
  expect(screen.getByRole("status")).toHaveTextContent("剩余现金 ¥936.30");
  expect(requests).toHaveBeenCalledExactlyOnceWith("/api/research/opportunities", expect.objectContaining({
    method: "POST", body: JSON.stringify({ mode: "target", cost_model: "screen", entry_cents: 1000, target: 5, budget: 50000 }),
  }));
});

it("编辑即隐藏旧试算，晚到的旧响应不能覆盖新输入，每次输入不会请求", async () => {
  let finish!: (value: Response) => void;
  const requests = vi.fn(() => new Promise<Response>(resolve => { finish = resolve; }));
  vi.stubGlobal("fetch", requests);
  const { user, submit, price } = await show(quote5k);
  await user.click(submit);
  await user.clear(price);
  await user.type(price, "11.125");
  await act(async () => { finish(Response.json(quote5k)); });
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
  await user.click(submit);
  expect(screen.getByRole("alert")).toHaveTextContent("最多两位小数");
  expect(requests).toHaveBeenCalledTimes(1);
});

it("拒绝旧版本、费率错配、预算不符、收益不达标或人为缺项的返回", async () => {
  expect(matchesTarget({ ...quote5k, cost_model: "single" }, quote5k)).toBe(false);
  expect(matchesTarget(quote50k, quote5k)).toBe(false);
  expect(matchesTarget({ ...quote5k, net_target: quote5k.nominal }, quote5k)).toBe(false);
  expect(matchesTarget({ ...quote5k, budget_target: quote5k.net_target }, quote5k)).toBe(false);
  expect(matchesTarget({ ...quote5k, break_even: undefined } as unknown as TargetQuote, quote5k)).toBe(false);
  const requests = vi.fn().mockResolvedValueOnce(Response.json({ mode: "evidence" }))
    .mockResolvedValueOnce(Response.json({ detail: "unsupported" }, { status: 422 }));
  vi.stubGlobal("fetch", requests);
  const { user, submit } = await show();
  await user.click(submit);
  expect(await screen.findByRole("alert")).toHaveTextContent("无法核对试算结果");
  await user.click(submit);
  expect(await screen.findByRole("alert")).toHaveTextContent("当前服务不支持");
  expect(screen.queryByText("保本最低卖价")).not.toBeInTheDocument();
});

it("不足一手时保留分以下费用，不提供目标价", async () => {
  const reply = { mode: "target", status: "budget_short", budget: 1007, target: 5, cost_model: "screen",
    filled: false, verified: false, shares: 0, one_lot: 1007.001, entry_cents: 1001 };
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(reply)));
  const { user, submit, price } = await show();
  await user.clear(price);
  await user.type(price, "10.01");
  const cash = screen.getByLabelText("可用预算（元）");
  await user.clear(cash);
  await user.type(cash, "1007");
  await user.click(submit);
  expect(await screen.findByRole("status")).toHaveTextContent("100 股需 ¥1,007.001");
  expect(screen.getByRole("status")).toHaveTextContent("还差 ¥0.001 · 按整元试算最低需 ¥1,008");
  expect(screen.queryByText("保本最低卖价")).not.toBeInTheDocument();
});

it("触价、确认与完成退出分母独立，近期零达标与无退出分开", () => {
  const { rerender } = render(<TargetHistory report={reviewFixture} />);
  expect(screen.getByText(/2 笔退出中有 0 笔达标/)).toHaveTextContent("-8.00%");
  expect(screen.getByText(/收盘确认且完成退出的 1 笔/)).toBeInTheDocument();
  const cells = within(screen.getByRole("row", { name: /净达标率/ })).getAllByRole("cell");
  expect(cells[1]).toHaveTextContent("66.67%");
  expect(cells[0]).toHaveTextContent("0.00%");
  expect(screen.getByRole("row", { name: /沪深 300/ })).toHaveTextContent("-4.00 · 0/2");
  expect(screen.getByRole("row", { name: /3 个月国债/ })).toHaveTextContent("覆盖 1/2");
  rerender(<TargetHistory report={{ ...reviewFixture, recent: { ...reviewFixture.recent, closed: 0,
    mean_net: null, worst_net: null, met_rate: null, confirmed_closed: 0 } }} />);
  expect(screen.getByText(/没有完成退出/)).toBeInTheDocument();
  expect(cells[0]).not.toHaveTextContent("0.00%");
});
