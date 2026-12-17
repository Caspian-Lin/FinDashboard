import { Link } from "react-router-dom";
import { ArrowUpRight } from "lucide-react";
import { useT } from "@/i18n";
import { sampleUrl, shanghaiTime, type Observation, type SourceKind, type SymbolReviewData } from "@/lib/symbol-review";

type Field = [key: string, zh: string, en: string, unit?: "ratio" | "shares" | "market"];
const DAILY: Field[] = [
  ["pe_ttm", "滚动市盈率", "P/E (TTM)"], ["pb", "市净率", "P/B"],
  ["pe", "市盈率", "P/E"], ["ps_ttm", "滚动市销率", "P/S (TTM)"],
  ["turnover_rate", "换手率", "Turnover", "ratio"], ["volume_ratio", "量比", "Volume ratio"],
  ["total_market_cap", "总市值", "Market cap", "market"], ["circulating_market_cap", "流通市值", "Float cap", "market"],
  ["total_shares", "总股本", "Shares", "shares"], ["float_shares", "流通股本", "Float", "shares"],
  ["dividend_yield_ttm", "滚动股息率", "Yield (TTM)", "ratio"], ["close", "指标收盘价", "Metrics close"],
];
const REPORT: Field[] = [
  ["return_on_equity", "净资产收益率", "ROE", "ratio"], ["net_profit_yoy", "净利同比", "Profit YoY", "ratio"],
  ["revenue_yoy", "营收同比", "Revenue YoY", "ratio"], ["debt_to_assets", "资产负债率", "Debt / assets", "ratio"],
  ["eps", "每股收益（元）", "EPS (CNY)"], ["book_value_per_share", "每股净资产（元）", "BVPS (CNY)"],
  ["operating_cash_flow_per_share", "每股经营现金流（元）", "Cash flow / share (CNY)"],
  ["gross_profit_margin", "毛利率", "Gross margin", "ratio"],
];

function Metric({ row, field: [key, zh, en, unit] }: { row: Observation; field: Field }) {
  const { tl, lang } = useT();
  const value = row[key];
  let display = "—";
  if (typeof value === "number") {
    if (unit === "ratio") display = (100 * value).toFixed(2) + "%";
    else if (unit === "shares" || unit === "market") {
      display = lang === "zh"
        ? (value / 1e8).toFixed(2) + (unit === "shares" ? " 亿股" : " 亿元")
        : (value / 1e6).toFixed(2) + (unit === "shares" ? " M" : " M CNY");
    } else display = value.toLocaleString("en-US", { maximumFractionDigits: 3 });
  }
  return (
    <div className="min-w-0">
      <dt className="text-xs text-muted-foreground">{tl({ zh, en })}</dt>
      <dd className="mt-0.5 break-words text-sm font-semibold tabular-nums" title={value == null ? key : `${key} · ${value}`}>{display}</dd>
    </div>
  );
}

export function SourceLink({ data, kind }: { data: SymbolReviewData; kind: SourceKind }) {
  const { tl } = useT();
  const source = data.sources[kind];
  if (!source) return null;
  return (
    <Link className="inline-flex min-h-8 items-center gap-1 text-xs text-primary hover:underline"
      to={sampleUrl(source.release_id, data)}>
      {tl({ zh: "来源与样例", en: "Source & sample" })}<ArrowUpRight aria-hidden className="size-3.5" />
    </Link>
  );
}

export function Gap({ data, kind }: { data: SymbolReviewData; kind: SourceKind }) {
  const { tl } = useT();
  const gap = data.warnings.find((warning) => warning.kind === kind);
  return <p className="text-sm text-muted-foreground">
    {tl({ zh: gap?.message ?? "无可见记录。", en: `No data available (${gap?.code ?? kind}).` })}
  </p>;
}

export function SymbolFundamentals({ data }: { data: SymbolReviewData }) {
  const { tl } = useT();
  const metric = data.daily_metrics[0];
  const report = data.financial_indicators[0];
  const lastDate = data.bars.at(-1)?.date;
  return (
    <aside className="grid min-w-0 content-start gap-4 md:grid-cols-2 xl:grid-cols-1">
      <section className="min-w-0 space-y-3 rounded-lg border bg-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-x-2">
          <h2 className="font-semibold">{tl({ zh: "估值与交易", en: "Valuation & trading" })}</h2>
          <SourceLink data={data} kind="daily_metrics" />
        </div>
        {metric ? (
          <>
            <p className="text-xs text-muted-foreground">
              {metric.trade_date} · {tl({ zh: "可见于", en: "Visible" })} {shanghaiTime(metric.available_at)}
            </p>
            {metric.trade_date !== lastDate && (
              <p className="text-xs text-warning">{tl({ zh: "指标日期与最后一根日线不同。", en: "Metrics and latest bar dates differ." })}</p>
            )}
            <dl className="grid grid-cols-2 gap-x-3 gap-y-3">
              {DAILY.map((field) => <Metric key={field[0]} row={metric} field={field} />)}
            </dl>
            <details>
              <summary className="cursor-pointer text-sm text-primary">{tl({ zh: "这些数字怎么看？", en: "How to read these figures" })}</summary>
              <p className="mt-2 text-xs leading-5 text-muted-foreground">{tl({
                zh: "滚动市盈率比较价格与过去四季盈利，市净率比较价格与每股净资产。换手率反映流通股的交易活跃度。总市值按全部股本计算，流通市值只计算流通部分。",
                en: "Trailing P/E compares price to four quarters of earnings. P/B compares price to book value per share. Turnover measures trading activity in the float. Market cap uses all shares and float cap only the circulating portion.",
              })}</p>
            </details>
          </>
        ) : <Gap data={data} kind="daily_metrics" />}
      </section>
      <section className="min-w-0 space-y-3 rounded-lg border bg-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-x-2">
          <h2 className="font-semibold">{tl({ zh: "已披露财报", en: "Disclosed financials" })}</h2>
          <SourceLink data={data} kind="financial_indicators" />
        </div>
        {report ? (
          <>
            <p className="text-xs leading-5 text-muted-foreground">
              {tl({ zh: "报告期", en: "Period" })} {report.report_period} · {tl({ zh: "公告", en: "Announced" })} {report.announcement_date}
              <br />{tl({ zh: "可见于", en: "Visible" })} {shanghaiTime(report.available_at)}
            </p>
            <dl className="grid grid-cols-2 gap-x-3 gap-y-3">
              {REPORT.map((field) => <Metric key={field[0]} row={report} field={field} />)}
            </dl>
            {data.financial_indicators.length > 1 && (
              <details>
                <summary className="cursor-pointer text-sm text-primary">{tl({ zh: "对比近期报告", en: "Compare recent filings" })}</summary>
                <div className="mt-2 overflow-x-auto">
                  <table className="w-full whitespace-nowrap text-left text-xs tabular-nums">
                    <thead><tr><th>{tl({ zh: "报告期", en: "Period" })}</th><th>ROE</th><th>{tl({ zh: "净利同比", en: "Profit YoY" })}</th></tr></thead>
                    <tbody>{data.financial_indicators.map((item) => <tr key={String(item.report_period)} className="border-t">
                      <td className="py-2">{item.report_period}</td>
                      {["return_on_equity", "net_profit_yoy"].map((key) => <td key={key}>{typeof item[key] === "number" ? (item[key] * 100).toFixed(2) + "%" : "—"}</td>)}
                    </tr>)}</tbody>
                  </table>
                </div>
              </details>
            )}
          </>
        ) : <Gap data={data} kind="financial_indicators" />}
      </section>
    </aside>
  );
}
