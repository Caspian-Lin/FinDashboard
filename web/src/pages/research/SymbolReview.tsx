import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { ArrowLeft, LoaderCircle, Search } from "lucide-react";
import { SymbolChart } from "@/components/research/SymbolChart";
import { Gap, SourceLink, SymbolFundamentals } from "@/components/research/SymbolFundamentals";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PageContainer } from "@/components/ui/page-container";
import { PageHeader } from "@/components/ui/page-header";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/states";
import { useT } from "@/i18n";
import { queryString, shanghaiTime, symbolApi, symbolUrl, type SymbolReviewData } from "@/lib/symbol-review";

function SymbolSearch({ release, date, showList }: {
  release: string | null; date: string | null; showList: boolean;
}) {
  const { tl } = useT();
  const navigate = useNavigate();
  const [input, setInput] = useState("");
  const [q, setQ] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(() => setQ(input.trim()), 200);
    return () => window.clearTimeout(timer);
  }, [input]);
  const open = showList || !!input.trim();
  const symbols = useQuery({
    queryKey: ["data-catalog", "symbols", release, q],
    queryFn: ({ signal }) => symbolApi.search(q, release, signal),
    enabled: open && q === input.trim(),
    staleTime: 60_000,
    retry: false,
  });
  const href = (code: string) => symbolUrl(code, { release, date });
  const exact = symbols.data?.filter((item) => item.symbol === q.toUpperCase() || item.name === q);
  const match = symbols.data?.length === 1 ? symbols.data[0] : exact?.length === 1 ? exact[0] : null;
  const canSubmit = !!q && input.trim() === q && !!match;
  return (
    <div className="space-y-3">
      <form className="flex max-w-xl items-center gap-2" onSubmit={(event) => {
        event.preventDefault();
        if (canSubmit && match) navigate(href(match.symbol));
      }}>
        <label className="relative min-w-0 flex-1">
          <span className="sr-only">{tl({ zh: "搜索代码或名称", en: "Search by code or name" })}</span>
          <Search className="absolute left-3 top-3 size-4 text-muted-foreground" aria-hidden />
          <Input type="search" maxLength={64} value={input} className="h-10 pl-9"
            onChange={(event) => setInput(event.target.value)}
            placeholder={tl({ zh: "名称或代码，如平安银行", en: "Name or code, e.g. 000001.SZ" })} />
        </label>
        <Button type="submit" className="h-10" disabled={!canSubmit}>
          {tl({ zh: "查股", en: "Look up" })}
        </Button>
      </form>
      {open && (
        <section aria-live="polite" className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-medium">{q ? tl({ zh: "匹配的标的", en: "Matching symbols" }) : tl({ zh: "从已发布的日线中选择", en: "Browse published daily bars" })}</h2>
            {release && <Link className="text-sm text-primary hover:underline" to="/research/symbol">
              {tl({ zh: "取消当前发布限制", en: "Browse all releases" })}
            </Link>}
          </div>
          {(symbols.isPending || q !== input.trim()) ? <LoadingState /> : symbols.isError ? (
            <ErrorState message={symbols.error.message} onRetry={() => void symbols.refetch()} />
          ) : !symbols.data.length ? (
            <EmptyState title={tl({ zh: "没有匹配的可用日线", en: "No matching daily bars" })}
              description={tl({ zh: "换个名称或代码，或前往数据基座检查发布覆盖范围。", en: "Try another name or check release coverage." })}
              action={<Button asChild variant="outline"><Link to="/data?tab=datasets">{tl({ zh: "查看数据集", en: "View datasets" })}</Link></Button>} />
          ) : (
            <ul className="grid rounded-lg border bg-card sm:grid-cols-2 lg:grid-cols-3">
              {symbols.data.map((item) => <li key={item.symbol} className="min-w-0">
                <Link to={href(item.symbol)} onClick={() => setInput("")} className="flex min-h-16 flex-wrap items-center justify-between gap-2 rounded-md px-4 py-3 text-sm hover:bg-muted focus-visible:outline focus-visible:outline-ring">
                  <span><span className="font-medium">{item.name}</span> <span className="font-mono text-xs text-muted-foreground">{item.symbol}</span></span>
                  <span className="text-xs text-muted-foreground">{tl({ zh: "至", en: "Through" })} {item.end_date}</span>
                </Link>
              </li>)}
            </ul>
          )}
        </section>
      )}
    </div>
  );
}

