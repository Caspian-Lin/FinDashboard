import { fetchJSON, type ApiError, type DataPreview, type JobOut } from "./api";
import type { LocalizedText } from "@/i18n";

/* ============================================================ */
/* Research Runs                                                */
/* ============================================================ */

export type ResearchRunStatus =
  | "queued"
  | "running"
  | "completed"
  | "failed"
  | "cancelled"
  | "interrupted"
  | "rejected";

export interface ResearchRunSummary {
  run_id: string;
  idempotency_key?: string;
  replay_of_run_id?: string | null;
  strategy_id: string;
  status: ResearchRunStatus;
  strategy_kind: string;
  /** 选择器直接返回冻结版本。完整详情从 manifest.strategy_version 读取。 */
  strategy_version?: number | null;
  requested_by: string;
  created_at: string;
  started_at?: string;
  completed_at?: string;
  updated_at?: string;
  initial_capital?: number | string | null;
  manifest?: Record<string, unknown>;
  result?: Record<string, unknown> | null;
  result_checksum?: string | null;
  manifest_checksum?: string | null;
  error_code?: string | null;
  error_summary?: string | null;
  /** 统一后台任务队列 job(background_jobs,BJ- ID);queued/running 时轮询 /api/jobs/{job_id} 看进度。 */
  job_id?: string | null;
}

interface ResearchRunPreviewWindow {
  start: string;
  end: string;
  warmup_sessions: number;
  tail_sessions: number;
}

export interface ResearchRunPreview {
  run_id: string;
  manifest_checksum: string;
  manifest: Record<string, unknown>;
}

interface FactorSeriesOption {
  series_id: string;
  code_artifact: string;
  code_commit: string;
  release_id: string;
  dataset_release_ids: string[];
  window_start: string;
  window_end: string;
}

export interface ResearchRunQueueIn {
  factor_series_ids?: string[];
  expected_manifest_checksum?: string;
  data_scope?: Record<string, unknown>;
  data_scope_resolution_id?: string;
  idempotency_key: string;
  strategy_id: string;
  strategy_version: number;
  dataset_release_ids: string[];
  factor_snapshot_ids: string[];
  parameters: Record<string, unknown>;
  validation_config: Record<string, unknown>;
  portfolio_config: Record<string, unknown>;
  risk_config: Record<string, unknown>;
  execution_config: Record<string, unknown>;
  fee_config: Record<string, unknown>;
  benchmark_config: Record<string, unknown>;
  code_version: string;
  initial_capital: number;
  requested_by: string;
}

export interface ResearchArtifact {
  artifact_id: string;
  /** 血缘/决策未关联的 artifact(partial evidence 等)为 null。 */
  decision_id: string | null;
  sequence: number;
  stage: string;
  trace_id: string;
  parent_trace_ids: string[];
  payload: Record<string, unknown>;
  checksum: string;
}

export interface ResearchLineageArtifact {
  trace_id: string;
  stage: string;
  parent_trace_ids: string[];
  payload: Record<string, unknown>;
}

export interface ResearchLineage {
  run_id: string;
  leaf_trace_id: string;
  artifacts: ResearchLineageArtifact[];
}

export interface ResearchRunDetail extends ResearchRunSummary {
  manifest: Record<string, unknown>;
  result?: Record<string, unknown>;
  result_checksum?: string;
  error_code?: string;
}

