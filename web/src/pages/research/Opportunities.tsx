import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PageContainer } from "@/components/ui/page-container";
import { PageHeader } from "@/components/ui/page-header";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ApiError } from "@/lib/api";
import { capitalLevels, openingCapital } from "@/lib/single-opportunity";
import { useOpportunityReturn } from "@/lib/use-review-params";
import { completedRanking, coverageLink, matchesTarget, parseStocks, pct, price, requestFrom, review, targetPrice, type Evidence, type Observation, type Observations, type Study } from "@/lib/opportunities";
import { EvidenceView, Rates } from "./OpportunityEvidence";
import { ObservedProgress, PairingNote } from "./ObservedProgress";
import { OpportunityBudgets } from "./OpportunityBudgets";
import { OpportunitySources } from "./OpportunitySources";
import { TargetCalculator } from "./TargetCalculator";
import { PairedReturns, TargetHistory } from "./TargetHistory";
import { SingleOpportunity } from "./SingleOpportunity";
import { RankingTable } from "./SingleDecision";
import { useStateLabel, useText } from "./opportunity-labels";

function validBudget(value: unknown) {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 1 && value <= 500000 ? value : undefined;
}

function StockRow({ item, plan, drill }: { item: Observation; plan: Observations; drill?: () => void }) {
  const t = useText();
  const origin = useOpportunityReturn(plan.link, plan.plan.budget);
  const label = useStateLabel();
  const reasons: Record<string, string> = {
    history: t("缺少连续行情或资格不符", "History or eligibility"),
    budget: t("不足一手", "Below one lot"),
    price: t("股价不足 3 元", "Price below ¥3"),
    pe: "PE TTM", pb: "PB", turnover: t("换手", "Turnover"), return: t("五日跌幅", "5-day drop"),
    risk: t("波动", "Volatility"), overlap: t("与上次观察重叠", "Overlapping signal"),
  };
  const { history, examples } = item;
  const preview = item.flat_open && item.price != null && matchesTarget(item.flat_open, {
    mode: "target", cost_model: "screen", entry_cents: Math.round(item.price * 100),
    target: plan.plan.target, budget: plan.plan.budget,
  }) ? item.flat_open : undefined;
  const netReview = item.target_review?.target === plan.plan.target && item.target_review.basis === "signal_day" &&
    item.target_review.all.end === plan.as_of ? item.target_review : undefined;
  const asOf = (day: string) => "/research/symbol?" + new URLSearchParams({ symbol: item.symbol, date: day, release: plan.releases[0] });
  return <article className="space-y-2 border-t py-4 text-sm tabular-nums">
    <header className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
      <Link to={item.link} state={origin}
        className="inline-flex min-h-9 items-center gap-2 font-semibold text-primary underline underline-offset-4">
        {item.name} {item.symbol} · {t("日线与财务", "Chart & fundamentals")}
      </Link>
      <span>{item.follow ? t("原观察日符合条件", "Matched on the original date")
        : item.matched ? t("符合观察条件，等待下一开盘", "Matches criteria, awaiting next open")
        : t("未通过 · ", "Excluded · ") + item.blocked_by.map(k => reasons[k] ?? k).join(" / ")}</span>
    </header>
    <p className="text-xs leading-6 text-muted-foreground">
      {t("收盘", "Close")} ¥{price(item.price)} · {t("一手含费约", "Lot incl. fees")} ¥{price(item.one_lot)} ·
      {t("五日", "5 sessions")} {pct(item.ret5)} · {t("20 日波动", "Volatility")} {pct(item.risk)} ·
      PE TTM {price(item.pe)} · PB {price(item.pb)} · {t("换手", "Turnover")} {pct(item.turnover)}
    </p>
    {item.matched && !item.follow && item.price != null && <>
      <p>{t("若下一开盘价等于本日收盘，试算目标价", "If next open equals the close, hypothetical target")} ¥{price(targetPrice(item.price, plan.plan.target))}
        {preview?.status === "illustration" && <>
          {" · "}{t("按此卖出净收益", "Net on invested if sold there")} {pct(preview.nominal.net)}
          {" · "}<strong>{t("实际投入净赚 ", "For a net gain on invested of ")}{plan.plan.target}%{t(" 至少需卖到", ", minimum sale")} ¥{price(preview.net_target.price)}</strong>
          {" · "}{t("全部本金同样达标需", "For the same return on total cash")} ¥{price(preview.budget_target.price)}
        </>}
        {" · "}{t("实际按次日参考价重算", "Recalculate at the next open")}</p>
    </>}
    {!drill && !item.follow && item.price != null && item.price > 0 &&
      <TargetCalculator close={item.price} budget={plan.plan.budget} target={plan.plan.target} costModel="screen" preview={preview} />}
    {item.follow && <div className="space-y-1 bg-muted p-3 text-xs leading-relaxed">
      <strong>{t("查看后续", "Follow-up through")} {plan.follow_until} · {t("到期配对", "Hold comparison")} · {label(item.follow.status)}</strong>
      <p>{t("参考开盘", "Entry")} {price(item.follow.entry)}
        {!!item.follow.shares && <> × {item.follow.shares} {t("股", "shares")}</>} · {t("目标价", "Target")} {price(item.follow.target)}
        {!item.follow.observed && <> · {t("触价", "Touch")} {item.follow.touch ?? "—"} · {t("收盘确认", "Confirmation")} {item.follow.confirmation ?? "—"}</>}</p>
      {item.follow.observed && <ObservedProgress data={item.follow.observed} cutoff={plan.follow_until} paired={item.follow.status} />}
      {item.follow.status === "closed" && <p>{t("退出日", "Exited")} {item.follow.exit_day ?? "—"}
        {" · "}{t("扣费后净收益目标", "Net target")} {plan.plan.target}%</p>}
      <PairedReturns row={item.follow} budget={plan.plan.budget} target={plan.plan.target} />
      <PairingNote />
    </div>}
    {drill ? <Button variant="outline" size="sm" onClick={drill}>{t("查看这只股票的历史", "Study this stock")}</Button> : <>
      {netReview ? <TargetHistory report={netReview} budget={plan.plan.budget} /> : <Rates data={history} />}
      <p className="text-xs leading-6 text-muted-foreground">{t("全期观察", "All signals")} {history.total} · {t("路径完整", "Paths")} {history.paths} · {t("完成退出", "Closed")} {history.closed}
        {!netReview && <> · {t("含费投入平均净收益", "Avg. net on outlay")} {pct(history.mean_net)} · {t("持有到期", "Hold")} {pct(history.mean_hold)}</>}
      </p>
      {netReview && <p className="text-xs leading-6 text-muted-foreground">
        {t("全期收盘上涨", "Up at horizon, all")} {pct(history.up_rate)} · {t("触价", "Touch")} {pct(history.touch_rate)}
        {" · "}{t("收盘确认", "Confirmed")} {pct(history.close_rate)} · {t("扣费盈利", "Net win")} {pct(history.win_rate)}
      </p>}
      <p className="text-xs leading-6">{t("持有到期扣费盈利率", "Hold win rate")} {pct(item.hold_win_rate)} · {t("观察期最低价相对入场最大跌幅", "Worst low vs entry over full window")} {pct(item.worst_excursion)} ({item.adverse_paths})</p>
      {item.other_days && <p className="text-xs leading-6 text-muted-foreground">{t("同股合格但未触发的其他日期", "Other eligible dates for this stock")} · {item.other_days.closed} {t("笔完成", "completed")} · {t("盈利率", "Win rate")} {pct(item.other_days.win_rate)} · {t("含费投入平均净收益", "Avg. net on outlay")} {pct(item.other_days.mean_net)}</p>}
      {!netReview && history.closed < 30 && <p>{t("完整记录少于 30 笔，个股比例容易受单次涨跌影响。", "Fewer than 30 complete cases. One move can materially change the rate.")}</p>}
      {examples.length > 0 && <details>
        <summary className="cursor-pointer py-2 font-medium">{t("最近的观察记录", "Recent cases")} ({examples.length})</summary>
        <PairingNote />
        <ol className="divide-y text-xs">
          {examples.map(e => <li key={e.day} className="grid grid-cols-1 gap-1 py-3 leading-5 sm:grid-cols-2 lg:grid-cols-4">
            <div><Link to={asOf(e.day)} state={origin} className="inline-block py-1 text-primary underline">{e.day}</Link><p>{t("配对", "Pair")} · {label(e.status)}</p></div>
            <div>{t("参考入场", "Reference entry")} {e.entry_day || "—"}<p>{e.entry !== null ? "¥" + price(e.entry) + " × " + e.shares : "—"}</p></div>
            <div>{t("目标", "Target")} {price(e.target)}
              {!e.observed && <> · {t("触价", "Touch")} {e.touch ?? "—"}<p>{t("收盘确认", "Confirmed")} {e.confirmation ?? "—"}</p></>}
            </div>
            <div>{!e.observed && <p>{t("退出", "Exit")} {e.exit_day || "—"} · {price(e.exit_price)}</p>}
              <PairedReturns row={e} budget={plan.plan.budget} target={plan.plan.target} />
            </div>
            {e.observed && <div className="col-span-full">
              <ObservedProgress data={e.observed} cutoff={plan.as_of} paired={e.status} />
            </div>}
          </li>)}
        </ol>
      </details>}
    </>}
  </article>;
}

