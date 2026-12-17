import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ErrorState, LoadingState } from "@/components/ui/states";
import { EvidenceFields } from "@/components/research/StrategyExplanation";
import { ResearchTimestamp } from "@/components/research/ResearchTimestamp";
import { STAGES, workspaceApi, type DecisionItem, type RunDay } from "@/lib/research-workspace";
import { formatCurrency, formatPercent } from "@/lib/utils";
import { useT, type Language } from "@/i18n";

const STAGES_EN: Record<string, string> = {
  universe: "Candidates",
  features: "Factors",
  signals: "Signals and rules",
  targets_before_constraints: "Initial targets",
  constraints: "Constraints",
  targets_after_constraints: "Constrained targets",
  risk_exits: "Risk exits",
  targets_after_risk: "Final targets",
  rebalance_plan: "Rebalancing",
  orders: "Orders and rejections",
  fills: "Fills",
  ledger: "Positions after execution",
};
const STATUS_ZH: Record<string, string> = {
  created: "已创建", open_long: "买入", close_long: "卖出", buy: "买入", sell: "卖出",
  rejected: "已拒绝", partially_filled: "部分成交", filled: "已成交",
  cancelled: "已取消", expired: "已过期", neutral: "中性",
};
const PAGE_SIZE = 10;

function summary(row: DecisionItem, lang: Language) {
  const item = row.item ?? {};
  const zh = lang === "zh";
  const describe = (code: unknown) => zh ? (STATUS_ZH[String(code)] ?? code) : code;
  const parts: unknown[] = [
    describe(item.action ?? item.side), describe(item.status),
    item.included == null ? null : item.included ? (zh ? "入选" : "Included") : (zh ? "排除" : "Excluded"),
    item.quantity == null ? null : (zh ? "数量 " : "Qty ") + item.quantity,
    item.price == null ? null : (zh ? "成交价 " : "Price ") + item.price,
    item.rationale ? null : item.rule_id, item.feature_id, item.value,
    item.score == null ? null : (zh ? "得分 " : "Score ") + item.score,
    item.weight == null ? null : (zh ? "权重 " : "Weight ") + formatPercent(String(item.weight)),
    item.delta_quantity == null ? null : (zh ? "数量变化 " : "Change ") + item.delta_quantity,
    item.market_value == null ? null : (zh ? "市值 " : "Value ") + formatCurrency(Number(item.market_value)),
    item.constraint, item.rule_type,
    item.passed == null ? null : item.passed ? (zh ? "通过" : "Passed") : (zh ? "未通过" : "Failed"),
    item.triggered == null ? null : item.triggered ? (zh ? "已触发" : "Triggered") : (zh ? "未触发" : "Inactive"),
    item.reject_reason ?? item.reason ?? item.rationale ?? item.reasons,
  ];
  return parts.filter((value) => value != null && String(value)).join(" · ");
}

function RowSummary({ row }: { row: DecisionItem }) {
  const { lang } = useT();
  const status = row.item?.status;
  const tone = status === "rejected" || status === "expired"
    ? "text-destructive" : status === "partially_filled" ? "text-warning" : "text-foreground";
  return (
    <span className={tone}>
      {summary(row, lang)}
      {typeof row.item?.filled_at === "string" && <> · <ResearchTimestamp value={row.item.filled_at} /></>}
    </span>
  );
}

