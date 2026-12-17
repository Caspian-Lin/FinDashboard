import { Link } from "react-router-dom";
import { useStateLabel, useText } from "./opportunity-labels";
import { type Evidence, type Results, pct } from "@/lib/opportunities";

export function Rates({ data }: { data: Results }) {
  const t = useText();
  return <dl className="grid grid-cols-2 gap-3 py-3 text-sm tabular-nums md:grid-cols-4">
    {[
      [t("到期收盘上涨", "Up at horizon"), pct(data.up_rate)],
      [t("盘中触价", "Intraday touch"), pct(data.touch_rate)],
      [t("收盘达标", "Confirmed close"), pct(data.close_rate)],
      [t("扣费后盈利", "Profitable after costs"), pct(data.win_rate)],
    ].map(([label, value]) => <div key={label}>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="mt-1 text-lg font-semibold">{value}</dd>
    </div>)}
  </dl>;
}

export function EvidenceView({ data }: { data: Evidence }) {
  const t = useText();
  const state = useStateLabel();
  const study = data.holdout[data.selected];
  const { date_weighted: daily, one_at_a_time: one } = data.audit;
  const comparison = [
    { label: t("一次一只", "One at a time"), count: one.closed, ...one },
    { label: t("每天等权", "Equal day weight"), count: daily.dates, ...daily },
    { label: t("每笔等权", "Equal event weight"), count: study.closed, ...study },
    { label: t("同日对照", "Other stocks"), count: study.closed, win_rate: study.control_win, mean_net: study.control_net },
  ];
  const experiments = { ...data.validation, ...data.capacity.validation };
  return <section aria-labelledby="evidence" className="space-y-4 text-sm">
    <div>
      <h2 id="evidence" className="text-base font-semibold">{t("同一套规则，小资金能复现吗？", "Can a small account reproduce these results?")}</h2>
      <p className="mt-1 text-muted-foreground">{data.ranges.holdout.join(" – ")} · {data.stocks.toLocaleString()} {t("只主板股，含已退市", "stocks including delistings")} · ¥5,000 · {t("10 个交易日", "10 sessions")} · +5%</p>
    </div>
    <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
      <div className="rounded-md border p-3 sm:p-4">
        <div className="grid grid-cols-[1fr_3rem_4rem_4.5rem] items-center gap-x-1 gap-y-3 text-right text-xs tabular-nums sm:grid-cols-[7rem_1fr_4rem_5rem_6rem]">
          <span className="text-left">{t("统计方式", "Method")}</span><span className="hidden sm:block" />
          <span>{t("样本", "Count")}</span><span>{t("盈利率", "Win rate")}</span><span>{t("平均净收益", "Avg. net")}</span>
          {comparison.map(row => <div key={row.label} className="contents">
            <strong className="text-left font-medium">{row.label}</strong>
            <div aria-hidden className="relative hidden h-2 bg-muted sm:block">
              <div className="h-full bg-primary" style={{ width: ((row.win_rate ?? 0) * 100) + "%" }} />
              <div className="absolute -inset-y-1 left-1/2 border-l border-foreground" />
            </div>
            <span>{row.count}</span><strong>{pct(row.win_rate)}</strong><span>{pct(row.mean_net)}</span>
          </div>)}
        </div>
        <p className="mt-4 border-t pt-3 leading-relaxed">{t(
          `按代码顺序一次选一只且不重叠，${one.total} 次中有 ${one.closed} 笔完整，${one.wins} 笔盈利。最多一天有 ${daily.largest_day} 笔，逐笔平均会放大这些日期的影响。`,
          `Taking the first code without overlaps gave ${one.wins} wins in ${one.closed} complete cases out of ${one.total}. One day contributed up to ${daily.largest_day} cases.`)}</p>
        <p className="mt-1 text-xs text-muted-foreground">{t("每天等权按信号日计数。同日对照按配对事件计数，取当天合格但未命中股票的平均。图中刻度为 50%。", "Daily counts refer to signal dates. Each control averages eligible non-signals on the same date. Marker at 50%.")}</p>
      </div>
      <div className="min-w-0">
        <h3 className="font-semibold">{t("上涨、触价和盈利分开看", "Price direction, target and profit")}</h3>
        <Rates data={study} />
        <p className="text-xs leading-relaxed text-muted-foreground">{t(
          `前 3 项看路径完整的 ${study.paths} 笔。盈利率看可配对退出的 ${study.closed} 笔，按月分块的 95% 区间为 ${study.win_ci.map(pct).join(" – ")}。历史频率不能当作未来概率。`,
          `First three rates use ${study.paths} paths. Profit rate uses ${study.closed} paired exits. Monthly block 95% interval ${study.win_ci.map(pct).join(" – ")}. Historical rates cannot predict future odds.`)}</p>
        <dl className="mt-3 divide-y text-xs tabular-nums">
          {[[t("持有到期平均净收益", "Hold to maturity"), pct(study.mean_hold)], [t("双倍成本平均净收益", "Double-cost net"), pct(study.stress_net)], [t("亏损交易平均收益", "Average losing trade"), pct(study.mean_loss)], [t("最差 5% 的分界", "5th percentile"), pct(study.p05)]].map(([key, n]) =>
            <div key={key} className="flex justify-between py-1.5"><dt>{key}</dt><dd>{n}</dd></div>)}
        </dl>
      </div>
    </div>
    <details className="border-y py-2">
      <summary className="cursor-pointer py-2 font-medium">{t("逐年结果、未完成原因与五轮筛选", "Yearly results, exclusions and five rounds")}</summary>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[32rem] whitespace-nowrap text-right text-xs tabular-nums [&_td]:p-2 [&_th]:p-2">
          <thead className="bg-muted"><tr><th>{t("年份", "Year")}</th><th>{t("完成", "Closed")}</th><th>{t("盈利率", "Win rate")}</th><th>{t("净收益", "Avg. net")}</th><th>{t("持有到期", "Hold")}</th><th>{t("5% 分位", "5th pct.")}</th></tr></thead>
          <tbody>{Object.entries(study.by_year).map(([year, r]) => <tr key={year}><td>{year}</td><td>{r.closed}</td><td>{pct(r.win_rate)}</td><td>{pct(r.mean_net)}</td><td>{pct(r.mean_hold)}</td><td>{pct(r.p05)}</td></tr>)}</tbody>
        </table>
      </div>
      <p className="my-3 text-xs leading-6">{study.total} {t("次观察", "observations")} · {Object.entries(study.states).map(([k, n]) => state(k) + " " + n).join(" / ")}</p>
      <h3 className="my-2 font-semibold">{t("2021–2023 年探索比较", "Exploratory comparisons, 2021–2023")}</h3>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[32rem] text-right text-xs tabular-nums [&_td]:p-2 [&_th]:p-2">
          <thead className="bg-muted"><tr><th className="text-left">{t("规则", "Rule")}</th><th>{t("完成", "Closed")}</th><th>{t("盈利率", "Win rate")}</th><th>{t("对照", "Control")}</th><th>{t("净收益", "Avg. net")}</th><th>{t("双倍成本", "Double cost")}</th></tr></thead>
          <tbody>{Object.entries(experiments).map(([name, r], i) => <tr key={name}>
            <td className="text-left">{name} · {[t("五日回撤", "Pullback"), t("加估值与波动", "Value & volatility"), t("回撤加深", "Deeper drop"), t("普跌选一只", "Breadth"), t("再看盈利能力", "Profitability proxy")][i]}</td>
            <td>{r.closed}</td><td>{pct(r.win_rate)}</td><td>{pct(r.control_win)}</td><td>{pct(r.mean_net)}</td><td>{pct(r.stress_net)}</td>
          </tr>)}</tbody>
        </table>
      </div>
      <p className="my-2 text-xs leading-relaxed text-muted-foreground">{t("A 至 C 按验证区间选中 C，仅 C 检查后续区间。项目此前已看过该时段，缺少全新样本外证据。D、E 是事后容量探索，样本不足。", "C was selected from A–C before the historical check. That period had already been used in this project. D and E were subsequent capacity studies with few observations.")}</p>
      {Object.keys(data.anchors).map(id => <Link key={id} className="block break-all py-2 font-mono text-xs text-primary underline" to={"/data?tab=datasets&release=" + encodeURIComponent(id)}>{id}</Link>)}
      <p className="text-xs text-muted-foreground">{t("三份冻结数据均有质量警告。链接仅在本机已登记相应发布时可打开。", "All three releases have quality warnings. Links require local registration.")}</p>
    </details>
  </section>;
}