function RankedScreen({ page, ranked, drill }: {
  page: Observations;
  ranked: NonNullable<Observations["ranking"]>;
  drill: (code: string, data: Observations) => void;
}) {
  const t = useText();
  const first = ranked.top[0];
  const origin = useOpportunityReturn(page.link, page.plan.budget);
  return <section className="grid gap-4 border-y py-4 tabular-nums lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
    <div className="space-y-3 lg:order-2">
      <h3 className="text-base font-semibold">{t("本次扫描首位", "Top of this scan")} · {first.symbol}</h3>
      <p className="leading-6">{t(
        "规则 C 筛选，按 F 的多因子权重排名。个股走势未经验证，不能套用单只回测方案 D 或 O 的业绩。",
        "Rule C filters the universe, then F weights rank the matches. No verified forecast. Results from studies D and O do not apply.",
      )}</p>
      <p className="leading-6">{t("若下一开盘价等于收盘价", "If next open equals the close")} ¥{price(first.close)}{t("，", ", ")}
        {t("试算目标价", "hypothetical target")} <strong>¥{price(targetPrice(first.close, page.plan.target))}</strong>
        {" · "}{t("按实际参考开盘价重算", "Recalculate at the next open")}</p>
      <TargetCalculator close={first.close} budget={page.plan.budget} target={page.plan.target} costModel="screen" />
      <Button className="min-h-11 sm:min-h-9" variant="outline" onClick={() => drill(first.symbol, page)}>
        {t("复盘首位股票", "Study the top stock")}
      </Button>
    </div>
    <RankingTable ranking={{ day: page.as_of, pool: ranked.matched, top: ranked.top }} factors={ranked.factors}
      origin={origin} />
  </section>;
}

