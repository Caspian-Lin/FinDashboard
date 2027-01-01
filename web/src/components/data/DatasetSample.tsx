import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ErrorState, LoadingState } from "@/components/ui/states";
import { useT } from "@/i18n";
import { useReviewState } from "@/lib/data-navigation";
import { shanghaiTime, symbolApi, symbolUrl } from "@/lib/symbol-review";

interface Props {
  release: string;
  symbol?: string;
  asOf?: string;
  reviewUrl?: string;
  onOpenRelease?: (id: string) => void;
}

/** 按字段纵排，把真实值和口径摆在一起。样例仅在可见的抽屉按需读取。 */
export function DatasetSample({ release, symbol, asOf, reviewUrl, onOpenRelease }: Props) {
  const { tl, lang } = useT();
  const review = useReviewState();
  const [filter, setFilter] = useState("");
  const [ordinal, setOrdinal] = useState(0);
  const query = useQuery({
    queryKey: ["data-catalog", "sample", release, symbol, asOf],
    queryFn: ({ signal }) => symbolApi.sample(release, symbol, asOf, signal),
    staleTime: 120_000,
    retry: false,
  });
  // A malformed sample should leave the release header, coverage and retry action usable.
  const data = query.data;
  const invalid = query.isSuccess && (
    !data?.source || data.source.release_id !== release || (symbol && data.source.symbol !== symbol)
    || !Array.isArray(data.fields) || !Array.isArray(data.rows)
    || data.fields.some((field) => typeof field?.key !== "string" || typeof field.label !== "string")
    || data.rows.some((row) => !row || typeof row !== "object" || Array.isArray(row))
  );
  const sample = invalid || query.isError ? undefined : data;
  const source = sample?.source;
  const needle = filter.trim().toLowerCase();
  const fields = sample?.fields
    .filter((field) => (field.label + field.key).toLowerCase().includes(needle))
    .sort((a, b) => Number(["source", "observed_at"].includes(a.key)) - Number(["source", "observed_at"].includes(b.key)));
  const selected = Math.min(ordinal, (sample?.rows.length ?? 1) - 1);
  return (
    <section className="min-w-0 space-y-3" aria-label={tl({ zh: "样例与字段字典", en: "Examples and field definitions" })}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-sm font-semibold">{tl({ zh: "样例与字段字典", en: "Examples and field definitions" })}</h3>
        {source && sample && (
          <span className="text-xs text-muted-foreground">
            {source.name} {source.symbol} · {tl({ zh: `${sample.visible_rows} 条可见`, en: `${sample.visible_rows} visible rows` })}
          </span>
        )}
      </div>
      {query.isPending && <LoadingState rows={3} />}
      {invalid && <ErrorState
        message={tl({
          zh: "样例格式异常或与所选发布、标的不符。可重试，或继续核对下方发布信息。",
          en: "Invalid sample or mismatched release or symbol. Retry, or check the release details below.",
        })}
        onRetry={() => void query.refetch()}
      />}
      {query.isError && <ErrorState message={query.error.message} onRetry={() => void query.refetch()} />}
      {source && sample && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Input
              className="h-9 w-full sm:max-w-56"
              type="search"
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
              aria-label={tl({ zh: "筛选字段", en: "Filter fields" })}
              placeholder={tl({ zh: "输入中文或字段名", en: "Search field names" })}
            />
            {onOpenRelease && (
              <Button variant="outline" size="sm" onClick={() => onOpenRelease(release)}>
                {tl({ zh: "查看发布并换标的", en: "Explore release" })}
              </Button>
            )}
            {reviewUrl ? (
              <Button variant="outline" size="sm" asChild>
                <Link to={reviewUrl}>{tl({ zh: "返回标的复盘", en: "Back to symbol review" })}</Link>
              </Button>
            ) : source.kind === "bars" && (
              <Button variant="outline" size="sm" asChild>
                <Link state={review} to={symbolUrl(source.symbol, { release, date: asOf ? shanghaiTime(asOf).slice(0, 10) : undefined })}>
                  {tl({ zh: "查看日线与财务", en: "Chart and financials" })}<ArrowUpRight className="ml-1 size-4" />
                </Link>
              </Button>
            )}
          </div>
          {sample.rows.length > 1 && (
            <div className="flex flex-wrap gap-2 sm:hidden">
              {sample.rows.map((_, index) => (
                <Button type="button" size="sm" key={index} variant={selected === index ? "secondary" : "outline"}
                  aria-pressed={selected === index} onClick={() => setOrdinal(index)}>
                  {tl({ zh: "样例", en: "Row" })} {index + 1}
                </Button>
              ))}
            </div>
          )}
          <div className="max-h-96 overflow-auto rounded-md border" tabIndex={0}>
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 z-10 bg-muted">
                <tr>
                  <th className="sticky left-0 min-w-32 bg-muted p-2 font-medium">{tl({ zh: "字段 / 类型 / 单位", en: "Field / Type / Unit" })}</th>
                  {sample.rows.map((_, index) => (
                    <th key={index} className={"min-w-28 p-2 text-right font-medium " + (selected !== index ? "hidden sm:table-cell" : "")}>
                      {tl({ zh: `样例 ${index + 1}`, en: `Row ${index + 1}` })}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y">
                {fields?.map(({ key, label, unit, type }) => (
                  <tr key={key}>
                    <th className="sticky left-0 max-w-48 bg-card p-2 font-medium">
                      {lang === "zh" ? label : key.replaceAll("_", " ")}
                      <div className="mt-0.5 max-w-48 font-mono text-[11px] font-normal text-muted-foreground [overflow-wrap:anywhere]">
                        {key}<br />{type}{unit ? ` · ${unit}` : ""}
                      </div>
                    </th>
                    {sample.rows.map((row, index) => (
                      <td key={index} title={row[key] == null ? undefined : String(row[key])}
                        className={"max-w-52 px-2 py-1 text-right font-mono tabular-nums [overflow-wrap:anywhere] " + (selected !== index ? "hidden sm:table-cell" : "")}>
                        {row[key] == null ? "—" : ["available_at", "observed_at"].includes(key)
                          ? shanghaiTime(String(row[key])) : key === "timestamp"
                            ? String(row[key]).slice(0, 10) : String(row[key])}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
            {!fields?.length && <p className="p-3 text-sm">{tl({ zh: "没有匹配字段", en: "No matching fields" })}</p>}
          </div>
          <p className="text-xs leading-5 text-muted-foreground">
            {tl({
              zh: `截至 ${shanghaiTime(sample.as_of)}，按可见时间倒序。时间统一为上海时间。— 表示空值。采集时间仅用于追溯来源。`,
              en: `Newest visible rows at ${shanghaiTime(sample.as_of)}. Times shown in Shanghai time. A dash means missing. Collection time is provenance only.`,
            })}
          </p>
          {!sample.rows.length && <p className="text-sm">{tl({ zh: "该时点尚无可见记录。", en: "No rows visible at this time." })}</p>}
        </>
      )}
    </section>
  );
}
