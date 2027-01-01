import type { Language } from "@/i18n";

// Use the archived same-period comparison. Missing or inconsistent evidence
// must remain visible. Do not reconstruct an excess return for an old report.
export function interpretReturn(
  strategy: number | null, benchmark: number | null, excess: number | null, lang: Language,
) {
  const text = (zh: string, en: string) => lang === "zh" ? zh : en;
  if (strategy === null || benchmark === null || excess === null
    || ![strategy, benchmark, excess].every(Number.isFinite)) {
    return {
      comparable: false,
      title: text("这次无法判断是否跑赢基准", "This run cannot establish outperformance"),
      reason: strategy === null || !Number.isFinite(strategy)
        ? text("缺少策略收益。请核对原始结果。", "The strategy return is missing. Check the original result.")
        : benchmark === null || !Number.isFinite(benchmark)
          ? text("缺少同期基准收益，只能说明策略自身的表现。", "The same-period benchmark is missing. Only the strategy’s own return is known.")
          : text("未归档相对收益，请核对原始报告。", "The archived comparison is missing. Check the original report."),
    };
  }
  if (Math.abs(strategy - benchmark - excess) > 1e-8) {
    return {
      comparable: false,
      title: text("比较口径需要核对", "Check the comparison basis"),
      reason: text("记录的相对收益与两项收益之差不一致，暂不判断领先或落后。",
        "The recorded excess return differs from the two returns’ difference. Check the archived inputs before comparing."),
    };
  }
  const points = Math.abs(excess * 100);
  const magnitude = points < 0.01 ? text("不足 0.01", "less than 0.01") : points.toFixed(2);
  const title = excess === 0 ? text("策略与基准持平", "The strategy matched its benchmark")
    : excess < 0 ? text(
      (strategy > 0 ? "策略有盈利，但" : "策略") + "落后基准 " + magnitude + " 个百分点",
      (strategy > 0 ? "The strategy gained but trailed by " : "The strategy trailed by ") + magnitude + " percentage points",
    ) : text(
      (strategy < 0 ? "策略有亏损，但" : "策略") + "领先基准 " + magnitude + " 个百分点",
      (strategy < 0 ? "The strategy lost money but led by " : "The strategy led by ") + magnitude + " percentage points",
    );
  return {
    comparable: true,
    title,
    reason: text("相对表现按策略收益减去同期基准收益计算。", "The comparison uses strategy return minus same-period benchmark return."),
  };
}

export function describeOutcome(outcome: string | null | undefined, lang: Language) {
  const t = (zh: string, en: string) => lang === "zh" ? zh : en;
  if (outcome === "supported") return t("本次样本外证据支持预先登记的假设。结论只适用于这次实验条件。",
    "Out-of-sample evidence supports the registered hypothesis under this experiment’s conditions.");
  if (outcome === "not_supported") return t("本次样本外证据未支持预先登记的假设。可以记录负结果并结束这一轮。",
    "Out-of-sample evidence did not support the registered hypothesis. Record the negative result to close this round.");
  if (outcome === "inconclusive") return t("证据有限，无法确认假设是否获得支持。请核对缺失或未执行的验证阶段。",
    "Evidence is insufficient to assess the hypothesis. Check missing or unexecuted stages.");
  return t("没有可确认的样本外结论。流程状态只能说明实验进度。", "The out-of-sample conclusion is unknown. Process status describes progress only.");
}
