import { DataLink as Link } from "@/components/data/DataLink";
import { Button } from "@/components/ui/button";
import { useT } from "@/i18n";
import { CATALOG_DATASET_LABELS, type CatalogRelease } from "@/lib/data-catalog";
import { clearReleaseView, dataHref, dataOrigin, opportunityWindow } from "@/lib/data-links";
import type { DataTabProps } from "./DataBase";

type Props = Pick<DataTabProps, "params" | "entries" | "entriesLoading" | "entriesError" | "reload"> & {
  onDataset: (dataset: string) => void;
};

// These are checks on a single catalog header. The server selects the actual combination.
function ReleaseHint({ release, dataset, day, historyYear }: {
  release: CatalogRelease; dataset: string; day: string; historyYear: number | null;
}) {
  const { tl } = useT();
  const mixed = dataset === "corporate_actions" && release.source === "mixed";
  const issues = [];
  if (release.source !== "tushare" && !mixed) issues.push(tl({ zh: "来源不符", en: "Wrong source" }));
  if (release.adjustment !== "none") issues.push(tl({ zh: "复权口径不符", en: "Wrong adjustment" }));
  if (!["passed", "warnings"].includes(release.quality_status)) issues.push(tl({ zh: "质量未通过", en: "Quality not passed" }));
  if (release.quality_status === "warnings") issues.push(tl({ zh: "有质量警告", en: "Quality warnings" }));
  if (day && (day < release.start_date || day > release.end_date)) {
    issues.push(tl({ zh: "不含观察日", en: "Date outside window" }));
  } else if (historyYear && release.start_date > `${String(historyYear).padStart(4, "0")}-01-31`) {
    issues.push(tl({ zh: "历史起点过晚", en: "Starts too late" }));
  }
  return (
    <div className="flex min-w-0 flex-wrap gap-x-3 gap-y-1 text-xs">
      <span className="tabular-nums text-muted-foreground">
        {release.start_date} – {release.end_date} · {release.source} · {release.adjustment}
      </span>
      {issues.length > 0 && <span className="font-medium text-warning">{issues.join(" · ")}</span>}
    </div>
  );
}