export const researchRunApi = {
  preview: (body: ResearchRunQueueIn & { preview_window?: ResearchRunPreviewWindow }) =>
    fetchJSON<ResearchRunPreview>("/research/runs/preflight", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  factorSeriesOptions: (releaseIds: string[]) => {
    const params = new URLSearchParams();
    releaseIds.forEach((id) => params.append("release_id", id));
    return fetchJSON<FactorSeriesOption[]>(`/research/runs/factor-series-options?${params}`);
  },
  queue: (body: ResearchRunQueueIn) =>
    fetchJSON<ResearchRunSummary>(`/research/runs`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  list: (params?: { status?: string[]; strategy_kind?: string; limit?: number; compact?: boolean }) => {
    const q = new URLSearchParams();
    // status 是多值查询参数,用 append 逐个拼接(后端 list[str] Query)。
    params?.status?.forEach((s) => q.append("status", s));
    if (params?.strategy_kind) q.set("strategy_kind", params.strategy_kind);
    if (params?.limit) q.set("limit", String(params.limit));
    if (params?.compact) q.set("compact", "true");
    return fetchJSON<ResearchRunSummary[]>(
      `/research/runs${q.toString() ? "?" + q : ""}`,
    );
  },
  get: (runId: string) =>
    fetchJSON<ResearchRunDetail>(`/research/runs/${runId}`),
  artifacts: (runId: string) =>
    fetchJSON<ResearchArtifact[]>(`/research/runs/${runId}/artifacts`),
  lineage: (runId: string, traceId: string) =>
    fetchJSON<ResearchLineage>(`/research/runs/${runId}/lineage/${traceId}`),
  cancel: (runId: string) =>
    fetchJSON<ResearchRunDetail>(`/research/runs/${runId}/cancel`, {
      method: "POST",
    }),
  replay: (runId: string, body: { idempotency_key: string; requested_by: string }) =>
    fetchJSON<ResearchRunSummary>(`/research/runs/${runId}/replay`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
};

/**
 * 进行中运行的「活着的证据」文案(issue #484):已运行时长或尚未启动的排队提示。
 * 非 running 与非法 started_at 返回 null(调用方不渲染该行);`now` 可注入以便
 * 固定时间测试,缺省取当前墙钟。
 */
export function runningRunLabel(
  run: Pick<ResearchRunSummary, "status" | "started_at">,
  now: number = Date.now(),
): LocalizedText | null {
  if (run.status !== "running") return null;
  if (!run.started_at) return { zh: "排队中(尚未启动)", en: "Queued (not started)" };
  const started = new Date(run.started_at).getTime();
  if (Number.isNaN(started)) return null;
  const totalMinutes = Math.max(0, Math.floor((now - started) / 60_000));
  const hours = Math.floor(totalMinutes / 60);
  const days = Math.floor(hours / 24);
  if (days > 0) {
    return { zh: `已运行 ${days} 天 ${hours % 24} 小时`, en: `Running ${days}d ${hours % 24}h` };
  }
  if (hours > 0) {
    return { zh: `已运行 ${hours} 小时 ${totalMinutes % 60} 分`, en: `Running ${hours}h ${totalMinutes % 60}m` };
  }
  if (totalMinutes > 0) {
    return { zh: `已运行 ${totalMinutes} 分`, en: `Running ${totalMinutes}m` };
  }
  return { zh: "已运行 不到 1 分", en: "Running <1m" };
}

/* ============================================================ */
/* Factor Lab                                                   */
/* ============================================================ */

export interface FactorCatalogEntry {
  name: string;
  role: string;
  version: string;
  preference: string;
  frequency: string;
  unit: string;
  source_fields: string[];
  calculation_window: number | null;
  default_transform: string;
  default_neutralization: string[];
  available_at_rule: string;
  missing_policy: string;
  economic_hypothesis: string;
  expected_failure: string;
  implementation: string;
  signal_eligible: boolean;
  checksum: string;
  /** 展示注记:输入字段来自哪些发布数据集(bars/daily_metrics/...),由后端从发布映射派生。 */
  source_datasets?: string[];
}

/** 平台预置因子目录条目(GET /research/factors/predefined,#427)。
 * 「公式即代码」的平台可信因子;引用名 = p_<name>,消费路径 =
 * MCP factor_series_build(kind=predefined_factor)。 */
export interface PredefinedFactorEntry {
  name: string;
  /** 因子说明,含公式片段,原样返回。 */
  title: string;
  family: string;
  /** 研究语义方向:higher = 值越大越看多 / lower 反之。 */
  direction: string;
  signal_eligible: boolean;
  data_dependencies: string[];
  window: number | null;
  min_history_bars: number | null;
  cross_section: boolean;
}

export interface FeatureObservation {
  symbol: string;
  feature_name: string;
  value: number;
  observed_at: string;
  available_at: string;
  source: string;
  source_version: string;
  market?: string | null;
  asset_class?: string | null;
  industry?: string | null;
}

export interface FeatureSnapshot {
  snapshot_id: string;
  /** issue #217/#309:沙箱快照无发布锚点,可空并携带 source_run_id。 */
  dataset_release_id: string | null;
  source_run_id?: string | null;
  dataset_release_checksum: string;
  decision_at: string;
  published_at: string;
  framework_version: string;
  /** issue #309:features 列表默认 header-only,以下逐条值仅单查/创建返回。 */
  calculation_windows?: Record<string, number>;
  transformations?: Record<string, string>;
  neutralization?: Record<string, string[]>;
  code_version: string;
  observations?: FeatureObservation[] | null;
  checksum: string;
  issues?: string[];
  /** header 视图(#309)携带的覆盖统计,列表渲染不再依赖 observations。 */
  feature_names?: string[];
  observation_count?: number;
  /** 兼容旧 API fixture,真实后端以 observations 为准。 */
  factor_names?: string[];
  row_count?: number;
  symbol_count?: number;
  created_at?: string;
  research_status?: string;
}

export interface FeatureSnapshotCreate {
  dataset_release_id: string;
  decision_at: string;
}

export interface FactorSignal {
  signal_id: string;
  factor_name: string;
  research_status: string;
  snapshot_id: string;
  created_at: string;
  payload: Record<string, unknown>;
}

export interface FactorExperiment {
  /** 后端 FactorExperimentOut.experiment_id(历史前端误写 factor_experiment_id 导致 ID 列为空)。 */
  experiment_id: string;
  hypothesis: string;
  factor_names: string[];
  dataset_release_id: string;
  feature_snapshot_id: string;
  status: string;
  comparison_group?: string;
  validation_experiment_id?: string;
  created_at: string;
}

/** GET /research/factors/experiments/{id}(比列表多冻结引用与结果/失败原因)。 */
export interface FactorExperimentDetail extends FactorExperiment {
  dataset_release_checksum: string;
  plan: Record<string, unknown>;
  result?: Record<string, unknown> | null;
  failure_reason?: string | null;
  updated_at: string;
}

export interface FactorExperimentCreate {
  hypothesis: string;
  factor_names: string[];
  dataset_release_id: string;
  feature_snapshot_id: string;
  plan: Record<string, unknown>;
  comparison_group?: string;
  validation_experiment_id?: string;
}

export const factorLabApi = {
  catalog: (role?: string) => {
    const q = new URLSearchParams();
    if (role) q.set("role", role);
    return fetchJSON<FactorCatalogEntry[]>(
      `/research/factors/catalog${q.toString() ? "?" + q : ""}`,
    );
  },
  /** 平台预置因子只读目录(GET /research/factors/predefined,#427)。 */
  predefined: () => fetchJSON<PredefinedFactorEntry[]>(`/research/factors/predefined`),
  createFeatureSnapshot: (body: FeatureSnapshotCreate) =>
    fetchJSON<FeatureSnapshot>(`/research/factors/features`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  previewFeatureSnapshot: (body: FeatureSnapshotCreate) =>
    fetchJSON<{ decision_at: string; releases: {
      release_id: string; version: string; checksum: string; symbol_count: number;
    }[] }>("/research/factors/features/preflight", { method: "POST", body: JSON.stringify(body) }),
  startFeatureSnapshotJob: (body: FeatureSnapshotCreate) =>
    fetchJSON<JobOut>(`/research/factors/features/jobs`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  features: (datasetReleaseId?: string, limit?: number) => {
    const q = new URLSearchParams();
    if (datasetReleaseId) q.set("dataset_release_id", datasetReleaseId);
    if (limit) q.set("limit", String(limit));
    return fetchJSON<FeatureSnapshot[]>(
      `/research/factors/features${q.toString() ? "?" + q : ""}`,
    );
  },
  featureDetail: (snapshotId: string) =>
    fetchJSON<FeatureSnapshot>(`/research/factors/features/${snapshotId}`),
  signals: (params?: { factor_name?: string; research_status?: string; limit?: number }) => {
    const q = new URLSearchParams();
    if (params?.factor_name) q.set("factor_name", params.factor_name);
    if (params?.research_status) q.set("research_status", params.research_status);
    if (params?.limit) q.set("limit", String(params.limit));
    return fetchJSON<FactorSignal[]>(`/research/factors/signals${q.toString() ? "?" + q : ""}`);
  },
  signalDetail: (signalId: string) =>
    fetchJSON<FactorSignal>(`/research/factors/signals/${signalId}`),
  createFactorExperiment: (body: FactorExperimentCreate) =>
    fetchJSON<FactorExperiment>(`/research/factors/experiments`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listFactorExperiments: (params?: { status?: string; comparison_group?: string; limit?: number }) => {
    const q = new URLSearchParams();
    if (params?.status) q.set("status", params.status);
    if (params?.comparison_group) q.set("comparison_group", params.comparison_group);
    if (params?.limit) q.set("limit", String(params.limit));
    return fetchJSON<FactorExperiment[]>(`/research/factors/experiments${q.toString() ? "?" + q : ""}`);
  },
  factorExperimentDetail: (id: string) =>
    fetchJSON<FactorExperimentDetail>(`/research/factors/experiments/${id}`),
  syncValidation: (id: string, validationExperimentId: string) =>
    fetchJSON<FactorExperiment>(
      `/research/factors/experiments/${id}/sync-validation`,
      { method: "POST", body: JSON.stringify({ validation_experiment_id: validationExperimentId }) },
    ),
};

/* ============================================================ */
/* Validation Experiments (#57)                                 */
/* ============================================================ */

export type ExperimentStatus =
  | "hypothesis"
  | "in_sample"
  | "validated_oos"
  | "superseded"
  | "draft"
  | "registered"
  | "running"
  | "completed"
  | "failed"
  | "rejected";

export type TrialStatus = "pending" | "running" | "passed" | "failed" | "rejected";

export interface ValidationTrial {
  trial_id: string;
  parameters: Record<string, unknown>;
  status: TrialStatus;
  failure_reason?: string;
  created_at: string;
  robustness_probes?: {
    probe_kind: string;
    label: string;
    passed: boolean;
    total_return: number;
    max_drawdown: number;
    detail: Record<string, unknown>;
  }[];
}

export interface ValidationExperiment {
  experiment_id: string;
  hypothesis: string;
  version_stamp: string | Record<string, unknown>;
  status: ExperimentStatus;
  oos_outcome?: "supported" | "not_supported" | "inconclusive" | null;
  final_test_unsealed?: boolean;
  rejection_reason?: string | null;
  plan: Record<string, unknown>;
  thresholds: Record<string, unknown>;
  robustness: Record<string, unknown>;
  strategy_params_space: Record<string, unknown>;
  supersedes_id?: string;
  notes?: string;
  created_at: string;
}

export interface ValidationExperimentDetail extends ValidationExperiment {
  trials: ValidationTrial[];
}

export const experimentApi = {
  list: (params?: { status?: ExperimentStatus; limit?: number }) => {
    const q = new URLSearchParams();
    if (params?.status) q.set("status", params.status);
    if (params?.limit) q.set("limit", String(params.limit));
    return fetchJSON<ValidationExperiment[]>(
      `/research/experiments${q.toString() ? "?" + q : ""}`,
    );
  },
  get: (id: string) =>
    fetchJSON<ValidationExperimentDetail>(`/research/experiments/${id}`),
  reject: (id: string, reason: string) =>
    fetchJSON<ValidationExperiment>(`/research/experiments/${id}/reject`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  delete: (id: string) =>
    fetchJSON<void>(`/research/experiments/${id}`, { method: "DELETE" }),
};

/* ============================================================ */
/* Strategy Specs (#79 no-code)                                 */
/* ============================================================ */

export interface StrategySpecRegistry {
  strategies: {
    kind: string;
    name: string;
    description: string;
    issue: number;
    asset_classes: string[];
    supports_short: boolean;
    supports_no_code_template: boolean;
    produces_target_weights: boolean;
    can_execute_on_publish: boolean;
  }[];
  feature_sources: string[];
  operators: string[];
  lifecycle_stages: string[];
  publication_starts_run: boolean;
  accepts_python: boolean;
}

export interface ResearchStrategySpec {
  strategy_id: string;
  version: number;
  spec: Record<string, unknown>;
  checksum: string;
  /** 前端兼容字段：后端以 status="published" 表示已发布。 */
  published: boolean;
  status?: string;
  schema_version?: string;
  name?: string;
  strategy_kind?: string;
  change_type?: string;
  validation_errors?: Record<string, unknown>[];
  parent_version?: number | null;
  rollback_of_version?: number | null;
  created_at: string;
  created_by?: string;
  published_at?: string | null;
}

/** 模板接口直接返回策略规格对象，不包裹在保存版本接口的 spec 字段中。 */
export type StrategySpecTemplate = Record<string, unknown>;

type StrategySpecWire = Record<string, unknown>;

function normalizeStrategySpec(value: StrategySpecWire): ResearchStrategySpec {
  const status = typeof value.status === "string" ? value.status : undefined;
  return {
    ...(value as unknown as ResearchStrategySpec),
    published:
      typeof value.published === "boolean" ? value.published : status === "published",
    status,
  };
}

export interface StrategySpecValidation {
  checksum: string;
  feature_order: string[];
  required_factor_sources: string[];
  required_datasets: string[];
  dataset_release_ids: string[];
  lifecycle_stages: string[];
  can_execute: boolean;
  errors?: string[];
}

export interface StrategySpecDiffChange {
  path: string;
  old_value: unknown;
  new_value: unknown;
  change_type: "added" | "removed" | "modified";
}

export interface StrategySpecDiff {
  changes: StrategySpecDiffChange[];
}

export const strategySpecApi = {
  registry: () =>
    fetchJSON<StrategySpecRegistry>(`/research/strategy-specs/registry`),
  template: (kind: string, params?: { strategy_id?: string; dataset_release_ids?: string[] }) => {
    const q = new URLSearchParams();
    if (params?.strategy_id) q.set("strategy_id", params.strategy_id);
    if (params?.dataset_release_ids)
      params.dataset_release_ids.forEach((id) => q.append("dataset_release_ids", id));
    return fetchJSON<StrategySpecTemplate>(
      `/research/strategy-specs/templates/${kind}${q.toString() ? "?" + q : ""}`,
    );
  },
  validate: (spec: Record<string, unknown>, disabledFactors?: string[]) =>
    fetchJSON<StrategySpecValidation>(`/research/strategy-specs/validate`, {
      method: "POST",
      body: JSON.stringify({ spec, disabled_factors: disabledFactors ?? [] }),
    }),
  createDraft: (spec: Record<string, unknown>, expectedVersion?: number) => {
    const body: Record<string, unknown> = { spec };
    if (expectedVersion !== undefined) body.expected_version = expectedVersion;
    return fetchJSON<StrategySpecWire>(`/research/strategy-specs/drafts`, {
      method: "POST",
      body: JSON.stringify(body),
    }).then(normalizeStrategySpec);
  },
  supersede: (strategyId: string, spec: Record<string, unknown>, expectedVersion: number) =>
    fetchJSON<StrategySpecWire>(
      `/research/strategy-specs/${strategyId}/supersede`,
      { method: "POST", body: JSON.stringify({ spec, expected_version: expectedVersion }) },
    ).then(normalizeStrategySpec),
  publish: (strategyId: string, version: number, expectedVersion: number) =>
    fetchJSON<StrategySpecWire>(
      `/research/strategy-specs/${strategyId}/publish`,
      { method: "POST", body: JSON.stringify({ version, expected_version: expectedVersion }) },
    ).then(normalizeStrategySpec),
  rollback: (strategyId: string, targetVersion: number, expectedVersion: number) =>
    fetchJSON<StrategySpecWire>(
      `/research/strategy-specs/${strategyId}/rollback`,
      { method: "POST", body: JSON.stringify({ target_version: targetVersion, expected_version: expectedVersion }) },
    ).then(normalizeStrategySpec),
  list: (limit?: number, publishedOnly = false) => {
    const query = new URLSearchParams();
    if (limit !== undefined) query.set("limit", String(limit));
    if (publishedOnly) query.set("published_only", "true");
    return fetchJSON<StrategySpecWire[]>(`/research/strategy-specs${query.size ? "?" + query.toString() : ""}`).then((items) =>
      items.map(normalizeStrategySpec),
    );
  },
  history: (strategyId: string) =>
    fetchJSON<StrategySpecWire[]>(`/research/strategy-specs/${strategyId}/history`).then((items) =>
      items.map(normalizeStrategySpec),
    ),
  version: (strategyId: string, version: number) =>
    fetchJSON<StrategySpecWire>(
      `/research/strategy-specs/${strategyId}/versions/${version}`,
    ).then(normalizeStrategySpec),
  diff: (strategyId: string, fromVersion: number, toVersion: number) =>
    fetchJSON<StrategySpecDiff>(
      `/research/strategy-specs/${strategyId}/diff?from_version=${fromVersion}&to_version=${toVersion}`,
    ),
};

/* ============================================================ */
/* Datasets & Instruments metadata                              */
/* ============================================================ */

export interface DatasetReleaseSummary {
  release_id: string;
  dataset_name: string;
  source: string;
  version: string;
  schema_version: string;
  start_date: string;
  end_date: string;
  period: string;
  adjustment: string;
  dataset_kind?: string;
  code_version?: string;
  symbol_count: number;
  row_count: number;
  /**
   * 覆盖率(issue #349):后端已数值化,旧实例 / MCP 通道可能仍下发字符串
   * (如 "1"),按 number | string 如实声明,展示层经 formatPercent 归一。
   */
  coverage_pct: number | string;
  capabilities: DatasetReleaseCapability[];
  quality_status: string;
  known_limitations: string[];
  published_at: string;
  release_checksum: string;
}

/** GET /instruments/datasets/releases/{id}:发布详情(含逐标的冻结清单)。 */
export interface DatasetReleaseInstrumentInfo {
  code: string;
  name: string;
  market: string;
  instrument_type: string;
  asset_class: string;
  artifact_path: string;
  row_count: number;
  start_date: string;
  end_date: string;
  missing_sessions: number;
  suspended_sessions: number;
  ready?: boolean;
  issues?: string[];
  listing_board?: string;
}

export interface DatasetReleaseDetail extends DatasetReleaseSummary {
  dataset_kind?: string;
  availability_rules?: Record<string, string>[];
  instruments: DatasetReleaseInstrumentInfo[];
  quality_report?: Record<string, unknown>;
  storage_uri?: string;
  metadata_version?: string;
}

export interface DatasetReleaseCapability {
  key: string;
  status: string;
  symbol_count: number;
  ready_count: number;
  missing_requirements: string[];
}

/**
 * 数据集发布类型(与后端 ResearchDatasetReleaseCreate.release_kind 一致):
 * - a_share_tushare / multi_asset_mixed → bars 主发布(dataset_kind=bars);
 * - daily_metrics / financial_indicators → 从 research_* 表冻结的研究数据发布;
 * - convertible_metrics → 转债派生指标(转股价值/转股溢价率)发布;
 * - income_statements / balance_sheets / cashflow_statements / dividends →
 *   财务三表与分红送股进展发布(#397,从 research_* 表冻结,先跑 dataset_sync
 *   同名数据集摄取)。
 */
export type DatasetReleaseKind =
  | "a_share_tushare"
  | "multi_asset_mixed"
  | "daily_metrics"
  | "financial_indicators"
  | "convertible_metrics"
  | "income_statements"
  | "balance_sheets"
  | "cashflow_statements"
  | "dividends";

export interface DatasetReleaseCreate {
  release_id: string;
  dataset_name: string;
  release_kind: DatasetReleaseKind;
  source?: "akshare" | "yfinance" | "tushare" | "mixed" | "manual";
  version: string;
  /**
   * 标的集三选一(与后端 #261 一致,恰好声明一种):
   * - symbols:内联标的列表;
   * - symbols_from_release:复制既有可用发布冻结的标的集;
   * - full_market:instruments 表全活跃标的按 release_kind 语义展开
   *   (股票单源/研究数据发布只取 A 股股票,convertible_metrics 只取转债),
   *   展开发生在入队期,展开为空 422 拒绝。
   */
  symbols?: string[];
  symbols_from_release?: string;
  full_market?: boolean;
  start_date: string;
  end_date: string;
  adjustment: "qfq" | "hqfq" | "none";
  required_capabilities: string[];
}

export interface DatasetManifest {
  dataset_name: string;
  source: string;
  version: string;
  start_date?: string;
  end_date?: string;
  row_count: number;
  symbol_count: number;
  /** 覆盖率(issue #349):历史通道可能下发字符串,展示层需容错。 */
  coverage_pct: number | string;
  gaps: unknown[];
  checksum: string;
  quality_status: string;
  quality_report: Record<string, unknown>;
  published_at: string;
}

export interface InstrumentMetadata {
  code: string;
  name: string;
  market: string;
  instrument_type: string;
  exchange?: string;
  list_date?: string;
  delist_date?: string;
  status: string;
  sector?: string;
  industry?: string;
}

export interface InstrumentSummary {
  total: number;
  active_total: number;
  active_etf_total: number;
  by_status: Record<string, number>;
  by_market: Record<string, number>;
  by_instrument_type: Record<string, number>;
}

export type EtfCategory =
  | "equity"
  | "index"
  | "cross_border"
  | "bond"
  | "money_market"
  | "commodity";

export type EtfExecutionProfile =
  | "domestic_equity_etf"
  | "cross_border_etf"
  | "bond_etf"
  | "money_market_etf"
  | "commodity_etf";

export interface EtfMetadata {
  code: string;
  fund_code: string;
  category: EtfCategory;
  execution_profile: EtfExecutionProfile | null;
  underlying_market: string;
  strategy_type: string;
  underlying_index: string | null;
  underlying_asset_class: string;
  management_fee_rate: string | null;
  custody_fee_rate: string | null;
  tracking_error: string | null;
  inception_date: string | null;
  listing_date: string | null;
  delisting_date: string | null;
  iopv_available: boolean;
  allows_t_plus_0: boolean;
  dividend_policy: string;
  source: string;
  rule_version: string;
  confidence: string;
  review_status: string;
  evidence: string[];
  manual_override: boolean;
}

export interface EtfClassificationUpdate {
  execution_profile?: EtfExecutionProfile;
  underlying_market?: "domestic" | "hk" | "overseas" | "global";
  strategy_type?: "index" | "active";
  underlying_index?: string | null;
  reason?: string;
}

export interface EtfSyncPreview {
  total: number;
  to_insert: number;
  to_update: number;
  skipped_override: number;
  needs_review: number;
  auto_adopted: number;
}

export interface EtfMetadataSummary {
  total: number;
  auto_adopted: number;
  needs_review: number;
  manually_confirmed: number;
  manually_overridden: number;
  missing_metadata: number;
}

export interface EtfAuditEntry {
  id: number;
  code: string;
  field_name: string;
  old_value: string | null;
  new_value: string | null;
  changed_by: string;
  reason: string;
  changed_at: string;
}

export interface InstrumentMetadataPage {
  items: InstrumentMetadata[];
  total: number;
  limit: number;
  offset: number;
}

export interface LifecycleEvent {
  id: number;
  symbol: string;
  event_type: string;
  effective_date: string;
  available_at: string;
  source: string;
  dataset_version: string;
  details: Record<string, unknown>;
}

export interface CachedDataStatus {
  symbol: string;
  listing_board: string;
  period: string;
  adjust: string;
  bar_count: number;
  first_date?: string;
  last_date?: string;
  source?: string | null;
}

export interface CachedDataStatusPage {
  items: CachedDataStatus[];
  total: number;
  limit: number;
  offset: number;
}

export interface CachedDataStatusSelection {
  items: CachedDataStatus[];
  total: number;
  first_date: string | null;
  last_date: string | null;
}

export const datasetApi = {
  manifests: (params?: { dataset_name?: string; quality_status?: string; limit?: number }) => {
    const q = new URLSearchParams();
    if (params?.dataset_name) q.set("dataset_name", params.dataset_name);
    if (params?.quality_status) q.set("quality_status", params.quality_status);
    if (params?.limit) q.set("limit", String(params.limit));
    return fetchJSON<DatasetManifest[]>(`/instruments/datasets/manifests${q.toString() ? "?" + q : ""}`);
  },
  releases: (params?: { dataset_name?: string; source?: string; quality_status?: string; limit?: number }) => {
    const q = new URLSearchParams();
    if (params?.dataset_name) q.set("dataset_name", params.dataset_name);
    if (params?.source) q.set("source", params.source);
    if (params?.quality_status) q.set("quality_status", params.quality_status);
    if (params?.limit) q.set("limit", String(params.limit));
    return fetchJSON<DatasetReleaseSummary[]>(
      `/instruments/datasets/releases${q.toString() ? "?" + q : ""}`,
    );
  },
  releaseDetail: (releaseId: string) =>
    fetchJSON<DatasetReleaseDetail>(`/instruments/datasets/releases/${releaseId}`),
  releasePreview: (releaseId: string, symbol?: string, limit = 20) => {
    const q = new URLSearchParams({ limit: String(limit) });
    if (symbol) q.set("symbol", symbol);
    return fetchJSON<DataPreview>(
      `/instruments/datasets/releases/${releaseId}/preview?${q.toString()}`,
    );
  },
  createRelease: (body: DatasetReleaseCreate) =>
    fetchJSON<JobOut>("/instruments/datasets/releases", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  cachedData: (params?: {
    q?: string;
    period?: string;
    adjust?: string;
    limit?: number;
    offset?: number;
    listing_boards?: string[];
  }) => {
    const q = new URLSearchParams();
    if (params?.q) q.set("q", params.q);
    if (params?.period) q.set("period", params.period);
    if (params?.adjust) q.set("adjust", params.adjust);
    params?.listing_boards?.forEach((board) => q.append("listing_board", board));
    q.set("limit", String(params?.limit ?? 500));
    q.set("offset", String(params?.offset ?? 0));
    return fetchJSON<CachedDataStatusPage>(`/data/status-page?${q.toString()}`);
  },
  cachedDataSelection: (params?: {
    q?: string;
    period?: string;
    adjust?: string;
    listing_boards?: string[];
  }) => {
    const q = new URLSearchParams();
    if (params?.q) q.set("q", params.q);
    if (params?.period) q.set("period", params.period);
    if (params?.adjust) q.set("adjust", params.adjust);
    params?.listing_boards?.forEach((board) => q.append("listing_board", board));
    return fetchJSON<CachedDataStatusSelection>(
      `/data/status-selection?${q.toString()}`,
    );
  },
  instruments: (params?: {
    market?: string;
    instrument_type?: string;
    status?: string;
    q?: string;
    limit?: number;
    offset?: number;
  }) => {
    const q = new URLSearchParams();
    if (params?.market) q.set("market", params.market);
    if (params?.instrument_type) q.set("instrument_type", params.instrument_type);
    if (params?.status) q.set("status", params.status);
    if (params?.q) q.set("q", params.q);
    q.set("limit", String(params?.limit ?? 100));
    q.set("offset", String(params?.offset ?? 0));
    return fetchJSON<InstrumentMetadataPage>(`/data/instruments?${q.toString()}`);
  },
  instrumentSummary: () =>
    fetchJSON<InstrumentSummary>("/data/instruments/summary"),
  instrumentDetail: (code: string) =>
    fetchJSON<InstrumentMetadata>(`/instruments/${code}`),
  etfMetadata: (code: string) =>
    fetchJSON<EtfMetadata | null>(
      `/instruments/etf/${encodeURIComponent(code.split(".", 1)[0])}`,
    ),
  updateEtfClassification: (code: string, body: EtfClassificationUpdate) =>
    fetchJSON<EtfMetadata>(
      `/instruments/etf/${encodeURIComponent(code)}`,
      { method: "PUT", body: JSON.stringify(body) },
    ),
  etfSummary: () => fetchJSON<EtfMetadataSummary>("/instruments/etf-summary"),
  etfReview: (params?: { review_status?: string; limit?: number }) => {
    const q = new URLSearchParams();
    if (params?.review_status) q.set("review_status", params.review_status);
    else q.set("review_status", "needs_review");
    q.set("limit", String(params?.limit ?? 200));
    return fetchJSON<EtfMetadata[]>(`/instruments/etf-review?${q.toString()}`);
  },
  etfSync: (body: { dry_run: boolean; enrich_codes?: string[] }) =>
    fetchJSON<EtfSyncPreview>("/instruments/etf-sync", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  etfBatchConfirm: (body: { codes: string[]; reason?: string }) =>
    fetchJSON<number>("/instruments/etf-batch-confirm", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  etfAudits: (code: string, limit?: number) => {
    const q = new URLSearchParams();
    q.set("limit", String(limit ?? 100));
    return fetchJSON<EtfAuditEntry[]>(
      `/instruments/etf-audits/${encodeURIComponent(code)}?${q.toString()}`,
    );
  },
  lifecycle: (symbol: string, params?: { event_type?: string; limit?: number }) => {
    const q = new URLSearchParams();
    if (params?.event_type) q.set("event_type", params.event_type);
    q.set("limit", String(params?.limit ?? 50));
    return fetchJSON<LifecycleEvent[]>(`/instruments/lifecycle/${symbol}${q.toString() ? "?" + q : ""}`);
  },
};

export function featureSnapshotNames(snapshot: FeatureSnapshot): string[] {
  // issue #309:list 默认 header-only,优先读 header 的 feature_names。
  if (snapshot.feature_names && snapshot.feature_names.length > 0) {
    return snapshot.feature_names;
  }
  if (snapshot.factor_names && snapshot.factor_names.length > 0) {
    return snapshot.factor_names;
  }
  return Array.from(
    new Set((snapshot.observations ?? []).map((item) => item.feature_name)),
  ).sort();
}

export function featureSnapshotSymbolCount(snapshot: FeatureSnapshot): number {
  if (typeof snapshot.symbol_count === "number") return snapshot.symbol_count;
  return new Set((snapshot.observations ?? []).map((item) => item.symbol)).size;
}

export function featureSnapshotObservationCount(snapshot: FeatureSnapshot): number {
  if (typeof snapshot.observation_count === "number") {
    return snapshot.observation_count;
  }
  if (typeof snapshot.row_count === "number") return snapshot.row_count;
  return (snapshot.observations ?? []).length;
}

export function featureSnapshotStatus(snapshot: FeatureSnapshot): string {
  return snapshot.research_status ?? "published";
}

export function featureSnapshotCreatedAt(snapshot: FeatureSnapshot): string {
  return snapshot.created_at ?? snapshot.published_at;
}

export type { ApiError };

/* ---------------------------------------------------------------------------
 * 研究记录(docs/research 三件套,只读)
 * 后端: GET /api/research/docs + GET /api/research/docs/{path}
 * canonical 仍是仓库文件(经 PR 维护),前端只读展示。
 * ------------------------------------------------------------------------- */

export type ResearchDocKind = "overview" | "roadmap" | "findings" | "round" | "other";

export interface ResearchDocSummary {
  path: string;
  kind: ResearchDocKind;
  title: string;
  size_bytes: number;
  updated_at: string;
}

export interface ResearchDocDetail extends ResearchDocSummary {
  content: string;
  source_revision?: string | null;
}

export const researchDocsApi = {
  list: () => fetchJSON<{ docs: ResearchDocSummary[] }>(`/research/docs`),
  get: (path: string) =>
    fetchJSON<ResearchDocDetail>(`/research/docs/${path.split("/").map(encodeURIComponent).join("/")}`),
};
