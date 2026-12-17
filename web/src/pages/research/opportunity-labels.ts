import { useLanguage } from "@/i18n";

export function useText() {
  const { lang } = useLanguage();
  return (zh: string, en: string) => lang === "en" ? en : zh;
}

export function useStateLabel() {
  const t = useText();
  const words: Record<string, string> = {
    budget_short: t("开盘不足一手", "Over budget at open"),
    entry_gap: t("跳空超过 3%", "Gap over 3%"),
    entry_at_limit: t("开盘触板", "Limit at open"),
    entry_unavailable: t("开盘不可用", "No opening quote"),
    no_entry: t("资格或复权变化", "Eligibility or adjustment changed"),
    pending: t("未满观察期", "Window in progress"),
    closed: t("已完成", "Completed"),
    incomplete_path: t("期间停牌、除权或缺数", "Path interrupted"),
    exit_unavailable: t("退出受阻或对照缺失", "Exit or comparison unavailable"),
    awaiting_open: t("等待次日开盘", "Awaiting next open"),
  };
  return (key: string) => words[key] ?? key;
}

export function useTradeStatus() {
  const t = useText();
  const words: Record<string, string> = {
    closed: t("已退出", "Closed"),
    open: t("期末仍持有", "Open at end"),
    awaiting_open: t("等待下一开盘", "Awaiting next open"),
    no_entry: t("未买入", "Not entered"),
    budget: t("不足一手", "Below one lot"),
    gap: t("跳空超限", "Opening gap"),
    limit: t("开盘触板", "At price limit"),
    unavailable: t("无法成交", "Unavailable"),
  };
  return (key: string) => words[key] ?? t("状态待核对", "Unknown status");
}

export function useGapLabels() {
  const t = useText();
  const words: Record<string, string> = {
    small_sample: t("完成笔数不足", "Too few closed trades"),
    win_rate: t("胜率未达标", "Win rate below threshold"),
    negative_return: t("累计收益未达标", "Return below threshold"),
    drawdown: t("最大回撤超限", "Drawdown too large"),
    stress: t("双倍成本下未达标", "Missed double-cost test"),
    confidence: t("胜率区间下限不足", "Low confidence bound"),
    baseline: t("未达到对照要求", "Missed control target"),
    fresh_oos: t("缺少全新样本外检验", "No fresh out-of-sample test"),
    unstable: t("早期检验未通过", "Failed early validation"),
    data_quality: t("数据质量存在警告", "Data quality warnings"),
    mean_net: t("单笔平均净收益未达标", "Mean net return below threshold"),
    relative_win: t("相对胜率未达标", "Relative win rate below threshold"),
  };
  return (key: string) => words[key] ?? t("证据不足", "Insufficient evidence");
}
