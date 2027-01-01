import { hashKey } from "@tanstack/react-query";
import type { Language } from "@/i18n";
import { api, ApiError, fetchJSON, isJobRecovering, isJobRunning } from "./api";
import { catalogApi } from "./data-catalog";
import { blockedPreview, getStarter, type BundlePreview } from "./release-bundle";
import { researchDocsApi, researchRunApi, strategySpecApi, type ResearchRunQueueIn } from "./research";
import { topicRunApi, workspaceApi, type Topic, type TopicRunLink } from "./research-workspace";
import reference from "./starter-reference.json";

const { release, strategy, scope, schedule, capital } = reference;
const strategyId = strategy.strategy_id;
export const exerciseDocument = "starter-exercise.md";
export const exercise = {
  zh: {
    title: "入门练习 · 每周调整组合",
    question: "每周调整一次的组合，在这段合成行情里能跑赢基准吗？",
    criteria: "扣费后的组合收益高于同期基准才算跑赢，同时记录最大回撤。缺少基准就不作比较。",
  },
  en: {
    title: "Starter exercise · Weekly portfolio",
    question: "Did the weekly portfolio beat its benchmark over this synthetic period?",
    criteria: "Outperformance requires a positive return difference after costs. Report maximum drawdown. Skip the comparison if the benchmark is missing.",
  },
};

export interface ExercisePointers { job?: string; topic?: string; run?: string }

const pointerKey = "finboard:starter:v1";
export function readExercise(): ExercisePointers {
  try {
    const raw = JSON.parse(localStorage.getItem(pointerKey) ?? "{}");
    return {
      job: typeof raw.job === "string" && /^BJ-[\w-]{1,64}$/.test(raw.job) ? raw.job : undefined,
      topic: typeof raw.topic === "string" && /^RT-[\w-]{1,64}$/.test(raw.topic) ? raw.topic : undefined,
      run: typeof raw.run === "string" && /^RR-[\w-]{1,64}$/.test(raw.run) ? raw.run : undefined,
    };
  } catch {
    return {};
  }
}

export function rememberExercise({ job, topic, run }: ExercisePointers) {
  try {
    localStorage.setItem(pointerKey, JSON.stringify({ job, topic, run }));
  } catch {
    // A browser can block storage. Server-side idempotency and topic links remain authoritative.
  }
}

function isExerciseTopic(topic: Topic, lang: Language) {
  const sample = exercise[lang];
  if (topic.title !== sample.title || topic.question !== sample.question) return false;
  if (topic.status === "draft") return !topic.goal;
  return topic.status === "active" && topic.goal?.version === "v1"
    && topic.goal.source.kind === "document" && topic.goal.source.ref_id === exerciseDocument
    && topic.goal.criteria === sample.criteria;
}

export function matchesBundle(preview: BundlePreview) {
  return !blockedPreview(preview) && preview.releases.length === 1
    && preview.releases[0].release_id === release.release_id
    && preview.releases[0].release_checksum === release.release_checksum;
}

