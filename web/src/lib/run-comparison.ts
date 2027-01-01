import { hashKey } from "@tanstack/react-query";
import { feeAssumptions, portfolioAssumptions } from "./study-assumptions";
import type { Language } from "@/i18n";
import type { ResearchRunSummary } from "./research";
import type { TopicRunLink } from "./research-workspace";

type Fields = Record<string, unknown>;
const record = (value: unknown): Fields | null =>
  value && typeof value === "object" && !Array.isArray(value) ? value as Fields : null;
const text = (value: unknown) => typeof value === "string" && value.trim() ? value.trim() : null;
const identity = (value: unknown) => typeof value === "number" && Number.isSafeInteger(value) ? String(value) : text(value);
const checksum = (value: unknown) => typeof value === "string" && /^[a-f0-9]{64}$/i.test(value) ? value : null;
const numberValue = (value: unknown) => {
  const n = typeof value === "number" ? value : text(value) ? Number(value) : NaN;
  return Number.isFinite(n) ? n : null;
};

export interface ReviewRecord {
  link: TopicRunLink;
  run: ResearchRunSummary;
}

function candidateSet(scope: Fields | null): string[] | null {
  const list = scope?.execution_symbols;
  if (!Array.isArray(list) || !list.length || !list.every((s) => text(s))) return null;
  return [...new Set<string>(list)].sort();
}

function inputs({ link, run }: ReviewRecord, lang: Language) {
  const t = (zh: string, en: string) => lang === "zh" ? zh : en;
  const m = run.manifest ?? {};
  const spec = record(m.strategy_spec);
  const parameters = record(m.parameters);
  const window = record(parameters?.research_window);
  const schedule = record(parameters?.decision_schedule);
  const strategy = text(spec?.strategy_id);
  const version = identity(m.strategy_version);
  const strategyHash = checksum(m.strategy_spec_checksum);
  const capital = numberValue(m.initial_capital);
  const scope = record(m.data_scope);
  const userScope = record(scope?.scope);
  const candidates = candidateSet(scope);
  const source = record(userScope?.universe);
  const named = Array.isArray(source?.explicit_symbols) ? source.explicit_symbols.length : 0;
  const selectionMethod = named ? t("按代码指定", "Named instruments")
    : t("按范围筛选", "Universe selection");
  const priceBasis = text(userScope?.bars_adjustment);
  const adjustment = priceBasis === "qfq" ? t("前复权", "Forward adjusted")
    : priceBasis === "none" ? t("不复权", "Unadjusted") : priceBasis;
  const universe = record(spec?.universe);
  // Resolution IDs and warnings are provenance. The resolved set, filters, and
  // adjustment are inputs. Period, release and benchmark have their own rows.
  const selection = m.data_scope == null ? universe : userScope && record(userScope.universe)
    && candidates && text(scope?.resolver_version)
    ? [scope?.resolver_version, userScope.universe, userScope.bars_adjustment, candidates] : null;
  const otherParameters = Object.fromEntries(Object.entries(parameters ?? {}).filter(
    ([key]) => !["decision_schedule", "research_window", "fee_policy_version"].includes(key),
  ));
  const releases = Array.isArray(m.dataset_releases) ? m.dataset_releases.map((r) => {
    const release = record(r);
    return { id: text(release?.artifact_id), version: identity(release?.version), checksum: checksum(release?.checksum) };
  }).sort((a, b) => String(a.id).localeCompare(String(b.id))) : [];
  const benchmark = text(record(m.benchmark_config)?.symbol);
  const resultBenchmark = text(run.result?.benchmark_symbol);
  const dates = [window?.warmup_start, window?.decision_start, window?.decision_end, window?.valuation_end].map(text);
  const frequency = text(schedule?.kind);
  const cadence: Record<string, string> = {
    daily: t("每天", "Daily"), weekly: t("每周", "Weekly"), monthly: t("每月", "Monthly"),
    quarterly: t("每季度", "Quarterly"), custom: t("自选日期", "Custom dates"),
  };
  const validSchedule = frequency && Object.hasOwn(cadence, frequency)
    && (frequency !== "custom" || (Array.isArray(schedule?.dates) && schedule.dates.length > 0
      && schedule.dates.every((d) => typeof d === "string" && /^\d{4}-\d{2}-\d{2}$/.test(d))));
  const policy = text(parameters?.fee_policy_version);
  const fees = record(m.fee_config);
  const overrides = record(fees?.overrides);
  const effective = ["commission_rate", "minimum_commission", "sell_tax_rate", "slippage_bps"].map((k) =>
    numberValue(overrides && k in overrides ? overrides[k] : fees?.[k]));
  const releaseText = releases.map((r) => [r.id, r.version, r.checksum].filter(Boolean).join(" · ")).join("\n");
  const portfolio = record(m.portfolio_config);
  const policyLines = portfolioAssumptions({
    ...record(spec?.portfolio_policy), ...record(portfolio?.strategy_spec), ...record(portfolio?.overrides),
  }, lang);
  const portfolioText = policyLines.join("\n") || t("详见原报告输入", "See original inputs");
  const row = (name: string, value: string | null, key: unknown, codes?: string[] | null) =>
    ({ name, value, key: key ? hashKey([key]) : null, candidates: codes });
  return [
    row(t("目标版本", "Goal version"), text(link.goal_version), text(link.goal_version)),
    row(t("策略和版本", "Strategy and version"), strategy && version
      ? [strategy + " v" + version, strategyHash].filter(Boolean).join("\n") : null,
      strategy && strategy === run.strategy_id && version && strategyHash
        && (run.strategy_version == null || String(run.strategy_version) === version)
        ? [strategy, version, strategyHash] : null),
    row(t("数据发布及校验和", "Releases and checksums"), releaseText || null,
      releases.length && releases.every((r) => r.id && r.version && r.checksum) ? releases : null),
    row(t("候选范围与筛选", "Universe and filters"), candidates
      ? [t(candidates.length + " 个候选标的", candidates.length + " candidates"), source && selectionMethod, adjustment].filter(Boolean).join("\n")
      : selection ? t("策略内置范围", "Strategy universe") : null, selection, candidates),
    row(t("基准", "Benchmark"), benchmark && resultBenchmark && benchmark !== resultBenchmark
      ? t("输入与报告冲突", "Input and report disagree") + " · " + benchmark + " / " + resultBenchmark
      : benchmark ?? resultBenchmark,
      benchmark && resultBenchmark === benchmark ? [benchmark, m.benchmark_config] : null),
    row(t("决策期与估值", "Decisions and valuation"), dates[1] && dates[2]
      ? dates[1] + " – " + dates[2] + "\n" + t("预热起点", "Warm-up") + " " + (dates[0] ?? "—") + " · " + t("末次估值", "Valuation") + " " + (dates[3] ?? "—") : null,
      dates.every((date) => date && /^\d{4}-\d{2}-\d{2}$/.test(date)) ? dates : null),
    row(t("决策频率", "Schedule"), frequency ? cadence[frequency] ?? frequency : null,
      validSchedule ? schedule : null),
    row(t("初始资金", "Initial capital"), capital && capital > 0 ? "¥" + capital.toLocaleString("en-US") : null,
      capital && capital > 0 ? capital : null),
    row(t("费用与滑点", "Fees and slippage"), policy ? [
      policy === "explicit_overrides_v2" ? t("逐标的费率 · 显式覆盖 v2", "Per-asset rates · explicit overrides v2") : policy,
      ...feeAssumptions({ ...fees, ...overrides }, lang),
    ].join("\n") : null,
    policy && fees && effective.every((v) => v !== null && v >= 0) ? [policy, fees] : null),
    row(t("组合和风控配置", "Portfolio and risk settings"), portfolio && record(m.risk_config) ? portfolioText : null,
      record(m.portfolio_config) && record(m.risk_config) ? [m.portfolio_config, m.risk_config] : null),
    row(t("因子输入与执行口径", "Factors and execution"), text(m.code_version),
      Array.isArray(m.factor_snapshots) && Array.isArray(m.factor_series) && text(m.code_version)
        && record(m.execution_config) && parameters
        ? [m.factor_snapshots, m.factor_series, m.code_version, m.execution_config, otherParameters] : null),
  ];
}