function StudyResults({ query, drill }: { query: Study; drill: (code: string, data: Observations) => void }) {
  const client = useQueryClient();
  const location = useLocation();
  const t = useText();
  const [auto, setAuto] = useState(false);
  const [, navigate] = useSearchParams();
  const [limit, setLimit] = useState(20);
  const data = useInfiniteQuery({
    queryKey: ["opportunity-study", query],
    initialPageParam: query,
    // Let an in-flight bounded page finish and be shared across remounts.
    queryFn: ({ pageParam }) => review<Observations>(pageParam),
    getNextPageParam: (last) => last.next_offset == null ? undefined :
      { ...query, offset: last.next_offset, as_of: last.as_of, releases: last.releases },
    staleTime: 300000, gcTime: 300000, retry: false, refetchOnWindowFocus: false,
  });
  const { hasNextPage, isFetching, isError, fetchNextPage } = data;
  useEffect(() => {
    if (auto && hasNextPage && !isFetching && !isError) void fetchNextPage();
  }, [auto, hasNextPage, isFetching, isError, fetchNextPage]);
  const pages = data.data?.pages ?? [];
  const first = pages[0];
  const origin = useOpportunityReturn(first?.link, query.budget);
  const items = pages.flatMap(p => p.rows);
  const scanned = pages.reduce((n, p) => n + p.scanned, 0);
  const missing = pages.flatMap(p => p.missing);
  const ranked = !isFetching && !isError && !hasNextPage ? completedRanking(query, pages) : undefined;
  // A chart links back to the pinned release URL. Reuse all batches instead of scanning again.
  useEffect(() => {
    if (!ranked || !data.data || (query.as_of && query.releases)) return;
    const pinned = { ...query, as_of: first.as_of, releases: first.releases };
    client.setQueryData(["opportunity-study", pinned],
      { ...data.data, pageParams: [pinned, ...data.data.pageParams.slice(1)] },
      { updatedAt: data.dataUpdatedAt });
  }, [client, data.data, data.dataUpdatedAt, first, query, ranked]);
  const error = data.error instanceof ApiError ? data.error : null;
  const errorText = error?.detail === "opportunity_history_drift" ? t("新数据中的历史记录有变化。已停止复核，请返回原结果核对。", "History changed. Return to the original results.")
    : error?.detail === "opportunity_no_new_sessions" ? t("没有更新的交易日，请待下一次数据发布后复核。", "No newer sessions. Check after the next release.")
    : error?.status === 404 ? t("本机缺少覆盖该日期的未复权日线、估值或交易限制数据。请在数据页核对三份发布。", "Missing matching daily bars, valuation or execution data. Check local releases.")
    : error?.status === 429 ? t("其他查询正在运行，请稍后重试。", "Other queries are running. Try again shortly.")
    : error?.detail === "opportunity_not_available" ? t("当日数据需等到北京时间 17 时后，未来日期不可查询。", "Use a completed session as of 17:00 China time.")
    : error?.detail === "opportunity_session_unavailable" ? t("请选择已有连续历史覆盖的交易日。", "Choose a covered trading day.")
    : t("无法完成复盘，请检查日期、代码和数据完整性。", "Unable to review. Check dates, codes and file integrity.");
  return <section aria-label={t("本机复盘", "Local results")} className="space-y-3 text-sm">
    {isFetching && <p role="status">{t("正在校验数据并读取历史行情，首次查询可能需要几秒…", "Checking releases and reading quotes…")}</p>}
    {isError && <div role="alert" className="flex flex-wrap items-center gap-3">
      {errorText}
      <Link state={origin} to={coverageLink("screen", query.symbols.length === 1 ? query.symbols[0] : undefined, query.as_of)}
        className="text-primary underline">{t("查看数据", "Local data")}</Link>
      <Button variant="outline" onClick={() => first ? void fetchNextPage() : void data.refetch()}>{t("重试", "Retry")}</Button>
    </div>}
    {first && <>
      <div className="space-y-1">
        <h2 className="font-semibold">{first.as_of} · {t("历史筛查", "Historical screen")} · ¥{first.plan.budget} · {first.plan.sessions} {t("个交易日", "sessions")} · +{first.plan.target}%</h2>
        <p className="text-xs leading-5 text-muted-foreground">{t("历史起点", "Start")} {first.start} · {t("数据距今", "Data age")} {first.age_days} {t("天", "days")} · {first.quality.includes("warnings") && t("发布含质量警告 · ", "Data quality warnings · ")}{t("仅供试算，未验证个股胜率。", "Exploratory only. No verified odds.")}</p>
        <p className="text-xs leading-5 text-muted-foreground">{t("筛选只用观察日北京时间 17 时前可见的数据。查股页的图表和财报供进一步核对，具体时间以该页为准。", "Screen uses data available by 17:00 China time. Charts and financials show their own cutoff.")}</p>
      </div>
      <OpportunitySources origin={origin} releases={first.releases} checksums={first.checksums}
        follow={first.follow_releases} followChecksums={first.follow_checksums} />
      {query.mode === "study" && !query.follow_until && items.some(i => i.matched) &&
        <Button variant="outline" onClick={() => navigate({ mode: "study", symbols: query.symbols.join(","), date: first.as_of,
          releases: first.releases.join(","), sessions: String(query.sessions), target: String(query.target), through: "latest" },
          { state: { budget: query.budget, account: location.state?.account } })}>{t("用后续行情复核命中记录", "Follow matches through latest data")}</Button>}
      {query.mode === "scan" && <div className="flex flex-wrap items-center gap-3">
        <span aria-live="polite">{t("本次扫描", "Scanned")} {scanned} / {first.total} · {t("符合", "Matched")} {items.length}</span>
        {hasNextPage && !auto && <Button disabled={isFetching} variant="outline" onClick={() => void fetchNextPage()}>{t("下一批", "Next batch")}</Button>}
        {hasNextPage && <Button variant="outline" onClick={() => setAuto(!auto)}>{auto ? t("本批后暂停", "Pause after batch") : t("继续扫描余下股票", "Scan remaining stocks")}</Button>}
      </div>}
      {missing.length > 0 && <details>
        <summary className="cursor-pointer py-2">{t("不在主板或缺少发布记录", "Unavailable or outside universe")} ({missing.length})</summary>
        <p className="text-xs leading-5 text-muted-foreground">{t(
          "点代码核对观察日有哪些数据发布。数据覆盖不代表符合筛选资格。",
          "Open a symbol to check releases on the observation date. Coverage does not imply eligibility.",
        )}</p>
        <div className="flex flex-wrap gap-x-3">{missing.slice(0, 20).map(code => (
          <Link key={code} state={origin} to={coverageLink("screen", code, first.as_of)} className="inline-flex min-h-11 items-center text-primary underline">{code}</Link>
        ))}</div>
        {missing.length > 20 && <p className="break-words">{missing.slice(20).join(" / ")}</p>}
      </details>}
      {!items.length && <p>{missing.length > 0
        ? t("部分代码未能核对，无法判断这些股票是否符合条件。", "Some symbols could not be checked. Their eligibility is unknown.")
        : hasNextPage || query.offset > 0 ? t("已查范围内没有匹配，尚未覆盖全市场。", "No matches in this subset.")
        : t("本次未找到符合条件的股票。", "No matches in this request.")}</p>}
      {query.mode === "scan" && items.length > 0 && <>
        {ranked ? <RankedScreen page={first} ranked={ranked} drill={drill} />
          : <p className="text-muted-foreground">{hasNextPage
            ? t("扫描仍在进行，全部批次核对完成后显示综合排名。", "Complete all batches to see the full ranking.")
            : t("无法核对完整排名。请从第一批开始扫描，核对全部结果。", "Full ranking unavailable. Start at the first batch to verify all matches.")}</p>}
        <h3 className="font-medium">{t("全部匹配 · 按代码浏览", "Matches in code order")}</h3>
      </>}
      {items.slice(0, limit).map(item => <StockRow item={item} key={item.symbol} plan={first} drill={query.mode === "scan" ? () => drill(item.symbol, first) : undefined} />)}
      {items.length > limit && <Button variant="outline" onClick={() => setLimit(limit + 20)}>{t("显示更多匹配", "More matches")}</Button>}
    </>}
  </section>;
}

