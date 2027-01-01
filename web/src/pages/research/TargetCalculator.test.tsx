import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { matchesTarget, type TargetQuote } from "@/lib/opportunities";
import { quote5k, quote50k, quoteAtExit, quoteWithLots, reviewFixture } from "@/test/target-quote";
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

it("自定卖价同时比较五档本金，切换保留卖价，编辑时清除过期收益", async () => {
  const requests = vi.fn(async (_url: string, options: RequestInit) => {
    const q = JSON.parse(String(options.body));
    return Response.json(quoteAtExit(q.budget, q.exit_cents));
  });
  vi.stubGlobal("fetch", requests);
  const { user, submit } = await show();
  const exit = screen.getByLabelText("假设卖价（元，选填）");
  await user.type(exit, "10.56");
  await user.click(submit);
  expect(await screen.findByRole("status")).toHaveTextContent("按全部预算 4.03% · 未达，还差 ¥0.13/股");
  expect(screen.getByRole("status")).toHaveTextContent("按投入 5.03% · 达到最低卖价");
  await user.click(screen.getByText("按相同入场价比较五档预算"));
  const table = await screen.findByRole("table", { name: "五档预算与净目标" });
  expect(within(table).getAllByRole("row")).toHaveLength(6);
  expect(within(table).getByRole("row", { name: /50,000/ })).toHaveTextContent("5.12%");
  expect(requests).toHaveBeenCalledTimes(1);
  await user.click(screen.getByRole("button", { name: "¥5万" }));
  expect(await screen.findByRole("status")).toHaveTextContent("达标，高出 ¥0.01/股");
  expect(screen.getByLabelText("可用预算（元）")).toHaveValue("50000");
  expect(within(table).getByRole("button", { name: "查看 50000 元预算" })).toHaveAttribute("aria-pressed", "true");
  await user.click(within(table).getByRole("button", { name: "查看 10000 元预算" }));
  expect(screen.getByRole("status")).toHaveTextContent("按全部预算 4.66%");
  await user.click(within(table).getByRole("button", { name: "查看 50000 元预算" }));
  expect(requests).toHaveBeenCalledTimes(1);
  await user.clear(exit);
  expect(screen.queryByRole("status")).toBeNull();
  await user.type(exit, "9.501");
  await user.click(submit);
  expect(screen.getByRole("alert")).toHaveTextContent("最多两位小数");
  expect(requests).toHaveBeenCalledTimes(1);
  await user.clear(exit);
  await user.type(exit, "9.50");
  await user.click(submit);
  expect(await screen.findByRole("status")).toHaveTextContent("¥-2,620.765");
  expect(JSON.parse(String(requests.mock.calls[1][1].body))).toMatchObject({ exit_cents: 950, budget: 50000 });
});

it("将整手预算边界与当前预算并列，固定卖价也会扩大亏损", async () => {
  const requests = vi.fn(async () => Response.json(quoteWithLots(5000, 950)));
  vi.stubGlobal("fetch", requests);
  const { user, submit } = await show();
  await user.type(screen.getByLabelText("假设卖价（元，选填）"), "9.50");
  await user.click(submit);
  await user.click(await screen.findByText(/多买 100 股的预算差额 ¥10$/));
  const table = await screen.findByRole("table", { name: "整手边界与预算收益" });
  expect(within(table).getByRole("row", { name: /本档下限/ })).toHaveTextContent("¥4,009股数400净盈亏¥-221.60预算收益-5.53%");
  expect(within(table).getByRole("row", { name: /当前/ })).toHaveTextContent("¥5,000股数400净盈亏¥-221.60预算收益-4.43%");
  expect(within(table).getByRole("row", { name: /下一手起点/ })).toHaveTextContent("¥5,010股数500净盈亏¥-274.50预算收益-5.48%");
  expect(screen.getByRole("status")).toHaveTextContent("取整前比单按万三多 ¥7.66");
  expect(screen.getByLabelText("可用预算（元）")).toHaveValue("5000");
  await user.click(screen.getByRole("button", { name: "¥5万" }));
  expect(table).toHaveTextContent("下一手起点 · ¥50,065");
  expect(screen.getByRole("status")).toHaveTextContent("取整前比单按万三多 ¥0.00");
  expect(requests).toHaveBeenCalledTimes(1);
});

it("所有预算均校验整手区间和下一手成交，兼容全部无区间的旧响应", () => {
  const quote = quoteWithLots();
  const expected = { ...quote5k, exit_cents: 1056 };
  expect(matchesTarget(quoteAtExit(), expected)).toBe(true);
  expect(matchesTarget(quote, expected)).toBe(true);
  const rows = quote.capital_options!;
  const last = rows[4];
  const w = last.lot_window!;
  for (const changed of [
    undefined, { ...w, lower_budget: w.lower_budget - 1 }, { ...w, upper_budget: w.upper_budget + 1 },
    { ...w, minimum_sides: 2 }, { ...w, minimum_premium: 5 }, { ...w, lower_budget_return: 0 },
    { ...w, next: null }, { ...w, next_cost: w.next_cost + 0.01 },
    { ...w, next: { ...w.next!, profit: w.next!.profit + 0.01 } },
    { ...w, next: { ...w.next!, shares: w.next!.shares - 100 } },
    { ...w, next: { ...w.next!, price: 10.01 } },
  ]) {
    const options = [...rows.slice(0, 4), { ...last, lot_window: changed }];
    expect(matchesTarget({ ...quote, capital_options: options }, expected)).toBe(false);
  }
});