function Ledger({ day }: { day: RunDay }) {
  const { tl } = useT();
  const ledger = day.ledger;
  if (day.ledger_available === null) return (
    <p className="text-sm text-muted-foreground">
      {tl({ zh: "无法从决策记录定位日期，请选择观察日查询账本。", en: "Select a date to inspect the ledger. No dated decisions are available." })}
    </p>
  );
  if (!ledger) return (
    <p className="text-sm text-muted-foreground">
      {day.ledger_available
        ? tl({ zh: "观察日没有估值记录。下方按最近决策展示。", en: "No valuation on this date. The last decision is shown below." })
        : tl({ zh: "本次运行未归档每日账本。", en: "No daily ledger was archived for this run." })}
    </p>
  );
  const items = [
    [tl({ zh: "当日权益", en: "Equity" }), ledger.equity],
    [tl({ zh: "现金", en: "Cash" }), ledger.cash],
    [tl({ zh: "公司行动应收", en: "Corporate action receivable" }), ledger.corporate_action_receivable],
  ];
  return (
    <>
      <dl className="grid grid-cols-2 gap-3 rounded-md bg-muted/50 p-3 sm:grid-cols-3">
        {items.map(([label, value]) => (
          <div key={label} className="min-w-0">
            <dt className="text-xs text-muted-foreground">{label}</dt>
            <dd className="break-all text-sm font-semibold tabular-nums">
              {value == null ? "—" : formatCurrency(Number(value))}
            </dd>
          </div>
        ))}
      </dl>
      {!!ledger.corporate_action_events?.length && (
        <details className="text-sm">
          <summary className="cursor-pointer">
            {tl({ zh: "公司行动", en: "Corporate actions" })} · {ledger.corporate_action_events.length}
          </summary>
          <EvidenceFields value={ledger.corporate_action_events} />
        </details>
      )}
    </>
  );
}

function SymbolEvidence({ runId, decision, symbol, close }: {
  runId: string; decision: NonNullable<RunDay["decision"]>; symbol: string; close: () => void;
}) {
  const { tl, lang } = useT();
  const [offset, setOffset] = useState(0);
  const section = useRef<HTMLElement>(null);
  useEffect(() => { section.current?.scrollIntoView?.({ block: "start" }); }, [symbol, offset]);
  const evidence = useQuery({
    queryKey: ["run-symbol", runId, decision.decision_id, symbol, offset],
    queryFn: ({ signal }) => workspaceApi.decisions(runId, {
      decision_id: decision.decision_id, symbol, limit: "40", offset: String(offset),
    }, signal),
    staleTime: 60_000,
  });
  const rows = evidence.data?.items ?? [];
  const to = "/research/symbol?" + new URLSearchParams({ run: runId, date: decision.business_date, symbol });
  return (
    <section ref={section} className="scroll-mt-4 space-y-3 rounded-lg border border-primary/30 p-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="break-all font-semibold">
          {symbol} · {tl({ zh: "决策依据与执行", en: "Decision evidence" })}
          <span className="ml-2 text-xs font-normal text-muted-foreground">{decision.business_date}</span>
        </h4>
        <div className="flex items-center gap-2">
          <Button size="sm" asChild><Link to={to}>{tl({ zh: "查看行情与财务", en: "Price and fundamentals" })}</Link></Button>
          <Button size="icon" variant="ghost" onClick={close} aria-label={tl({ zh: "收起标的证据", en: "Close evidence" })}><X /></Button>
        </div>
      </div>
      {evidence.isLoading ? <LoadingState rows={2} /> : evidence.isError ? (
        <ErrorState message={String(evidence.error)} onRetry={() => void evidence.refetch()} />
      ) : (
        <>
          {!rows.some((r) => r.item?.symbol === symbol) && (
            <p>{tl({ zh: "本页没有该标的的独立记录。组合约束不能证明该标的已成交。", en: "No symbol record on this page. Portfolio constraints do not confirm a fill." })}</p>
          )}
          <ol className="divide-y">
            {rows.map((row, index) => (
              <li key={index} className="py-2">
                <details>
                  <summary className="cursor-pointer break-words [overflow-wrap:anywhere]">
                    <span className="mr-2 font-medium">{(lang === "zh" ? STAGES : STAGES_EN)[row.stage ?? ""] ?? row.stage}</span>
                    {row.item?.evidence_missing
                      ? <span className="mr-2">{tl({ zh: "证据过大，内容已省略", en: "Oversized evidence omitted" })}</span>
                      : row.item?.symbol == null && <span className="mr-2">{tl({ zh: "组合级", en: "Portfolio" })}</span>}
                    <RowSummary row={row} />
                  </summary>
                  <div className="mt-2 rounded bg-muted/40 p-3">
                    <EvidenceFields value={row.item} />
                    <p className="mt-2 break-all font-mono text-xs text-muted-foreground">Trace {row.trace_id} · SHA-256 {row.checksum}</p>
                  </div>
                </details>
              </li>
            ))}
          </ol>
          {(offset > 0 || evidence.data?.has_more) && (
            <div className="flex gap-2">
              <Button size="sm" variant="outline" disabled={!offset} onClick={() => setOffset(offset - 40)}>
                {tl({ zh: "上一页证据", en: "Previous evidence" })}
              </Button>
              <Button size="sm" variant="outline" disabled={!evidence.data?.has_more} onClick={() => setOffset(offset + 40)}>
                {tl({ zh: "下一页证据", en: "Next evidence" })}
              </Button>
            </div>
          )}
        </>
      )}
    </section>
  );
}