function StockLookup({ initialBudget, onBudgetChange }: { initialBudget: number; onBudgetChange: (value: string) => void }) {
  const t = useText();
  const [params, navigate] = useSearchParams();
  const location = useLocation();
  const request = requestFrom(params, initialBudget);
  const [budget, setValue] = useState(String(initialBudget));
  const setBudget = (value: string) => {
    setValue(value);
    onBudgetChange(value);
  };
  const [invalid, setInvalid] = useState(false);
  const [criteriaEdited, setCriteriaEdited] = useState(false);
  const changed = request && (criteriaEdited || Number(budget) !== request.budget);
  const checkInputs = (event: FormEvent<HTMLFormElement>) => {
    if (!request) return;
    const form = new FormData(event.currentTarget);
    setCriteriaEdited(
      form.get("date") !== (request.as_of ?? "") ||
      Number(form.get("sessions")) !== request.sessions ||
      Number(form.get("target")) !== request.target ||
      parseStocks(String(form.get("symbols"))).join(",") !== request.symbols.join(","),
    );
  };
  // Individual screens keep their own parameters and do not change the fixed account study.
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const mode = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "scan" ? "scan" : "study";
    const symbols = mode === "study" ? parseStocks(String(form.get("symbols"))) : [];
    if (mode === "study" && (!symbols.length || symbols.length > 20 || symbols.some(code => !/^\d{6}\.(SH|SZ)$/.test(code)))) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    navigate({ mode, symbols: symbols.join(","), date: String(form.get("date")),
      sessions: String(form.get("sessions")), target: String(form.get("target")) },
      { state: { budget: Number(form.get("budget")), account: location.state?.account } });
  };
  const drill = (code: string, page: Observations) => {
    navigate({ mode: "study", symbols: code, date: page.as_of, releases: page.releases.join(","),
      sessions: String(page.plan.sessions), target: String(page.plan.target) }, { state: { budget: page.plan.budget, account: location.state?.account } });
  };
  return <div className="space-y-4">
    <p className="text-sm">{t("规则 C 单独试算每只股票。完整扫描后按 F 权重比较候选，结果与 D、O 两个单只滚动回测分开。", "Rule C screens individual stocks. A complete scan compares matches using F weights, separately from studies D and O.")}</p>
    <TargetCalculator budget={initialBudget} target={request?.target ?? 5} costModel="screen" />
    <form key={"form-" + location.key} className="space-y-3 rounded-md border bg-card p-3 text-sm sm:p-4" onSubmit={submit} onChange={checkInputs}>
      <div className="grid min-w-0 grid-cols-3 gap-2 text-xs sm:gap-3 sm:text-sm md:grid-cols-6 xl:grid-cols-[2fr_1.2fr_1fr_1fr_1fr] [&_label]:min-w-0 [&_label]:space-y-1.5">
        <label className="col-span-3 xl:col-span-1"><span>{t("股票代码，最多 20 只", "Stock codes, up to 20")}</span>
          <Input name="symbols" autoComplete="off" maxLength={260} defaultValue={request?.symbols.join(", ")} placeholder="000001, 600000" /></label>
        <label className="col-span-3 xl:col-span-1"><span>{t("截至日，默认最新共同日期", "As of, latest shared date")}</span>
          <Input type="date" name="date" defaultValue={request?.as_of ?? ""} /></label>
        <label className="md:col-span-2 xl:col-span-1"><span>{t("单笔预算（元）", "Budget (CNY)")}</span>
          <Input type="number" name="budget" required min={1} max={500000} value={budget} onChange={event => setBudget(event.target.value)} /></label>
        <label className="md:col-span-2 xl:col-span-1"><span>{t("交易日", "Sessions")}</span>
          <select name="sessions" className="block h-9 w-full rounded-md border border-input bg-background px-2" defaultValue={request?.sessions ?? 10}>
            {[5, 10, 20].map(n => <option key={n}>{n}</option>)}
          </select></label>
        <label className="md:col-span-2 xl:col-span-1"><span>{t("止盈试算（%）", "Target (%)")}</span>
          <Input type="number" name="target" required min={1} max={30} defaultValue={request?.target ?? 5} /></label>
      </div>
      <OpportunityBudgets value={budget} choose={setBudget} />
      {changed && <p role="status" className="text-xs">
        {t("条件已修改，已隐藏上次结果。请重新复盘或扫描以更新手数、筛选和收益。", "Inputs changed. Previous results hidden. Review or scan again to update lots, eligibility and returns.")}
      </p>}
      {invalid && <p role="alert">{t("请输入 1–20 个主板股票代码，用逗号或空格分开。", "Enter 1–20 main-board codes separated by commas or spaces.")}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" value="study" className="min-h-11 sm:min-h-9"><Search className="mr-2 size-4" aria-hidden />{t("复盘这些股票", "Review stocks")}</Button>
        <Button type="submit" value="scan" variant="outline" className="min-h-11 sm:min-h-9">{t("分批扫描主板", "Screen main boards")}</Button>
        {request && <Button variant="ghost" type="button" onClick={() => { setInvalid(false); navigate({ mode: "explore" }, { state: { budget: initialBudget, account: location.state?.account } }); }}>{t("清除试算", "Clear results")}</Button>}
        <span className="text-xs text-muted-foreground">{t("自选和扫描的结果链接不含预算，单独打开按 5,000 元复盘。", "Watchlist and scan result links omit budget and reopen at ¥5,000 when shared.")}</span>
      </div>
      <details className="text-xs leading-relaxed text-muted-foreground">
        <summary className="cursor-pointer py-1 text-foreground">{t("什么条件会入选？如何计算目标价？", "How are stocks and targets selected?")}</summary>
        <p className="mt-2">{t("规则 C 要求非 ST、近 21 日交易连续、收盘至少 3 元且买得起一手。五日跌幅至少 8%，20 日波动率不高于 2.5%，市盈率 TTM 在 0 到 25 倍、市净率在 0 到 5 倍之间（不含 0），换手率 0.2% 至 10%。同一股票在观察期及退出日内不重复提示。", "Rule C requires non-ST status, 21 continuous sessions, close ≥ ¥3, affordable lot, five-day drop ≥ 8%, 20-day volatility ≤ 2.5%, positive PE TTM ≤ 25 and PB ≤ 5, turnover 0.2–10%. No overlapping signals.")}</p>
        <p className="mt-2">{t("按下一开盘价试算，跳空超过 3% 或触板不入场。参考价乘以 1 加目标涨幅后向上取整到分。买入日算第 1 天，从第 2 天看收盘达标，到期或首次确认后的下一开盘尝试退出。触价不等于成交。", "Reference the next open. Skip gaps over 3% or limit opens. Round the target up to cents. From session 2, check closes and exit at the next open after confirmation or expiry. A touch does not guarantee a fill.")}</p>
        <p className="mt-2">{t("佣金双边万三，每边最低 5 元，滑点各千一，卖税按千一压力假设。不含排队、冲击或全部杂费。自定义参数的复盘不能沿用历史信号统计的结果。", "0.03% commission (¥5 minimum each side), 0.1% slippage each side, assumed 0.1% sell tax. No queue, impact or other fees. Fixed evidence does not apply to custom parameters.")}</p>
      </details>
    </form>
    {request && !changed && <StudyResults key={location.key} query={request} drill={drill} />}
  </div>;
}