it("拒收卖价、目标差额或档位混用", () => {
  const quote = quoteAtExit();
  const expected = { ...quote5k, exit_cents: 1056 };
  expect(matchesTarget(quote, expected)).toBe(true);
  expect(matchesTarget(quoteAtExit(5000, 1055), expected)).toBe(false);
  expect(matchesTarget({ ...quote, hypothetical: { ...quote.hypothetical!, vs_budget_cents: 0 } }, expected)).toBe(false);
  expect(matchesTarget({ ...quote, capital_options: quote.capital_options?.slice(1) }, expected)).toBe(false);
  expect(matchesTarget({ ...quote, capital_options: quoteAtExit(5000, 1055).capital_options }, expected)).toBe(false);
  expect(matchesTarget(quote, quote5k)).toBe(false);
  const changed = { ...quote.hypothetical!, profit: quote.hypothetical!.profit + 1 };
  expect(matchesTarget({ ...quote, hypothetical: changed }, expected)).toBe(false);
  // A switch may use any row, even one that wasn't initially selected.
  const others = quote.capital_options!;
  const last = others[4];
  if (last.status !== "illustration") throw new Error("missing quote");
  for (const replaced of [
    { ...last, cash_left: last.cash_left + 1 },
    { ...last, buy_fees: last.buy_fees + 1 },
    { ...last, nominal: { ...last.nominal, profit: last.nominal.profit + 1 } },
    { ...last, break_even: { ...last.break_even, price: last.break_even.price + 0.001 } },
  ]) {
    expect(matchesTarget({ ...quote, capital_options: [...others.slice(0, 4), replaced] }, expected)).toBe(false);
  }
});

it("自填预算不足一手仍可切换到可买的档位，修改费率或价格后不沿用旧报价", async () => {
  const onlyPresets = quoteAtExit().capital_options;
  const short: TargetQuote = {
    mode: "target", verified: false, filled: false, entry_cents: 1000, budget: 1000, target: 5,
    cost_model: "screen", exit_cents: 1056, shares: 0, one_lot: 1006, status: "budget_short",
    capital_options: onlyPresets,
  };
  const fetcher = vi.fn(async () => Response.json(short));
  vi.stubGlobal("fetch", fetcher);
  const user = userEvent.setup();
  render(<QueryClientProvider client={new QueryClient()}>
    <TargetCalculator budget={1000} target={5} costModel="screen" standalone />
  </QueryClientProvider>);
  await user.type(screen.getByLabelText("参考入场价（元）"), "10");
  await user.type(screen.getByLabelText("假设卖价（元，选填）"), "10.56");
  await user.click(screen.getByRole("button", { name: "计算卖价" }));
  expect(await screen.findByRole("status")).toHaveTextContent("还差 ¥6.00");
  await user.click(screen.getByRole("button", { name: "¥5万" }));
  expect(screen.getByRole("status")).toHaveTextContent("按全部预算 5.12%");
  await user.selectOptions(screen.getByLabelText("费用口径"), "single");
  await user.click(screen.getByRole("button", { name: "¥5,000" }));
  expect(screen.queryByRole("status")).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it("极端价格比按成交金额校验浮点精度，达标差值仍精确到分", () => {
  const rows = [
    [5000, 499000, 4999.99], [10000, 998500, 9999.985], [50000, 4993500, 49999.9155],
    [100000, 9987000, 99999.831], [200000, 19974000, 199999.662],
  ].map(([budget, shares, invested]) => {
    const sale = (price: number) => {
      const gross = price * shares;
      const sell_fees = Math.max(5, gross * 0.0003) + gross * 0.002;
      const profit = gross - sell_fees - invested;
      return { price, sell_fees, profit, net: profit / invested, budget_return: profit / budget };
    };
    const nominal = sale(0.02);
    const hypothetical = { ...sale(1000000), met: true, budget_met: true, vs_net_cents: 99999998, vs_budget_cents: 99999998 };
    // The exact decimal return differs from division of rounded binary numbers by one ULP.
    if (budget === 10000) hypothetical.net = 99620493.43074165;
    return { ...quote5k, budget, shares, invested, entry_cents: 1, exit_cents: 100000000, one_lot: 6.001,
      buy_fees: invested - shares / 100, cash_left: budget - invested,
      nominal, break_even: nominal, net_target: nominal, budget_target: nominal, hypothetical };
  });
  const input = { ...rows[1], capital_options: rows };
  expect(matchesTarget(input, input)).toBe(true);
  const wrong = { ...input.hypothetical, vs_budget_cents: 99999997 };
  expect(matchesTarget({ ...input, hypothetical: wrong }, input)).toBe(false);
});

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
