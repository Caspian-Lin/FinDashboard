import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { ApiError } from "@/lib/api";
import { scanCarry, type CarryPage, type CarryProgress } from "@/lib/carry-scan";
import { coverageLink } from "@/lib/opportunities";
import { studyLink } from "@/lib/single-opportunity";
import { useOpportunityReturn } from "@/lib/use-review-params";
import { formatCurrency } from "@/lib/utils";
import { useText } from "./opportunity-labels";
import { FlatOpenExample } from "./FlatOpenExample";
import { OpportunitySources } from "./OpportunitySources";
import { RankingTable } from "./SingleDecision";

type State = { kind: "idle" | "cancelled" } | { kind: "running"; progress?: CarryProgress }
  | { kind: "failed"; error: unknown } | { kind: "done"; page: CarryPage };

function ScanError({ error, asOf, origin }: { error: unknown; asOf: string; origin: ReturnType<typeof useOpportunityReturn> }) {
  const t = useText();
  const status = error instanceof ApiError ? error.status : 0;
  const detail = error instanceof ApiError ? error.detail : undefined;
  if (status === 405 || (status === 404 && !String(detail).startsWith("opportunity_"))) {
    return <>{t("当前服务未提供本地复排，冻结报告仍可查看。", "Local ranking is unavailable on this server. The frozen report is still available.")}</>;
  }
  if (status === 429) return <>{t("已有查询在运行，请稍后再试。", "Another query is running. Try again later.")}</>;
  if (detail === "opportunity_session_unavailable") return <>{t(
    "请选择有足够历史记录的交易日，也可以清除日期，使用本机最新共同交易日。",
    "Select a covered trading day with enough history or clear the date to use the latest shared session.",
  )}</>;
  if (detail === "opportunity_not_available") return <>{t(
    "仅可按已结束的交易日复排，当日数据需等到北京时间 17 时后。",
    "Use a past session or wait until 17:00 China time for today's close.",
  )}</>;
  if (error instanceof Error && error.message === "carry_data_changed") return <>{t(
    "复排日期、预算或数据发布不一致，已停止合并。请核对后重新复排。",
    "Dates, budgets or data releases differ. Check the inputs and start a fresh scan.",
  )}</>;
  if (error instanceof Error && error.message === "carry_incomplete") {
    return <>{t("扫描未覆盖全部标的或缺少完整评分，请重新复排。", "Scan or ranking incomplete. Run the scan again.")}</>;
  }
  return <>{t(
    "无法完成复排。请核对本地未复权日线、估值、交易限制和分红送转四份发布是否齐全且覆盖同一日期。",
    "Check that local unadjusted bars, valuations, execution rules and corporate actions cover a common date.",
  )} <Link state={origin} to={coverageLink("carry", undefined, asOf)} className="text-primary underline">{t("查看数据", "Local data")}</Link></>;
}

