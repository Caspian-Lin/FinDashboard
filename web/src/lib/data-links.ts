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
