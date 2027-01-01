import { pct, type TargetPeriod, type TargetReview } from "@/lib/opportunities";
import { useText } from "./opportunity-labels";

function Count({ label, hits, total }: { label: string; hits: number; total: number }) {
  return <div>
    <dt className="text-xs text-muted-foreground">{label}</dt>
    <dd className="flex flex-wrap items-baseline gap-x-2">
      <strong className="text-lg">{pct(total ? hits / total : null)}</strong>
      <span className="text-xs text-muted-foreground">{hits} / {total}</span>
    </dd>
  </div>;
}

function Period({ label, row }: { label: string; row: TargetPeriod }) {
  return <tr className="border-b">
    <th scope="row" className="text-left font-medium">{label}
      <span className="mt-1 block font-normal text-muted-foreground">{row.start} – {row.end}</span>
    </th>
    <td>{row.total}</td>
    <td className="font-medium">{pct(row.met_rate)}<span className="block text-muted-foreground">{row.met} / {row.closed}</span></td>
    <td>{pct(row.mean_net)}</td><td>{pct(row.mean_hold)}</td><td>{pct(row.worst_net)}</td>
  </tr>;
}

export function TargetHistory({ report }: { report: TargetReview }) {
  const t = useText();
  const { all, recent, earlier, target } = report;
  const label = earlier ? t("近 365 天", "Last 365 days") : t("已覆盖时段", "Available period");
  return <section className="space-y-2 py-1" aria-label={t("净收益达标复核", "Net target review")}>
    <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
      <h4 className="font-semibold">{label} · {t("净赚至少 ", "Net gain of at least ")}{target}%</h4>
      <span className="text-xs text-muted-foreground">{recent.start} – {recent.end}</span>
    </div>
    <p className="text-sm">{!recent.closed
      ? recent.total ? t("没有完成退出的记录，无法估计达标率。", "No completed exits. Target rate unavailable.")
        : t("没有触发观察条件，无法估计达标率。", "No signals in this period. Target rate unavailable.")
      : t(
        recent.closed + " 笔退出中有 " + recent.met + " 笔达标，最差一笔净收益 " + pct(recent.worst_net) + "。",
        recent.met + " of " + recent.closed + " completed exits met the goal. Worst net return " + pct(recent.worst_net) + ".",
      )}
      {recent.closed > 0 && recent.closed < 30 && t(
        " 完成笔数不足 30，单次涨跌对比例影响较大。",
        " Fewer than 30 exits. A single move can materially affect this rate.",
      )}</p>
    {!recent.closed && all.last_exit && <p className="text-xs leading-5">
      {t("最近一次完成退出", "Last completed exit")} · {all.last_exit}
      {all.last_signal && <>{" · "}{t("最近观察", "Last signal")} {all.last_signal}</>}
    </p>}
    {recent.paths > 0 && <dl className="grid grid-cols-2 gap-x-3 gap-y-2 py-1 md:grid-cols-4">
      <Count label={t("盘中触价", "Intraday touch")} hits={recent.touched} total={recent.paths} />
      <Count label={t("收盘确认", "Confirmed close")} hits={recent.confirmed} total={recent.paths} />
      <Count label={t("扣费后盈利", "Profitable after costs")} hits={recent.wins} total={recent.closed} />
      <Count label={t("净收益达标", "Net target met")} hits={recent.met} total={recent.closed} />
    </dl>}
    {recent.paths > 0 && <p className="text-xs leading-5 text-muted-foreground">{t(
      "触价、确认看路径完整的记录。盈利、达标只看能与持有到期对照的退出，以含费投入为分母。",
      "Touches and confirmations use complete paths. Wins and net targets use paired exits with the hold control, based on entry outlay including costs.",
    )} {recent.confirmed_closed > 0 && t(
      "收盘确认且完成退出的 " + recent.confirmed_closed + " 笔里，" + recent.confirmed_met + " 笔扣费后达标。",
      "Of " + recent.confirmed_closed + " confirmed exits, " + recent.confirmed_met + " met the net goal.",
    )}</p>}
    {recent.closed > 0 && recent.mean_delta != null && <p className="text-xs leading-5">
      {t("对比同次入场后持有到期，平均净收益差", "Mean net difference vs. holding the same entries to maturity")}
      {" "}{recent.mean_delta > 0 ? "+" : ""}{(recent.mean_delta * 100).toFixed(2)} {t("个百分点。提前退出后的现金不计息。", "pp. Cash earns no interest after an early exit.")}
    </p>}
    {earlier && <div className="overflow-x-auto">
      <table aria-label={t("按观察日比较净达标率", "Net target rates by observation date")}
        className="w-full min-w-[36rem] text-right text-xs tabular-nums [&_td]:p-2 [&_th]:p-2">
        <thead className="bg-muted"><tr>
          <th scope="col" className="text-left">{t("观察日", "Signal date")}</th>
          <th scope="col">{t("观察数", "Signals")}</th><th scope="col">{t("净达标 / 退出", "Met / exited")}</th>
          <th scope="col">{t("平均净收益", "Avg. net")}</th><th scope="col">{t("持有到期均值", "Hold avg.")}</th><th scope="col">{t("最差净收益", "Worst net")}</th>
        </tr></thead>
        <tbody>
          <Period label={label} row={recent} />
          <Period label={t("此前", "Earlier")} row={earlier} />
          <Period label={t("全期", "All")} row={all} />
        </tbody>
      </table>
    </div>}
    <p className="text-xs leading-5 text-muted-foreground">{t(
      "以观察日归组，只使用截至原观察日的行情。未完成、无法买入和退出受阻的记录保留在观察数中。历史比例不能预测未来。",
      "Grouped by signal date using data through the original cutoff. Signals include pending, skipped and blocked cases. Historical rates are not forecasts.",
    )}</p>
  </section>;
}
