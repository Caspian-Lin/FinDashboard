import { price } from "@/lib/opportunities";
import type { EntryReference } from "@/lib/single-opportunity";
import { useText } from "./opportunity-labels";
import { TargetCalculator } from "./TargetCalculator";

export function FlatOpenExample({ example, first, budget = 5000 }: { example?: EntryReference; first?: string; budget?: number }) {
  const t = useText();
  if (!example || example.symbol !== first || example.filled !== false ||
      example.basis !== "if_next_open_equals_close" || !example.qty || example.target == null || example.fees == null) return null;
  const stock = example.name ? `${example.name}（${first}）` : first;
  return <div className="border-l-2 border-primary pl-3 tabular-nums">
    <p className="font-medium">{t(
      `空仓示例 · 若次日仍以 ¥${price(example.entry)} 买入 ${stock}，可买 ${example.qty} 股，收盘确认价 ¥${price(example.target)}。`,
      `Cash only · If ${first} opens at ¥${price(example.entry)} and fills, ${example.qty} shares fit. Closing target ¥${price(example.target)}.`,
    )}</p>
    <p className="text-xs leading-5 text-muted-foreground">{t(
      `预计买入费用 ¥${price(example.fees)}。此处未成交，开盘价变化需重算。买入后最早下一交易日收盘确认，再于下一可卖开盘尝试退出。`,
      `Estimated entry costs ¥${price(example.fees)}. No fill is recorded. Recalculate at the opening price. Confirm from the next session’s close and attempt to exit at the next tradable open.`,
    )}</p>
    <TargetCalculator key={[first, example.entry, budget].join("-")} close={example.entry}
      budget={budget} target={5} costModel="single" />
  </div>;
}
