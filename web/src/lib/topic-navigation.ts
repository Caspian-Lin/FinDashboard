import type { EvidenceRef } from "./research-workspace";

export const sections = [
  ["all", "全部", "All"],
  ["context", "续接", "Resume"],
  ["data", "数据", "Data"],
  ["runs", "回测", "Runs"],
  ["checks", "验证", "Checks"],
  ["timeline", "轮次", "Rounds"],
] as const;

export type Section = typeof sections[number][0];

export function topicSection(raw: string | null): Section {
  return sections.find(([id]) => id === raw)?.[0] ?? "all";
}

export function pageStart(raw: string | null) {
  const value = Number(raw);
  return Number.isInteger(value) && value > 0 && value <= 100_000 && value % 20 === 0 ? value : 0;
}

export function topicRunLink(topic: string, run: string, report = false) {
  return "/research/runs?" + new URLSearchParams({ run, ...(report ? { tab: "report" } : {}), topic });
}

export function releaseReference(params: URLSearchParams): EvidenceRef | null {
  const ref_id = params.get("citeRelease");
  const checksum = params.get("citeChecksum");
  const version = params.get("citeVersion");
  if (!ref_id || ref_id.length > 256 || !checksum || !/^[a-f0-9]{64}$/i.test(checksum)
      || !version || version.length > 64) return null;
  return { kind: "dataset", ref_id, checksum, version };
}

export function memoryLink(params: URLSearchParams, id: string) {
  const next = new URLSearchParams(params);
  next.set("tab", "memories");
  next.set("memory", id);
  return "/research/topics?" + next;
}

/** Preserve the selected topic while moving between its evidence and the memory reader. */
export function withOrigin(href: string | null, ref: EvidenceRef, params: URLSearchParams) {
  const topic = params.get("topic");
  if (!href || !topic) return href;
  if (ref.kind === "research_run" || ref.kind === "dataset") {
    return href + "&topic=" + encodeURIComponent(topic);
  }
  if (ref.kind === "memory") return memoryLink(params, ref.ref_id);
  return href;
}