export function CarryScan({ returnDay, budget = 5000 }: { returnDay: string; budget?: number }) {
  const t = useText();
  const [params] = useSearchParams();
  const [asOf, setAsOf] = useState(() => params.get("rankDate")?.match(/^\d{4}-\d{2}-\d{2}$/)?.[0] ?? "");
  const cacheKey = ["opportunities", "carry-scan", budget, asOf];
  const origin = useOpportunityReturn(studyLink("carry", returnDay, true, budget, params, asOf), budget);
  const amount = formatCurrency(budget, 0);
  const client = useQueryClient();
  const active = useRef<AbortController | null>(null);
  const [state, setState] = useState<State>(() => {
    // Show the last manually requested result when returning from a chart. Never fetch on mount.
    const page = client.getQueryData<CarryPage>(cacheKey);
    return page ? { kind: "done", page } : { kind: "idle" };
  });
  useEffect(() => () => active.current?.abort(), []);

  async function run() {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    client.removeQueries({ queryKey: cacheKey, exact: true });
    setState({ kind: "running" });
    try {
      const page = await scanCarry(controller.signal, progress => setState({ kind: "running", progress }), budget, asOf);
      if (controller.signal.aborted) return;
      client.setQueryData(cacheKey, page);
      setState({ kind: "done", page });
    } catch (error) {
      if (!controller.signal.aborted) setState({ kind: "failed", error });
    } finally {
      if (active.current === controller) active.current = null;
    }
  }

  function cancel() {
    active.current?.abort();
    active.current = null;
    setState({ kind: "cancelled" });
  }

  function setDate(value: string) {
    if (active.current || value === asOf) return;
    setState({ kind: "idle" });
    setAsOf(value);
  }

  const page = state.kind === "done" ? state.page : null;
  const progress = state.kind === "running" ? state.progress : undefined;
  return <section className="mt-3 space-y-2 border-t pt-3 text-sm" aria-label={t("D 本地复排", "Local D ranking")}>
    <h3 className="font-medium">{t("本地数据 · 方案 D", "Local data · Study D")}</h3>
    <form className="flex flex-wrap items-center gap-2" onSubmit={event => { event.preventDefault(); void run(); }}>
      <label className="flex flex-wrap items-center gap-2">
        {t("复排日期", "Scan date")}
        <Input className="h-11 w-40 max-w-full sm:h-9" type="date" value={asOf} disabled={state.kind === "running"}
          onChange={event => setDate(event.target.value)} />
      </label>
      <Button variant="link" className="min-h-11 px-1 sm:min-h-9" type="button" disabled={state.kind === "running"}
        onClick={() => setDate(asOf ? "" : returnDay)}>
        {asOf ? t("清除日期", "Clear date") : t("带入复盘日", "Use review date")}
      </Button>
      {state.kind === "running"
        ? <Button type="button" variant="outline" className="min-h-11 sm:min-h-9" onClick={cancel}>{t("取消复排", "Cancel scan")}</Button>
        : <Button type="submit" variant="outline" className="min-h-11 sm:min-h-9">
          {asOf ? t("按指定日复排", "Rank on date") : t("用本地最新数据复排", "Rank latest local data")}
        </Button>}
    </form>
    <p className="text-xs leading-5 text-muted-foreground">{t(
      `假设空仓且有 ${amount} 元，用本地发布逐批核对，每批最多 80 只。与冻结报告分开，未验证后续走势。`,
      `Assume ¥${amount} in cash and no holdings. Scan up to 80 stocks per batch using local releases. Separate from the frozen report, with no follow-up validation.`,
    )}</p>
    {state.kind === "running" && <div className="space-y-2" role="status">
      <span>{progress ? t(
        `${progress.as_of} · 已核对 ${progress.completed} / ${progress.total} 只`,
        `${progress.as_of} · Checked ${progress.completed} of ${progress.total} stocks`,
      ) : t("正在核对本地发布与第一批股票…", "Checking local releases and the first batch…")}</span>
      <Progress aria-label={t("本地复排进度", "Local scan progress")}
        value={progress ? 100 * progress.completed / progress.total : null} />
    </div>}
    {state.kind === "failed" && <p role="alert"><ScanError error={state.error} asOf={asOf} origin={origin} /></p>}
    {state.kind === "cancelled" && <p role="status">{t(
      "已停止请求后续批次，未生成完整排名。", "Stopped requesting further batches. No complete ranking.",
    )}</p>}
    {page && <div className="max-w-3xl space-y-2 tabular-nums">
      <h4 className="font-semibold" role="status">{page.as_of} · {t(`假设空仓 ¥${amount}`, `Assume ¥${amount} cash`)}</h4>
      <p className="text-xs leading-5">{t(
        `核对 ${page.total} 只 · 数据距今 ${page.age_days} 天`,
        `Checked ${page.total} stocks · Data age ${page.age_days} days`,
      )}{page.quality?.includes("warnings") && " · " + t("发布含质量警告", "Data quality warnings")}</p>
      <FlatOpenExample example={page.ranking.reference} first={page.ranking.top[0]?.symbol} budget={budget} />
      {page.ranking.top.length ? <RankingTable
        ranking={{ day: page.as_of, pool: page.ranking.matched, top: page.ranking.top, prior: page.ranking.prior }}
        factors={page.ranking.factors} origin={origin} />
        : <p>{t("当日没有足够候选可供排名。", "Not enough candidates to rank on this date.")}</p>}
      <OpportunitySources origin={origin} releases={page.releases} checksums={page.checksums} />
    </div>}
  </section>;
}
