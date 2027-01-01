import { useState, type FormEvent } from "react";
import { useMutation } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { CapitalTable } from "@/components/research/report/CapitalTable";
import { ApiError } from "@/lib/api";
import { matchesTarget, pct, price, quoteTarget, type TargetCase, type TargetQuote, type TargetRequest } from "@/lib/opportunities";
import { useText } from "./opportunity-labels";
import { OpportunityBudgets } from "./OpportunityBudgets";

// The event study applies charges smaller than a cent. Rounding an unaffordable
// lot down to the nearest cent would make the budget warning self-contradictory.
const money = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 4 });

function BudgetOutcomes({ quote, choose }: { quote: TargetQuote; choose: (value: string) => void }) {
  const t = useText();
  const [open, setOpen] = useState(false);
  if (!quote.capital_options) return null;
  return <details onToggle={e => setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer py-2 text-sm font-medium text-primary">
      {t("按相同入场价比较五档预算", "Compare five budgets at this entry price")}
    </summary>
    {open && <>
      <p className="pb-2 text-xs leading-5">{quote.exit_cents != null
        ? t(`假设以 ¥${price(quote.exit_cents / 100)} 全部卖出。`, `Assume one sale at ¥${price(quote.exit_cents / 100)}. `)
        : t("假设按名义涨幅对应的价格卖出。", "Assume a sale at the nominal target. ")}
        {t(`下表两种最低卖价均以净赚 ${quote.target}% 为目标。点预算金额可查看该档费用与盈亏。`,
          `Each required price targets ${quote.target}% after costs. Select a budget to review costs and P/L.`)}
      </p>
      <CapitalTable label={t("五档预算与净目标", "Budgets and net targets")} current={quote.budget}
        columns={[t("预算", "Budget"), t("股数", "Shares"), t("预算净收益", "Net on budget"),
          t("按投入最低卖价", "Min. on invested"), t("按预算最低卖价", "Min. on budget"), t("余款占比", "Idle cash")]}
        rows={quote.capital_options.map(o => ({
          budget: o.budget,
          heading: <button type="button" className="min-h-9 text-primary underline underline-offset-4"
            aria-pressed={o.budget === quote.budget} onClick={() => choose(String(o.budget))}
            aria-label={t(`查看 ${o.budget} 元预算`, `Review budget of ${o.budget} CNY`)}>
            ¥{o.budget.toLocaleString("en-US")}
          </button>,
          values: o.status === "budget_short"
            ? t("不足一手，还差", "Below one lot, short by") + " ¥" + money.format(o.one_lot - o.budget)
            : [o.shares.toLocaleString("en-US"), pct((o.hypothetical ?? o.nominal).budget_return),
              "¥" + price(o.net_target.price), "¥" + price(o.budget_target.price), pct(o.cash_left / o.budget)],
        }))} />
    </>}
  </details>;
}

function LotComparison({ quote }: { quote: Extract<TargetCase, { status: "illustration" }> }) {
  const t = useText();
  const [open, setOpen] = useState(false);
  const window = quote.lot_window;
  if (!window) return null;
  const { lower_budget: low, upper_budget: high, next } = window;
  const whole = (n: number) => n.toLocaleString("en-US");
  const sale = quote.hypothetical ?? quote.nominal;
  const row = (label: string, budget: number, shares: number, profit: number, rate: number) => ({
    budget, heading: <>{label} · ¥{whole(budget)}</>,
    values: [whole(shares), "¥" + money.format(profit), pct(rate)],
  });
  return <details onToggle={e => setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer py-2 font-medium text-primary">
      {t("整手预算区间", "Budget range for this lot count")} · {next
        ? t(`多买 100 股的预算差额 ¥${whole(next.budget - quote.budget)}`,
          `Another 100 shares would require ¥${whole(next.budget - quote.budget)} more`)
        : t("下一手超出 50 万元试算上限", "Next lot exceeds the ¥500,000 limit")}
    </summary>
    {open && <div className="space-y-1.5 text-xs leading-5 [overflow-wrap:anywhere]">
      <p>{t(
        `整元预算在 ¥${whole(low)} 至 ¥${whole(high)} 时，可买 ${whole(quote.shares)} 股。假设均按 ¥${price(sale.price)} 卖出。`,
        `Whole budgets from ¥${whole(low)} through ¥${whole(high)} buy ${whole(quote.shares)} shares. All rows assume an exit at ¥${price(sale.price)}.`,
      )}</p>
      <CapitalTable label={t("整手边界与预算收益", "Lot boundaries and return on budget")} current={quote.budget}
        columns={[t("预算", "Budget"), t("股数", "Shares"), t("净盈亏", "Net P/L"), t("预算收益", "On budget")]}
        rows={[
          ...(low < quote.budget ? [row(t("本档下限", "Minimum"), low, quote.shares, sale.profit, window.lower_budget_return)] : []),
          row(t("当前", "Current"), quote.budget, quote.shares, sale.profit, sale.budget_return),
          ...(next ? [row(t("下一手起点", "Next lot"), next.budget, next.shares, next.profit, next.budget_return)] : []),
        ]} />
      <p>{t(
        `当前买卖两边有 ${window.minimum_sides} 边按最低 5 元计佣金。取整前比单按万三多 ¥${money.format(window.minimum_premium)}。`,
        `The ¥5 minimum applies to ${window.minimum_sides} of the two sides. Before rounding it adds ¥${money.format(window.minimum_premium)} over 0.03%.`,
      )}</p>
      <p className="text-muted-foreground">{t(
        "股数相同时净盈亏相同，预算收益率会随余款变化。多一手也可能扩大亏损。试算不会改动预算。",
        "At the same share count, cash left changes the return on budget while net P/L stays fixed. Another lot can increase losses. Your input stays unchanged.",
      )}</p>
    </div>}
  </details>;
}

function QuoteResult({ quote, close }: { quote: TargetQuote; close?: number }) {
  const t = useText();
  if (quote.status === "budget_short") return <p role="status" className="text-sm">
    {t("预算不足一手。含买入费用，100 股需", "Below one lot. Including costs, 100 shares need")} ¥{money.format(quote.one_lot)}
    {t("，还差", ", short by")} ¥{money.format(quote.one_lot - quote.budget)}
    {quote.one_lot <= 500000 && <> · {t("按整元试算最低需", "Minimum whole-yuan budget")} ¥{Math.ceil(quote.one_lot).toLocaleString("en-US")}</>}
  </p>;
  const { target, nominal, break_even, net_target, budget_target } = quote;
  const custom = quote.hypothetical;
  const threshold = (delta: number) => delta === 0
    ? t("达到最低卖价", "At the required price")
    : (delta < 0 ? t("未达，还差", "Short by") : t("达标，高出", "Above by")) +
      " ¥" + price(Math.abs(delta) / 100) + t("/股", "/share");
  const gap = close != null && Math.abs(quote.entry_cents - Math.round(close * 100)) * 100 > Math.round(close * 100) * 3;
  const cases = [
    { label: t("保本最低卖价", "Break-even sale"), sale: break_even },
    { label: t("股价涨 " + target + "%", "Price up " + target + "%"), sale: nominal },
    { label: t("实际投入净赚 " + target + "% 的最低卖价", "Minimum for " + target + "% net on invested"), sale: net_target },
    { label: t("全部本金净赚 " + target + "% 的最低卖价", "Minimum for " + target + "% net on budget"), sale: budget_target },
  ];
  return <div className="space-y-2 tabular-nums" role="status">
    {gap && <p className="font-medium">{t(
      "与观察日收盘价相差超过 3%，按原规则不会入场。下方仅展示成本影响。",
      "Gap above 3% from the observed close. The study would skip entry. Costs shown for illustration.",
    )}</p>}
    <p className="text-xs leading-5">{quote.shares.toLocaleString("en-US")} {t("股", "shares")}
      {" · "}{t("含费投入", "Invested")} ¥{money.format(quote.invested)}
      {" · "}{t("买入费用", "Entry costs")} ¥{money.format(quote.buy_fees)}
      {" · "}{t("剩余现金", "Cash left")} ¥{money.format(quote.cash_left)} ({pct(quote.cash_left / quote.budget)})</p>
    {custom && <div className="space-y-1 border-l-2 border-primary bg-muted/40 px-3 py-2">
      <p className="flex flex-wrap gap-x-3 font-medium">
        <span>{t("假设卖价", "Exit scenario")} ¥{price(custom.price)}</span>
        <strong className={custom.profit < 0 ? "text-warning" : undefined}>
          {t("净盈亏", "Net P/L")} ¥{money.format(custom.profit)}
        </strong>
        <span>{t("卖出费用", "Exit costs")} ¥{money.format(custom.sell_fees)}</span>
      </p>
      <p>{t("按投入", "On invested")} {pct(custom.net)} · {threshold(custom.vs_net_cents)}</p>
      <p>{t("按全部预算", "On budget")} {pct(custom.budget_return)} · {threshold(custom.vs_budget_cents)}</p>
    </div>}
    <dl className="divide-y border-y">
      {cases.map(({ label, sale }) => <div key={label} className="grid grid-cols-[minmax(0,1fr)_auto] items-baseline gap-x-2 gap-y-1 py-2">
        <dt className="font-medium">{label}</dt>
        <dd className="text-base font-semibold">¥{price(sale.price)}</dd>
        <dd className="col-span-2 flex flex-wrap gap-x-3 text-xs leading-5">
          <strong>{t("投入净收益", "Net on invested")} {pct(sale.net)}</strong>
          <span>{t("预算收益", "On budget")} {pct(sale.budget_return)}</span>
          <span>{t("净盈亏", "Net P/L")} ¥{money.format(sale.profit)}</span>
          <span>{t("卖出费用", "Exit costs")} ¥{money.format(sale.sell_fees)}</span>
        </dd>
      </div>)}
    </dl>
    <LotComparison quote={quote} />
    <p className="text-xs leading-5 text-muted-foreground">{t(
      "只算这一笔。投入净收益按含费买入金额计算，预算收益按全部本金计算，闲置现金不计息。假设全部股份按所示价格一次卖出。触价或收盘确认后，实际退出价仍可能更低。",
      "One trade only. Net on invested uses the entry outlay including costs. Budget return includes idle cash earning no interest. Each case assumes one sale of all shares. A later exit can be lower than a touch or closing signal.",
    )}</p>
  </div>;
}

interface Props {
  standalone?: boolean;
  onBudgetChange?: (value: string) => void;
  close?: number;
  budget: number;
  target: number;
  costModel: TargetRequest["cost_model"];
  preview?: TargetQuote;
}

export function TargetCalculator({ close, budget, target, costModel: initialModel, preview, standalone, onBudgetChange }: Props) {
  const t = useText();
  const [costModel, setCostModel] = useState(initialModel);
  const quote = useMutation({ mutationFn: quoteTarget, retry: false, gcTime: 0 });
  const [edited, setEdited] = useState(false);
  const [cash, setValue] = useState(String(budget));
  const setCash = (value: string) => {
    setValue(value);
    onBudgetChange?.(value);
  };
  const [error, setError] = useState<"entry" | "budget" | "target" | "exit" | null>(null);
  const initial = !edited && close != null && preview && matchesTarget(preview, {
    mode: "target", cost_model: costModel, entry_cents: Math.round(close * 100), budget, target,
  }) ? preview : undefined;
  const response = quote.data ?? initial;
  // Only a complete, validated quote can be re-used. Editing any field detaches it.
  const selected = response?.capital_options?.find(o => o.budget === Number(cash));
  const current = selected ? { ...selected, capital_options: response?.capital_options }
    : response?.budget === Number(cash) ? response : undefined;
  const update = () => {
    // Detach from an in-flight request too. Its result belongs to the old inputs.
    quote.reset();
    setError(null);
    setEdited(true);
  };
  const choose = (value: string) => {
    if (value === cash) return;
    setCash(value);
    if (current?.capital_options?.some(o => o.budget === Number(value))) return;
    update();
    // Legacy quotes and observation previews only describe the original budget.
    if (current) quote.mutate({
      mode: "target", cost_model: costModel, entry_cents: current.entry_cents, target: current.target, budget: Number(value),
      ...(current.exit_cents != null && { exit_cents: current.exit_cents }),
    });
  };
  const calculate = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const entry = String(values.get("entry")).trim();
    const exit = String(values.get("exit") ?? "").trim();
    const exitCents = Math.round(Number(exit) * 100);
    const budgetValue = cash.trim();
    const targetValue = String(values.get("target")).trim();
    const cents = Math.round(Number(entry) * 100);
    if (!/^\d+(\.\d{1,2})?$/.test(entry) || cents < 1 || cents > 100000000) return setError("entry");
    if (!/^\d+$/.test(budgetValue) || +budgetValue < 1 || +budgetValue > 500000) return setError("budget");
    if (!/^\d+$/.test(targetValue) || +targetValue < 1 || +targetValue > 30) return setError("target");
    if (exit && (!/^\d+(\.\d{1,2})?$/.test(exit) || exitCents < 1 || exitCents > 100000000)) return setError("exit");
    setEdited(true);
    quote.mutate({ mode: "target", cost_model: costModel, entry_cents: cents, budget: +budgetValue,
      target: +targetValue, ...(exit && { exit_cents: exitCents }) });
  };
  const unsupported = quote.error instanceof ApiError && [400, 404, 422].includes(quote.error.status);
  const heading = close == null
    ? t("按入场价试算保本和净收益目标", "Calculate break-even and net targets")
    : t("调整入场价，查看保本和净收益目标", "Change entry price and check net targets");
  const fields =
    <div className="max-w-3xl space-y-3 pb-3">
      <p className="text-xs leading-5 text-muted-foreground">{t(
        "按 100 股整手试算。调整参数只影响下方结果，不改变历史筛查或持仓。",
        "Uses 100-share lots. Changing these values leaves the historical screen and holdings untouched.",
      )}</p>
      <form className="space-y-2" autoComplete="off" onChange={update} onSubmit={calculate} noValidate>
        {standalone && <label className="flex flex-wrap items-center gap-2">
          <span>{t("费用口径", "Cost model")}</span>
          <select className="h-11 max-w-full rounded-md border bg-background px-2 sm:h-9"
            value={costModel} onChange={e => setCostModel(e.target.value === "screen" ? "screen" : "single")}>
            <option value="single">{t("单持仓 · 含过户费", "Single holding · with transfer fees")}</option>
            <option value="screen">{t("自选与扫描 · 规则 C", "Watchlist & scan · Rule C")}</option>
          </select>
        </label>}
        <div className="grid grid-cols-2 items-end gap-2 text-xs sm:grid-cols-[repeat(auto-fit,minmax(min(100%,8rem),1fr))] [&_label]:min-w-0 [&_label]:space-y-1">
          <label><span>{t("参考入场价（元）", "Entry (CNY)")}</span>
            <Input className="h-11 sm:h-9" name="entry" inputMode="decimal"
              defaultValue={close?.toFixed(2)} aria-invalid={error === "entry"} placeholder={t("输入价格", "Enter price")} /></label>
          <label><span>{t("可用预算（元）", "Budget (CNY)")}</span>
            <Input className="h-11 sm:h-9" name="budget" inputMode="numeric"
              value={cash} onChange={event => setCash(event.target.value)} aria-invalid={error === "budget"} /></label>
          <label><span>{t("目标收益（%）", "Return goal (%)")}</span>
            <Input className="h-11 sm:h-9" name="target" inputMode="numeric"
              defaultValue={target} aria-invalid={error === "target"} /></label>
          <label><span>{t("假设卖价（元，选填）", "Exit (CNY, optional)")}</span>
            <Input className="h-11 sm:h-9" name="exit" inputMode="decimal"
              aria-invalid={error === "exit"} placeholder={t("可留空", "Optional")} /></label>
          <Button type="submit" variant="outline" className="col-span-full h-11 sm:col-auto sm:h-9" disabled={quote.isPending}>
            {quote.isPending ? t("计算中…", "Calculating…") : t("计算卖价", "Calculate")}
          </Button>
        </div>
        <OpportunityBudgets value={cash} choose={choose} />
        {error && <p role="alert" className="text-xs">{error === "entry" || error === "exit"
          ? t("请输入 0.01 至 1,000,000 元的价格，最多两位小数。", "Enter ¥0.01 to ¥1,000,000, up to two decimals.")
          : error === "budget" ? t("预算须为 1 至 500,000 的整数。", "Enter a whole budget from 1 to 500,000.")
          : t("目标收益须为 1 至 30 的整数百分比。", "Enter a whole percentage from 1 to 30.")}</p>}
      </form>
      {quote.isError && <p role="alert">{unsupported
        ? t("当前服务不支持此试算，请核对版本与输入。", "Check the service version and inputs. This calculation is unavailable.")
        : t("无法核对试算结果，请重新计算。", "Could not verify the result. Recalculate to try again.")}</p>}
      {current?.capital_options && <BudgetOutcomes quote={current} choose={choose} />}
      {current && <QuoteResult quote={current} close={close} />}
      <p className="text-xs leading-5 text-muted-foreground">{costModel === "single"
        ? t("单持仓费用。每边含 0.001% 过户费，单边费用按分结算。", "Single-account costs include 0.001% transfer per side, rounded to cents per side.")
        : t("规则 C 费用。不计过户费，计算保留分以下费用。", "Rule C excludes transfer fees and keeps sub-cent charges.")}
        {" "}{t("佣金双边 0.03%，每边最低 5 元。滑点每边 0.1%，卖出税 0.1%。未计分红送转、排队与冲击。",
          "Commission 0.03% (¥5 minimum) and slippage 0.1% each way, plus 0.1% sell tax. Excludes distributions, queueing and market impact.")}</p>
    </div>;
  return standalone ? <section className="space-y-3 py-2 text-sm">
    <h2 className="text-base font-semibold">{heading}</h2>
    <p>{t("输入买入价，查看保本和净达标最低卖价。也可填入假设卖价，比较不同预算扣费后的盈亏。试算不预测股价。",
      "Enter an entry price to calculate break-even and net targets. Add an exit price to compare profits or losses after costs across budgets. These are scenarios, not forecasts.")}</p>
    {fields}
  </section> : <details className="min-w-0 text-sm">
    <summary className="cursor-pointer py-2.5 font-medium text-primary">{heading}</summary>
    {fields}
  </details>;
}