function useStudyOrigin() {
  const { state } = useLocation();
  if (typeof state?.opportunity !== "string" || !state.opportunity.startsWith("/research/opportunities?")) return;
  return {
    opportunity: state.opportunity,
    budget: Number.isSafeInteger(state.budget) && state.budget > 0 && state.budget <= 500000 ? state.budget : undefined,
    account: typeof state.account === "string" ? state.account : undefined,
  };
}

function Review({ data, date, limit, onLimit }: {
  data: SymbolReviewData; date: string | null; limit: number; onLimit: (limit: number) => void;
}) {
  const { tl, lang } = useT();
  const navigate = useNavigate();
  const origin = useStudyOrigin();
  const source = data.sources.bars;
  const last = data.bars.at(-1);
  const target = date ?? shanghaiTime(data.as_of).slice(0, 10);
  const mainBoard = source.market === "a_share" && source.instrument_type === "stock"
    && ["sse_main", "szse_main"].includes(source.listing_board);
  const adjustment = (key: string) => lang === "zh"
    ? ({ none: "不复权", qfq: "前复权", hfq: "后复权" }[key] ?? key) : key;
  const changeView = (release: string, day?: string | null) =>
    navigate(symbolUrl(data.symbol, { release, date: day }), { state: origin });
  const chooseDay = (day: string) => changeView(source.release_id, day);
  const unit = lang === "zh" ? ({ stock: "股", etf: "份", futures: "张", convertible: "张" }[source.instrument_type] ?? "") : "";
  const choices = data.releases.some((item) => item.release_id === source.release_id)
    ? data.releases : [source, ...data.releases];
  return (
    <>
      <section className="flex flex-wrap items-end justify-between gap-3 border-b pb-4">
        <div className="space-y-1">
          <div className="flex flex-wrap items-baseline gap-2">
            <h2 className="text-xl font-semibold">{source.name || source.symbol}</h2>
            {source.name && <span className="font-mono text-sm text-muted-foreground">{source.symbol}</span>}
            {last && <strong className="ml-1 text-2xl tabular-nums">{last.close}</strong>}
            {last?.change != null && (
              <span className={last.change > 0 ? "text-up" : last.change < 0 ? "text-down" : "text-muted-foreground"}>
                {last.change > 0 && "+"}{(last.change * 100).toFixed(2)}%
              </span>
            )}
          </div>
          <p className="text-sm text-muted-foreground">
            {last && <>{tl({ zh: "收盘", en: "Close" })} {last.date} · </>}
            {source.source} · {adjustment(source.adjustment)}
          </p>
        </div>
        {!data.run && (
          <div className="flex min-w-0 max-w-full flex-wrap items-end gap-2">
            <label className="min-w-0 max-w-full space-y-1 text-xs">
              <span>{tl({ zh: "日线发布", en: "Daily release" })}</span>
              <select className="block h-9 w-72 max-w-full truncate rounded-md border bg-card px-2 text-sm" value={source.release_id}
                title={source.release_id}
                onChange={(event) => changeView(event.target.value, date)}>
                {choices.map((item) => (
                  <option key={item.release_id} value={item.release_id}>
                    {adjustment(item.adjustment)} · {item.start_date} — {item.end_date}{choices.length > 1 ? " · " + item.release_id : ""}
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1 text-xs">
              <span>{tl({ zh: "查看截至", en: "Through" })}</span>
              <Input type="date" className="w-40" value={target} onChange={(event) => {
                if (event.target.value) chooseDay(event.target.value);
              }} />
            </label>
            <Button variant="outline" onClick={() => changeView(source.release_id)}>
              {tl({ zh: "最新", en: "Latest" })}
            </Button>
          </div>
        )}
      </section>
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <p className="min-w-0 break-words text-muted-foreground">
          {data.run ? tl({ zh: "运行决策时点", en: "Run decision time" }) : tl({ zh: "可见截至", en: "Visible through" })}
          {" "}<strong className="font-medium text-foreground">{shanghaiTime(data.as_of)}</strong> {tl({ zh: "上海时间", en: "Shanghai time" })}
          {data.run && <span className="mt-1 block">{tl({
            zh: "仅显示原运行冻结发布。MACD、估值和财报是独立观察，实际判断请回到决策复盘核对。",
            en: "Only frozen run inputs. Indicators are separate observations. Check the decision report for actual reasoning.",
          })}</span>}
        </p>
        {data.run && <Button asChild size="sm" variant="outline">
          <Link to={symbolUrl(data.symbol, { release: source.release_id })}>{tl({ zh: "退出运行，查看后续走势", en: "Leave run to inspect later bars" })}</Link>
        </Button>}
        {!data.run && !origin && mainBoard && last && (
          <Button variant="outline" size="sm" asChild>
            <Link to={"/research/opportunities?" + queryString({ mode: "study", symbols: data.symbol, date: last.date })}>
              {tl({ zh: "止盈复盘", en: "Take-profit study" })}
            </Link>
          </Button>
        )}
      </div>
      <div className="grid min-w-0 items-start gap-4 xl:grid-cols-[minmax(0,1fr)_22rem]">
        <section className="min-w-0 space-y-4 rounded-lg border bg-card p-3 sm:p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-3">
              <h2 className="font-semibold">{tl({ zh: "日线走势", en: "Daily chart" })}</h2>
              <SourceLink data={data} kind="bars" />
            </div>
            <div className="flex flex-wrap gap-1">
              {[20, 60, 120, 250].map((n) => (
                <Button key={n} variant={limit === n ? "secondary" : "ghost"} size="sm" aria-pressed={limit === n} onClick={() => onLimit(n)}>
                  {n}{tl({ zh: "日", en: "d" })}
                </Button>
              ))}
            </div>
          </div>
          {last && target !== last.date && <p className="text-sm text-warning">
            {tl({ zh: `当日没有可见日线，最后收盘为 ${last.date}。`, en: `Last visible close is ${last.date}.` })}
          </p>}
          {last ? (
            <SymbolChart key={`${data.symbol}-${last.date}-${limit}`} bars={data.bars}
              onSelect={data.run ? undefined : chooseDay} volumeUnit={unit} />
          ) : <Gap data={data} kind="bars" />}
          <p className="text-xs leading-5 text-muted-foreground">
            {tl({
              zh: `红涨绿跌按开收盘比较。移动或用方向键查看交易日。MACD 用本发布截至该日的 ${data.visible_rows} 根日线计算，DIF 为 EMA12 减 EMA26，DEA 为 DIF 的 EMA9，柱为两者之差的两倍。`,
              en: `Red up, green down vs open. Move or use arrow keys. MACD uses ${data.visible_rows} available bars. DIF = EMA12 − EMA26, DEA = EMA9 of DIF, histogram = 2 × (DIF − DEA).`,
            })}
          </p>
          <details className="border-t pt-3 text-xs">
            <summary className="cursor-pointer font-medium">{tl({ zh: "核对发布与数据口径", en: "Check release details" })}</summary>
            <p className="mt-2 leading-5 text-muted-foreground">{tl({
              zh: "涨跌幅按相邻可见收盘价计算。不复权日线会保留除权除息造成的价格跳变。发布标有 warnings 时，可打开来源查看覆盖缺口。",
              en: "Change compares consecutive visible closes. Unadjusted prices retain corporate action gaps. Check coverage in the source for releases with warnings.",
            })}</p>
            {Object.values(data.sources).map((item) => (
              <div key={item.release_id} className="mt-3 space-y-1 break-all">
                <div>{item.kind} · {item.source} · {item.quality_status}</div>
                <p className="font-mono text-muted-foreground">{item.release_id}</p>
                <p className="font-mono text-muted-foreground">SHA-256 {item.release_checksum}</p>
              </div>
            ))}
          </details>
        </section>
        <SymbolFundamentals data={data} />
      </div>
      <p className="text-xs leading-5 text-muted-foreground">{tl({
        zh: "仅供研究。估值采用同源每日指标的原始口径，财报按报告期展示当时最新可见修订。— 表示缺值，未用后续数据填补。",
        en: "Research only. Valuations retain the daily source basis. Financials show the last visible revision by period. Missing values are left blank.",
      })}</p>
    </>
  );
}

export default function SymbolReview() {
  const { tl } = useT();
  const [params] = useSearchParams();
  const origin = useStudyOrigin();
  const symbol = params.get("symbol");
  const date = params.get("date");
  const release = params.get("release");
  const run = params.get("run");
  const [limit, setLimit] = useState(60);
  const review = useQuery({
    queryKey: ["data-catalog", "symbol", symbol, date, release, run, limit],
    queryFn: ({ signal }) => symbolApi.review({ symbol, date, release, run, limit }, signal),
    enabled: Boolean(symbol),
    staleTime: 120_000,
    retry: false,
  });
  return (
    <PageContainer className="min-w-0 space-y-4">
      <PageHeader title={tl({ zh: "查股与复盘", en: "Symbol review" })} wrapActions
        actions={<>
        {!run && origin && <Button asChild variant="outline">
          <Link to={origin.opportunity} state={{ budget: origin.budget, account: origin.account }}>
            <ArrowLeft className="mr-2 size-4" />
            {tl({ zh: "返回原止盈复盘", en: "Return to study" })}
          </Link>
        </Button>}
        <Button asChild variant="outline">
          <Link to={run ? "/research/runs?" + queryString({ run, tab: "report", date, stage: "orders", symbol }) : sampleUrlForReturn(release, symbol, review.data?.as_of)}>
            {(run || !origin) && <ArrowLeft className="mr-2 size-4" />}
            {run ? tl({ zh: "返回决策复盘", en: "Back to decision" }) : release
              ? tl({ zh: "查看日线发布", en: "View release" }) : tl({ zh: "数据基座", en: "Data base" })}
          </Link>
        </Button></>} />
      {!run && <SymbolSearch key={symbol} release={release} date={date} showList={!symbol} />}
      {run && !symbol && <EmptyState title={tl({ zh: "请从运行复盘中选择标的。", en: "Select a symbol from the run report." })} />}
      {symbol && review.isPending && (
        <div role="status" className="space-y-4 rounded-lg border p-4">
          <p className="flex items-center gap-2 text-sm">
            <LoaderCircle aria-hidden className="size-4 animate-spin motion-reduce:animate-none" />
            {tl({ zh: "正在核对冻结发布并加载当时可见的行情与财报…", en: "Checking release integrity and loading visible bars and filings…" })}
          </p>
          <LoadingState rows={7} />
        </div>
      )}
      {symbol && review.isError && (
        <div className="space-y-3">
          <ErrorState message={review.error.message} onRetry={() => void review.refetch()} />
          <Button variant="outline" asChild><Link to="/research/symbol">{tl({ zh: "重新查股", en: "New search" })}</Link></Button>
        </div>
      )}
      {review.data && <Review data={review.data} date={date} limit={limit} onLimit={setLimit} />}
    </PageContainer>
  );
}

function sampleUrlForReturn(release: string | null, symbol: string | null, asOf?: string) {
  return "/data?" + queryString({ tab: "datasets", release, symbol: release ? symbol : undefined, as_of: release ? asOf : undefined });
}
