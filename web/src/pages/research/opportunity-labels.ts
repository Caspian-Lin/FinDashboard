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