async function optional<T>(query: Promise<T>) {
  try {
    return await query;
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

export const exerciseOperation = (id: string) => "OP-starter-" + id;

export function exerciseRunning(run: TopicRunLink) {
  return !["succeeded", "cancelled", "failed"].includes(run.state)
    && (run.state !== "interrupted" || (run.job_attempt ?? 0) < (run.job_max_attempts ?? 0));
}

// Only read endpoints participate in reconstruction. Saving, publishing and starting
// are separate user actions. Cached ids never authorize a write.
export async function loadExercise(ids: ExercisePointers) {
  const registered = await optional(catalogApi.release(release.release_id));
  if (!registered) {
    if (ids.job) {
      const job = await optional(api.getJob(ids.job));
      if (!job || job.kind !== "release_bundle" || job.payload.action !== "import") {
        return { step: "missingJob" } as const;
      }
      if (isJobRunning(job) || isJobRecovering(job)) return { step: "importing", job } as const;
      if (job.status === "succeeded") {
        // A commit can land between the catalog read and the job read.
        const saved = await optional(catalogApi.release(release.release_id));
        if (saved) return loadExercise({ ...ids, job: undefined });
      }
      return { step: "importStopped", job } as const;
    }
    return { step: "data", available: (await getStarter()).available } as const;
  }
  if (registered.release_id !== release.release_id || registered.release_checksum !== release.release_checksum
    || !["passed", "warnings"].includes(registered.quality_status)) {
    return { step: "differentData" } as const;
  }

  if (!ids.topic) return { step: "topic" } as const;
  const topic = await optional(workspaceApi.topic(ids.topic));
  if (!topic || topic.topic_id !== ids.topic) return { step: "missingTopic" } as const;
  const lang = isExerciseTopic(topic, "zh") ? "zh" : isExerciseTopic(topic, "en") ? "en" : null;
  if (!lang) return { step: "differentTopic" } as const;
  if (topic.status === "draft") {
    const doc = await optional(researchDocsApi.get(exerciseDocument));
    if (doc?.path !== exerciseDocument || !doc.content.trim()) return { step: "missingSource" } as const;
    return { step: "activate", topic, lang } as const;
  }

  // Look up the original receipt even if the last submit response was lost.
  const id = topic.topic_id;
  const operation = exerciseOperation(id);
  const page = ids.run ? null : await topicRunApi.list(id);
  const run = ids.run ? await optional(topicRunApi.get(id, ids.run))
    : page?.items.find((item) => item.operation_id === operation);
  if (run) {
    if (run.topic_id !== id || run.goal_version !== "v1" || run.operation_id !== operation
      || (ids.run && run.run_id !== ids.run)) return { step: "differentRun" } as const;
    return { step: "receipt", run } as const;
  }
  if (ids.run || page?.has_more) return { step: "differentRun" } as const;

  const version = await optional(strategySpecApi.version(strategyId, 1));
  if (!version) return { step: "strategy" } as const;
  if (version.strategy_id !== strategyId || version.version !== 1
    || hashKey([version.spec]) !== hashKey([strategy]) || (!version.published && version.status !== "draft")) {
    return { step: "differentStrategy" } as const;
  }
  if (!version.published) return { step: "publish" } as const;
  return { step: "preflight", topicId: id, checksum: version.checksum } as const;
}

interface Resolution {
  resolution_id: string;
  blockers: unknown[];
  warnings: unknown[];
  releases: { artifact_id: string; checksum: string; role: string }[];
  universe: { resolved_count: number; symbols_preview: string[] };
  window: { decision_start: string; decision_end: string; valuation_end: string };
}

export async function previewExercise(topicId: string, checksum: string) {
  const spec = { strategy_id: strategyId, strategy_version: 1 };
  const resolved = await fetchJSON<Resolution>("/data/scopes/preview", {
    method: "POST", body: JSON.stringify({ scope, ...spec, mode: "existing_spec" }),
  });
  const candidates = scope.universe.explicit_symbols;
  if (!resolved.resolution_id || resolved.blockers.length || resolved.universe.resolved_count !== candidates.length
    || !candidates.every((s) => resolved.universe.symbols_preview.includes(s))
    || resolved.window.decision_start !== scope.decision.start || resolved.window.decision_end !== scope.decision.end
    || resolved.window.valuation_end !== reference.result.equity_curve.at(-1)?.trade_date
    || !resolved.releases.some((r) => r.artifact_id === release.release_id && r.checksum === release.release_checksum
      && r.role === "bars_primary")) {
    throw new ApiError(409, resolved.blockers, "starter_scope_changed");
  }
  const input: ResearchRunQueueIn = {
    ...spec, idempotency_key: release.release_id + "-" + topicId,
    dataset_release_ids: [release.release_id], factor_snapshot_ids: [],
    parameters: { decision_schedule: schedule }, code_version: release.release_id,
    initial_capital: capital, requested_by: "user:web",
    validation_config: {}, portfolio_config: {}, risk_config: {}, execution_config: {},
    fee_config: {}, benchmark_config: {}, data_scope: scope, data_scope_resolution_id: resolved.resolution_id,
  };
  const preview = await researchRunApi.preview(input);
  if (!preview.manifest_checksum || preview.manifest.strategy_spec_checksum !== checksum
    || (preview.manifest.parameters as Record<string, unknown>)?.fee_policy_version !== reference.fee_policy_version) {
    throw new ApiError(409, null, "starter_manifest_changed");
  }
  return {
    input: { ...input, expected_manifest_checksum: preview.manifest_checksum, goal_version: "v1", operation_id: exerciseOperation(topicId) },
    warnings: resolved.warnings,
    runId: preview.run_id,
  };
}
