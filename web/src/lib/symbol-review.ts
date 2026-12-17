import { fetchJSON } from "@/lib/api";

interface Release {
  release_id: string;
  source: string;
  kind: string;
  version: string;
  adjustment: string;
  start_date: string;
  end_date: string;
  quality_status: string;
  release_checksum: string;
}

export interface SymbolChoice {
  symbol: string;
  name: string;
  release_id: string;
  market: string;
  instrument_type: string;
  end_date: string;
}

export interface ObservationSource extends Release, SymbolChoice {
  listing_board: string;
  first_date: string;
  last_date: string;
  row_count: number;
}

export interface Bar {
  date: string;
  available_at: string;
  open: number;
  close: number;
  low: number;
  high: number;
  volume: number | null;
  amount: number | null;
  change: number | null;
  dif: number;
  dea: number;
  macd: number;
}

export type Observation = { available_at: string } & Record<string, string | number | null>;
export type SourceKind = "bars" | "daily_metrics" | "financial_indicators";
export interface SymbolReviewData {
  symbol: string;
  as_of: string;
  run: string | null;
  bars: Bar[];
  daily_metrics: Observation[];
  financial_indicators: Observation[];
  visible_rows: number;
  sources: { bars: ObservationSource } & Partial<Record<SourceKind, ObservationSource>>;
  releases: Release[];
  warnings: { kind: SourceKind; code: string; message: string }[];
  url: string;
}

export interface DatasetSampleData {
  source: ObservationSource;
  as_of: string;
  visible_rows: number;
  fields: { key: string; label: string; type: string; unit: string }[];
  rows: Record<string, number | string | boolean | null>[];
  url: string;
}

type Params = Record<string, string | number | null | undefined>;

export function queryString(params: Params) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value != null && value !== "") query.set(key, String(value));
  }
  return query.toString();
}

export function symbolUrl(symbol: string, params: Params = {}) {
  return "/research/symbol?" + queryString({ symbol, ...params });
}

export function sampleUrl(release: string, data: SymbolReviewData) {
  const day = new URLSearchParams(data.url.split("?")[1]).get("date") ?? shanghaiTime(data.as_of).slice(0, 10);
  return "/data?" + queryString({
    tab: "datasets", release, symbol: data.symbol, as_of: data.as_of,
    review_run: data.run, review_date: day, review_release: data.sources.bars.release_id,
  });
}

export function shanghaiTime(value: string) {
  return new Date(value).toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" });
}

export const symbolApi = {
  search: (q: string, release: string | null, signal?: AbortSignal) =>
    fetchJSON<SymbolChoice[]>("/data/catalog/symbols?" + queryString({ q, release }), { signal }),
  review: (params: Params, signal?: AbortSignal) =>
    fetchJSON<SymbolReviewData>("/data/catalog/symbol?" + queryString(params), { signal }),
  sample: (release: string, symbol?: string, asOf?: string, signal?: AbortSignal) =>
    fetchJSON<DatasetSampleData>("/data/catalog/sample?" + queryString({ release, symbol, as_of: asOf }), { signal }),
};