function HistoricalEvents() {
  const t = useText();
  const evidence = useQuery({
    queryKey: ["opportunities", "evidence"],
    queryFn: () => review<Evidence>({ mode: "evidence" }),
    staleTime: Infinity, retry: false,
  });
  return <div className="space-y-4">
    <p className="text-sm">{t("早期规则 C 的事件统计。按代码只取一只用于检查持仓限制的影响，每次试算重新使用固定预算。", "Earlier rule C event study. Picking one code tested capacity, resetting the budget for each case.")}</p>
    {evidence.isPending && <p role="status">{t("正在读取复核结果…", "Reading results…")}</p>}
    {evidence.isError && <div role="alert">{t("历史报告暂时不可用。", "Report unavailable.")} <Button variant="outline" onClick={() => void evidence.refetch()}>{t("重试", "Retry")}</Button></div>}
    {evidence.data && <>
      <p className="text-sm">{t("研究样本截至", "Study through")} {evidence.data.ranges.holdout[1]} · {t("当日符合条件", "Matching stocks")} {evidence.data.latest.length} · {t("如需查看本机新数据，请切换至「自选与扫描」。", "Use Watchlist & scan for newer local data.")}</p>
      <EvidenceView data={evidence.data} />
    </>}
  </div>;
}

export default function Opportunities() {
  const t = useText();
  const location = useLocation();
  const [params, navigate] = useSearchParams();
  const mode = params.get("mode");
  const tab = mode === "evidence" || mode === "target" ? mode
    : mode === "explore" || mode === "scan" || mode === "study" ? "explore" : "single";
  // Keep manual amounts in this navigation entry. Older shared stock links
  // must still reproduce the original ¥5,000 screen when opened separately.
  const selected = params.get("study") === "selective" ? 50000 : openingCapital(params);
  const initialBudget = tab === "single"
    ? (capitalLevels.includes(selected) ? selected : 50000)
    : validBudget(location.state?.budget) ?? (mode === "scan" || mode === "study" ? 5000 : 50000);
  const edited = useRef<{ key: string; value: string } | null>(null);
  const remember = (value: string) => { edited.current = { key: location.key, value }; };
  const switchTab = (next: string) => {
    const amount = edited.current?.key === location.key ? validBudget(Number(edited.current.value)) : undefined;
    const budget = amount ?? initialBudget;
    if (next === "single") {
      const old = new URLSearchParams(typeof location.state?.account === "string" ? location.state.account : "");
      const restore = new URLSearchParams({ mode: "single" });
      for (const key of ["study", "capital", "variant", "interval", "index", "basis", "date", "watch", "rankDate"]) {
        const value = old.get(key);
        if (value && value.length < 32) restore.set(key, value);
      }
      navigate(restore);
    } else {
      navigate({ mode: next }, { state: { budget, account: tab === "single" ? params.toString() : location.state?.account } });
    }
  };
  return <PageContainer className="min-w-0 space-y-4">
    <PageHeader title={t("选股与止盈复盘", "Stock & exit review")} className="mb-0"
      description={t("沪深主板 · 手动做多 · 暂无通过独立验证的买入提示。", "Shanghai and Shenzhen main boards · Long only · No independently verified buy signals.")} />
    <Tabs value={tab} onValueChange={switchTab} activationMode="manual">
      <TabsList className="grid h-auto grid-cols-2 min-[500px]:grid-cols-4 md:inline-flex [&_button]:min-h-11 [&_button]:whitespace-normal [&_button]:px-1 [&_button]:text-xs md:[&_button]:min-h-8 md:[&_button]:px-4 md:[&_button]:text-sm"
        aria-label={t("选择复盘方式", "Review type")}>
        <TabsTrigger value="single">{t("单只滚动回测", "One at a time")}</TabsTrigger>
        <TabsTrigger value="explore">{t("自选与扫描", "Watchlist & scan")}</TabsTrigger>
        <TabsTrigger value="target">{t("目标价试算", "Target calculator")}</TabsTrigger>
        <TabsTrigger value="evidence">{t("历史信号统计", "Signal history")}</TabsTrigger>
      </TabsList>
      <TabsContent className="mt-4" value="single"><SingleOpportunity /></TabsContent>
      <TabsContent className="mt-4" value="explore"><StockLookup key={location.key} initialBudget={initialBudget} onBudgetChange={remember} /></TabsContent>
      <TabsContent className="mt-4" value="target">
        <TargetCalculator budget={initialBudget} target={5} costModel="single" standalone onBudgetChange={remember} />
      </TabsContent>
      <TabsContent className="mt-4" value="evidence"><HistoricalEvents /></TabsContent>
    </Tabs>
  </PageContainer>;
}