export function OpportunityInputs({ params, entries, entriesLoading, entriesError, reload, onDataset }: Props) {
  const { tl } = useT();
  const scope = opportunityWindow(params);
  if (!scope) return null;
  const { mode, day, historyYear } = scope;
  const carry = mode === "carry";
  const categories = ["bars", "daily_metrics", "equity_execution_daily"];
  if (carry) categories.push("corporate_actions");
  const origin = dataOrigin(params);
  const sync = dataHref({ ...origin, tab: "sync", view: "instruments" });
  function clockSearch(release: string) {
    const next = clearReleaseView(params);
    next.set("release", release);
    next.set("releaseQ", "000300.SH");
    return { search: next.toString() };
  }
  return (
    <section className="space-y-3 border-y py-4 text-sm" aria-labelledby="opportunity-inputs-title">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h2 id="opportunity-inputs-title" tabIndex={-1} className="text-base font-semibold">
          {carry
            ? tl({ zh: "方案 D 复排所需的 4 份发布", en: "Four releases for ranking with D" })
            : tl({ zh: "规则 C 筛选所需的 3 份发布", en: "Three releases for screening with C" })}
        </h2>
        <button type="button" className="min-h-10 break-all text-left text-xs tabular-nums text-primary underline" onClick={() => {
          document.querySelector<HTMLInputElement>('#symbol-lookup input[name="symbol"]')?.focus();
        }}>
          {origin.lookup || tl({ zh: "按标的查发布", en: "Search by symbol" })} ·{" "}
          {day ? tl({ zh: `观察日 ${day}`, en: `Observation date ${day}` })
            : tl({ zh: "按所选发布的共同交易日核对", en: "Check a common trading date" })}
        </button>
      </div>
      <div className="space-y-1 leading-6">
        <p>{tl({
          zh: "行情、每日指标和执行约束都要用 Tushare 日频原价（none）。股票和沪深 300（000300.SH）须在同一份行情发布中。观察日须为交易日，当天数据在北京时间 17 时后可查。",
          en: "Use unadjusted daily Tushare bars, metrics and execution constraints. The stock and CSI 300 (000300.SH) must share the same bars release. Choose a trading day after its 17:00 Shanghai cutoff.",
        })}</p>
        {carry ? <p>{tl({
          zh: `另需 Tushare 或 mixed 的日频公司行动（none）。核对${historyYear ? `${historyYear}–${historyYear + 2} 年` : "前三个完整年度"}的现金分红和年末股息率，以及截至观察日连续 121 个可交易日的行情。`,
          en: `Also check daily corporate actions (Tushare or mixed, none), cash dividends and year-end yields for ${historyYear ? `${historyYear}–${historyYear + 2}` : "the three previous calendar years"}, and 121 consecutive tradable sessions through the observation date.`,
        })}</p> : <p>{tl({
          zh: "三份发布的共同区间至少要有 21 个交易日，含观察日。只查当天无法核实连续性。",
          en: "The three releases must overlap for at least 21 trading sessions including the observation date. One day alone cannot establish continuity.",
        })}</p>}
      </div>
      <p className="text-xs leading-5 text-muted-foreground">{tl({
        zh: "以下是目录摘要。点击数据集核对其他版本、标的和缺口，实际使用哪份发布以复盘结果为准。",
        en: "These are catalog summaries. Select a dataset to check other versions, symbols and gaps. The review determines which releases were used.",
      })}</p>
      {entriesError && <p role="alert" className="text-sm">
        {tl({ zh: "目录摘要读取失败，仍可按标的查询。", en: "Summary unavailable. You can still search by symbol." })}{" "}
        <button type="button" className="text-primary underline" onClick={reload}>{tl({ zh: "重试目录", en: "Retry catalog" })}</button>
      </p>}
      <ul className="divide-y">
        {categories.map((key) => {
          const release = entries.find((item) => item.key === key)?.release;
          return (
            <li key={key} className="grid items-center gap-x-3 py-1 sm:grid-cols-[minmax(10rem,1fr)_minmax(0,2fr)_auto]">
              <button type="button" className="min-h-10 text-left font-medium text-primary underline underline-offset-4"
                onClick={() => onDataset(key)}>{tl(CATALOG_DATASET_LABELS[key])}</button>
              {release ? <ReleaseHint release={release} dataset={key} day={day} historyYear={historyYear} />
                : !entriesLoading && !entriesError && <span className="text-xs text-muted-foreground">
                  {tl({ zh: "目录暂无发布摘要", en: "No release summary" })}
                </span>}
              {key === "bars" && release && <Link className="inline-flex min-h-10 items-center text-xs text-primary underline"
                to={clockSearch(release.release_id)}>
                {tl({ zh: "在此发布查 000300.SH", en: "Check 000300.SH here" })}
              </Link>}
            </li>
          );
        })}
      </ul>
      <p className="text-xs leading-5 text-muted-foreground">{tl({
        zh: "通用补数支持个股原价和全市场每日指标。含指数的行情主发布和执行输入需另行准备，可从已有的冻结 ZIP 包导入。",
        en: "Backfill supports raw stock prices and market-wide daily metrics. Import existing frozen ZIP bundles for bars with the index, execution constraints or corporate actions.",
      })}</p>
      <div className="flex flex-wrap gap-2">
        <Button asChild variant="outline" size="sm" className="min-h-10">
          <Link to={sync + "#release-bundles"}>{tl({ zh: "核对并导入发布包", en: "Check and import bundles" })}</Link>
        </Button>
        <Button asChild variant="outline" size="sm" className="min-h-10">
          <Link to={sync}>{tl({ zh: "查看部分补数选项", en: "Review partial backfill" })}</Link>
        </Button>
      </div>
    </section>
  );
}
