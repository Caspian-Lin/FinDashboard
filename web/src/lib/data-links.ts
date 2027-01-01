export const DATA_TABS = ["overview", "datasets", "sync", "tech"] as const;
export type DataTab = (typeof DATA_TABS)[number];

export const DEFAULT_DATA_TAB: DataTab = "overview";

export function parseDataTab(raw: string | null | undefined): DataTab {
  if (raw && (DATA_TABS as readonly string[]).includes(raw)) return raw as DataTab;
  return DEFAULT_DATA_TAB;
}

/** 发布 kind → 目录数据集 key(`a_share_tushare` / `multi_asset_mixed` 都是 bars)。 */
export const RELEASE_KIND_DATASET: Record<string, string> = {
  bars: "bars",
  daily_metrics: "daily_metrics",
  financial_indicators: "financial_indicators",
  convertible_metrics: "convertible_metrics",
  income_statements: "income_statements",
  balance_sheets: "balance_sheets",
  cashflow_statements: "cashflow_statements",
  dividends: "dividends",
  industry_memberships: "industry_memberships",
  equity_execution_daily: "equity_execution_daily",
  corporate_actions: "corporate_actions",
  multi_asset_mixed: "bars",
  a_share_tushare: "bars",
};

export interface DataHrefParts {
  tab?: DataTab;
  dataset?: string | null;
  release?: string | null;
  backfill?: string | null;
  view?: "catalog" | "ops" | string | null;
  sub?: string | null;
  topic?: string | null;
  fromRun?: string | null;
  missing?: "1" | null;
  lookup?: string | null;
  lookupStart?: string | null;
  lookupEnd?: string | null;
  status?: string | null;
  source?: string | null;
  asset_class?: string | null;
  start?: string | null;
  end?: string | null;
  q?: string | null;
  offset?: number | null;
}

/** 构造 `/data?...` 链接(空值省略,默认 tab 省略以保持短链)。 */
export function dataHref(parts: DataHrefParts): string {
  const params = new URLSearchParams();
  if (parts.tab && parts.tab !== DEFAULT_DATA_TAB) params.set("tab", parts.tab);
  const ordering: (keyof DataHrefParts)[] = [
    "dataset",
    "release",
    "backfill",
    "view",
    "sub",
    "topic",
    "fromRun",
    "missing",
    "lookup",
    "lookupStart",
    "lookupEnd",
    "status",
    "source",
    "asset_class",
    "start",
    "end",
    "q",
    "offset",
  ];
  for (const key of ordering) {
    const value = parts[key];
    if (value === undefined || value === null || value === "") continue;
    params.set(key, String(value));
  }
  const qs = params.toString();
  return qs ? `/data?${qs}` : "/data";
}

/** Carry only research IDs between data tools, never a user-controlled redirect. */
export function dataOrigin(params: URLSearchParams) {
  return { topic: params.get("topic"), fromRun: params.get("fromRun") };
}

/** Changes local to a release must not affect the catalog or another release. */
export function clearReleaseView(params: URLSearchParams) {
  const next = new URLSearchParams(params);
  for (const key of [
    "release", "symbol", "as_of", "review_run", "review_date", "review_release",
    "missing", "releaseQ", "releaseOffset",
  ]) next.delete(key);
  return next;
}

export function pageOffset(raw: string | null, pageSize: number): number {
  const offset = Number(raw);
  return Number.isSafeInteger(offset) && offset > 0 && offset % pageSize === 0 ? offset : 0;
}

/** Keep the case of exchange-specific instruments such as commodity contracts. */
export function normalizeLookupCode(value: string) {
  const code = value.trim();
  return /^\d{6}\.[a-z]+$/i.test(code) ? code.toUpperCase() : code;
}

export function validLookupCode(value: string) {
  return /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$/.test(value);
}

/** The native date input hides invalid strings. Never silently pass one to a preview. */
export function validLookupDate(value: string) {
  if (!/^\d{4}-\d\d-\d\d$/.test(value) || value.startsWith("0000-")) return false;
  const time = Date.parse(value);
  return Number.isFinite(time) && new Date(time).toISOString().slice(0, 10) === value;
}
