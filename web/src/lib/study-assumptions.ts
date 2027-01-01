import type { Language } from "@/i18n";

// Describe the frozen assumptions. Instrument-specific costs still come from
// each archived report, never from an estimate made in the browser.
export function feeAssumptions(fees: Record<string, unknown>, lang: Language) {
  const t = (zh: string, en: string) => lang === "zh" ? zh : en;
  const fmt = new Intl.NumberFormat(lang === "zh" ? "zh-CN" : "en-US", { maximumFractionDigits: 10 });
  const amount = (key: string, multiplier: number, unit: string) => {
    const raw = fees[key];
    const n = typeof raw === "number" ? raw : typeof raw === "string" && raw.trim() ? Number(raw) : NaN;
    return Number.isFinite(n * multiplier) && n >= 0 ? fmt.format(n * multiplier) + unit : "—";
  };
  const bp = t(" 基点", " bp");
  return [
    t("佣金 ", "Commission ") + amount("commission_rate", 10000, bp),
    t("最低佣金 ", "Minimum ") + amount("minimum_commission", 1, t(" 元", " CNY")),
    t("卖出税 ", "Sale tax ") + amount("sell_tax_rate", 10000, bp),
    t("滑点 ", "Slippage ") + amount("slippage_bps", 1, bp),
  ];
}

// Show only values present in the archived or previewed policy. Do not fill in
// a missing cap using the current defaults.
export function portfolioAssumptions(policy: Record<string, unknown>, lang: Language) {
  const t = (zh: string, en: string) => lang === "zh" ? zh : en;
  const fmt = new Intl.NumberFormat(lang === "zh" ? "zh-CN" : "en-US", {
    style: "percent", maximumFractionDigits: 6,
  });
  const lines: string[] = [];
  if (policy.allocation_method === "equal_weight") lines.push(t("等权分配", "Equal weighting"));
  const count = policy.max_positions;
  if (typeof count === "number" && Number.isSafeInteger(count) && count > 0) {
    lines.push(t(`最多持有 ${count} 个标的`, `Up to ${count} positions`));
  }
  for (const [key, label] of [
    ["max_target_weight", t("单个标的权重上限", "Maximum weight per instrument")],
    ["max_risk_contribution", t("风险贡献上限", "Risk contribution cap")],
    ["target_gross_exposure", t("目标总敞口", "Target gross exposure")],
    ["cash_buffer", t("预留现金", "Cash buffer")],
  ]) {
    const value = policy[key];
    if (typeof value === "number" && Number.isFinite(value)) lines.push(label + " " + fmt.format(value));
  }
  return lines;
}