export interface ReviewNavigation {
  runId: string;
  date: string;
  pickDay: (date: string) => void;
}

export function RunDayReview({ runId, date, pickDay, worstDay }: ReviewNavigation & { worstDay?: string }) {
  const { lang, tl } = useT();
  const [params, setParams] = useSearchParams();
  const stage = params.get("stage") || "orders";
  const symbol = params.get("symbol");
  const start = Number(params.get("offset"));
  const offset = Number.isInteger(start) && start >= 0 && start <= 100000 ? start : 0;
  const labels = lang === "zh" ? STAGES : STAGES_EN;
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (date && !symbol) root.current?.scrollIntoView?.({ block: "start" });
  }, [date, symbol]);
  const query = useQuery({
    queryKey: ["run-day", runId, date, stage, offset],
    queryFn: ({ signal }) => workspaceApi.day(runId, {
      ...(date && { trade_date: date }), stage, offset: String(offset), limit: String(PAGE_SIZE),
    }, signal),
    staleTime: 60_000,
    retry: false,
  });
  const day = query.data;
  const decision = day?.decision;
  const page = day?.projection;
  function navigate(changes: Record<string, string | null>) {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    setParams(next, { replace: true });
  }
  return (
    <Card ref={root} id="run-day" className="min-w-0 scroll-mt-3">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="text-base">{tl({ zh: "按日复盘", en: "Daily review" })}</CardTitle>
          <Button asChild size="sm" variant="outline">
            <Link to={"/research/strategy-explanation?run=" + encodeURIComponent(runId)}>
              {tl({ zh: "查看策略说明书", en: "See strategy rules" })}
            </Link>
          </Button>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex flex-wrap items-center gap-2 text-sm">
            {tl({ zh: "观察日", en: "Observation date" })}
            <Input type="date" className="w-auto max-w-full" value={date || day?.trade_date || ""}
              onChange={(e) => pickDay(e.target.value)} />
          </label>
          {worstDay && (
            <Button variant="outline" size="sm" onClick={() => pickDay(worstDay)}>
              {tl({ zh: "最大回撤日", en: "Worst drawdown" })}
            </Button>
          )}
          <Button variant="ghost" size="sm" onClick={() => pickDay("")}>
            {tl({ zh: "最后一次决策", en: "Last decision" })}
          </Button>
        </div>
      </CardHeader>
      <CardContent className="min-w-0 space-y-4">
        {query.isLoading && <LoadingState rows={4} />}
        {query.isError && (
          <>
            <ErrorState message={String(query.error)} onRetry={() => void query.refetch()} />
            <Button size="sm" variant="outline" onClick={() => navigate({ date: null, stage: null, symbol: null, offset: null })}>
              {tl({ zh: "重置日期和阶段", en: "Reset date and stage" })}
            </Button>
          </>
        )}
        {day && (
          <>
            <Ledger day={day} />
            <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-4">
              <h4 className="text-sm font-medium">
                {decision ? (
                  <>{day.on_decision_date ? tl({ zh: "当日决策", en: "Decision" }) : tl({ zh: "最近一次决策", en: "Latest decision as of this date" })} · {decision.business_date}</>
                ) : tl({ zh: "截至观察日没有决策记录", en: "No decision recorded by this date" })}
              </h4>
              <div className="flex flex-wrap gap-1">
                <Button variant="ghost" size="sm" disabled={!day.previous_date} onClick={() => pickDay(day.previous_date!)}>
                  <ChevronLeft />{tl({ zh: "上次决策", en: "Previous" })}
                </Button>
                <Button variant="ghost" size="sm" disabled={!day.next_date} onClick={() => pickDay(day.next_date!)}>
                  {tl({ zh: "下次决策", en: "Next" })}<ChevronRight />
                </Button>
              </div>
            </div>
            {decision && (
              <>
                <p className="text-xs leading-5 text-muted-foreground">
                  {decision.decision_at && <><ResearchTimestamp value={decision.decision_at} /> · </>}
                  {tl({
                    zh: "下面是这次决策及后续执行。成交可能晚于观察日，请以成交时间为准。选择标的查看依据。",
                    en: "This decision includes later execution. Check actual fill timestamps. Select a symbol for evidence.",
                  })}
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  <select className="h-9 max-w-full rounded-md border bg-background px-2 text-sm"
                    aria-label={tl({ zh: "执行阶段", en: "Execution stage" })} value={stage}
                    onChange={(e) => navigate({ stage: e.target.value, offset: null, symbol: null })}>
                    {Object.entries(labels).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
                  </select>
                  <form className="flex min-w-0 flex-wrap items-center gap-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      const code = String(new FormData(e.currentTarget).get("symbol") ?? "").trim().toUpperCase();
                      if (code) navigate({ symbol: code });
                    }}>
                    <Input key={symbol} aria-label={tl({ zh: "标的代码", en: "Symbol" })} required maxLength={32}
                      className="h-9 w-36" name="symbol" defaultValue={symbol ?? ""} placeholder="000001.SZ" />
                    <Button variant="outline" size="sm">{tl({ zh: "查决策依据", en: "Find evidence" })}</Button>
                  </form>
                </div>
                {symbol && (
                  <SymbolEvidence key={[runId, decision.decision_id, symbol].join("|")}
                    runId={runId} decision={decision} symbol={symbol} close={() => navigate({ symbol: null })} />
                )}
                {!day.stage_recorded ? (
                  <p className="text-sm text-muted-foreground">{tl({ zh: "这个阶段没有可用归档，无法据此判断是否成交。", en: "This stage was not archived. Fill status is unknown." })}</p>
                ) : !page?.total ? (
                  <p className="text-sm text-muted-foreground">
                    {stage === "fills"
                      ? tl({ zh: "成交归档为空，这次决策没有研究成交。可切到订单查看拒单原因。", en: "No fills for this decision. Check orders for rejection reasons." })
                      : tl({ zh: "这个阶段已归档，共 0 条记录。", en: "This stage was archived with no rows." })}
                  </p>
                ) : (
                  <>
                    <ul className="divide-y border-y">
                      {page.items.map((row, index) => {
                        const code = row.item?.symbol;
                        return (
                          <li key={index}>
                            {typeof code === "string" && code ? (
                              <button type="button" onClick={() => navigate({ symbol: code })} aria-pressed={symbol === code}
                                className="grid w-full min-w-0 gap-1 rounded-sm px-2 py-3 text-left text-sm hover:bg-muted aria-pressed:bg-muted sm:grid-cols-[8rem_1fr]">
                                <span className="break-all font-mono font-medium text-primary underline underline-offset-2">{code}</span>
                                <span className="min-w-0 [overflow-wrap:anywhere]"><RowSummary row={row} /></span>
                              </button>
                            ) : <div className="py-2 text-sm"><EvidenceFields value={row.item} /></div>}
                          </li>
                        );
                      })}
                    </ul>
                    <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
                      <span className="tabular-nums">{Math.min(offset + 1, page.total)}–{Math.min(offset + page.limit, page.total)} / {page.total}</span>
                      <div className="flex gap-2">
                        <Button size="sm" variant="outline" disabled={!offset}
                          onClick={() => navigate({ offset: String(Math.max(0, offset - page.limit)), symbol: null })}>
                          {tl({ zh: "上一页", en: "Previous page" })}
                        </Button>
                        <Button size="sm" variant="outline" disabled={page.next_offset == null || page.next_offset > 100000}
                          onClick={() => navigate({ offset: String(page.next_offset), symbol: null })}>
                          {tl({ zh: "下一页", en: "Next page" })}
                        </Button>
                      </div>
                    </div>
                    {page.next_offset != null && page.next_offset > 100000 && (
                      <p className="text-sm text-muted-foreground">{tl({ zh: "已达分页上限，输入标的代码可继续核对。", en: "Page limit reached. Search for a symbol to continue." })}</p>
                    )}
                  </>
                )}
              </>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}
