import { RELEASE_KIND_DATASET } from "./data-links";
import type { ResearchStrategySpec } from "./research";

export function isStudyPrice(data: { release_id: string; quality_status: string; dataset_kind?: string }) {
  return data.release_id !== "synthetic-starter-v1" && !!data.dataset_kind
    && RELEASE_KIND_DATASET[data.dataset_kind] === "bars" && ["passed", "warnings"].includes(data.quality_status);
}

export function isPracticeStrategy(item: ResearchStrategySpec) {
  const plan = item.spec?.validation_plan as { dataset_release_ids?: unknown } | undefined;
  return item.strategy_id === "synthetic-starter-momentum"
    || (Array.isArray(plan?.dataset_release_ids) && plan.dataset_release_ids.includes("synthetic-starter-v1"));
}

export function topicRunsUrl(topic: string, spec?: { strategy_id: string; version: number }, goal?: string | null) {
  return "/research/topics?" + new URLSearchParams({
    topic, section: "runs", ...(goal ? { goal } : {}),
    ...(spec ? { configure: "1", strategy: spec.strategy_id, version: String(spec.version) } : {}),
  });
}

export function linkedSpec(params: URLSearchParams) {
  const strategyId = params.get("strategy");
  const version = params.get("version");
  if (params.get("configure") !== "1" || !strategyId || !version || !/^[1-9]\d*$/.test(version)
    || !Number.isSafeInteger(Number(version)) || !/^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}$/.test(strategyId)) return undefined;
  return { strategyId, version: Number(version) };
}

export function strategyStudioUrl(topic?: string, goal?: string, release?: { release_id: string; release_checksum: string }) {
  if (!topic) return "/research/strategy";
  return "/research/strategy?" + new URLSearchParams({
    topic, ...(goal && { goal }),
    ...(release && { release: release.release_id, checksum: release.release_checksum }),
  });
}
