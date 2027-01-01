import { price, type VisibleProgress } from "@/lib/opportunities";
import { useStateLabel, useText } from "./opportunity-labels";

/** Delivery of a daily bar is evidence of a price, not a fill. Keep separate
 * from the older paired-study status, which also needs the full hold path. */
export function ObservedProgress({ data, cutoff, paired }: {
  data: VisibleProgress; cutoff: string | null; paired: string;
}) {
  const t = useText();
  const label = useStateLabel();
  if (data.basis !== "daily_postcheck" || data.filled !== false || !cutoff || data.as_of !== cutoff ||
      [data.entry_day, data.touch, data.confirmation, data.reference_day, data.blocked_at].some(day => day && day > cutoff)) {
    return <p role="alert">{t("进度与截止日不符，已隐藏。", "Progress does not match the cutoff and is hidden.")}</p>;
  }
  const reasons: Record<string, string> = {
    halt_or_missing: t("停复牌或当日行情、限制数据不完整", "Suspension, resumption or incomplete daily data"),
    factor_changed: t("复权因子变化，停止沿用原价", "Adjustment changed. Original price no longer comparable"),
    missing_factor: t("缺少可用复权因子", "Adjustment factor unavailable"),
    limit_down: t("开盘触及跌停下限", "Open at the lower price limit"),
  };
  const stage = {
    awaiting_open: t("尚无入场日行情", "No entry session yet"),
    no_entry: t("未入场", "No entry"),
    watching: t("仍在观察", "Observing"),
    awaiting_exit: t("等待下一开盘", "Awaiting next open"),
    exit_reference: t("退出开盘参考", "Indicative exit open"),
    path_blocked: t("观察中断", "Observation interrupted"),
    exit_blocked: t("退出受阻", "Exit blocked"),
  }[data.state];
  return <div role="group" className="space-y-0.5 text-xs leading-5" aria-label={t("截至当日的观察进度", "Progress through cutoff")}>
    <p>{t("截至", "Through")} {data.as_of}
      {data.entry_day && <> · {t("入场", "Entry")} {data.entry_day} · {t("已核对", "Checked")} {data.checked_sessions} {t("个交易日", "sessions")}</>}
      {data.trigger === "expiry" && <> · {t("到期", "At horizon")}</>}
      {" · "}<strong>{stage}</strong>
      {data.state === "exit_reference" && <> {data.reference_day} · ¥{price(data.reference_open)}</>}
    </p>
    {data.entry_day && <p>
      {t("盘中触价", "Intraday touch")} {data.touch ?? "—"} · {t("收盘确认", "Confirmed close")} {data.confirmation ?? "—"}
    </p>}
    {data.blocked_by && <p>{data.blocked_at} · {reasons[data.blocked_by] ?? label(data.blocked_by)}</p>}
    {data.entry_day && paired !== "closed" && <p className="text-muted-foreground">{t(
      "尚无完整配对，保留已观察到的价格，不计入净收益和达标率。",
      "Incomplete pair. Observed prices are retained but excluded from net returns and target rates.",
    )}</p>}
  </div>;
}

export function PairingNote() {
  const t = useText();
  return <p className="text-xs leading-5 text-muted-foreground">{t(
    "按已见日线事后核对。从入场第 2 天看触价和收盘，首次收盘确认或到期后看下一开盘。停复牌、除权或缺数时停止核对。开盘参考不能证明成交，净收益还需与持有到期的完整路径配对。",
    "Retrospective daily bars only. Check touches and closes from session 2 and the next open after confirmation or expiry. Stop at halts, resumptions, adjustments or gaps. Opening prices do not prove fills. Net returns also require a complete hold comparison.",
  )}</p>;
}