export function compareInputs(first: ReviewRecord, second: ReviewRecord, lang: Language) {
  const a = inputs(first, lang);
  const b = inputs(second, lang);
  const rows = a.map((item, index) => {
    const other = b[index];
    const state = !item.key || !other.key ? "missing" : item.key === other.key ? "same" : "different";
    let note: string | null = null;
    if (state === "different" && item.candidates && other.candidates) {
      const inB = new Set(other.candidates);
      const shared = item.candidates.filter((symbol) => inB.has(symbol)).length;
      const uniqueA = item.candidates.length - shared;
      const uniqueB = other.candidates.length - shared;
      if (uniqueA || uniqueB) {
        note = lang === "zh" ? `共同入选 ${shared} 个，仅 A 入选 ${uniqueA} 个，仅 B 入选 ${uniqueB} 个。`
          : `${shared} in both, ${uniqueA} only in A, ${uniqueB} only in B.`;
      } else {
        note = lang === "zh" ? "选择条件或数据口径有变化，最终入选的标的相同。"
          : "Selection inputs differ. The final set of instruments is identical.";
      }
    }
    return { name: item.name, first: item.value, second: other.value, state, note };
  });
  const differences = rows.filter((row) => row.state === "different");
  const missing = rows.filter((row) => row.state === "missing");
  // Checksums must match their own topic reference. Different runs are expected
  // to have different manifest and result checksums.
  const verified = [first, second].every(({ link, run }) =>
    checksum(link.manifest_checksum) && link.manifest_checksum === run.manifest_checksum
    && checksum(link.result_checksum) && link.result_checksum === run.result_checksum);
  return { rows, differences, missing, verified, matched: verified && differences.length === 0 && missing.length === 0 };
}

export function archivedMetrics(run: ResearchRunSummary) {
  const result = run.result;
  const value = (key: string) => numberValue(result?.[key] ?? record(result?.metrics)?.[key]);
  const portfolio = value("strategy_return") ?? value("total_return");
  const benchmark = value("benchmark_return");
  const relative = value("excess_return");
  return {
    portfolio, benchmark,
    relative: portfolio != null && benchmark != null && relative != null
      && Math.abs(portfolio - benchmark - relative) <= 1e-8 ? relative : null,
    drawdown: value("max_drawdown"),
  };
}
