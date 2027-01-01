import { fetchJSON, type JobOut } from "./api";

interface BundleRelease {
  release_id: string;
  release_checksum: string;
  dataset_name: string;
  version: string;
  source: string;
  adjustment: string;
  start_date: string;
  end_date: string;
  symbol_count: number;
}

export interface BundlePreview {
  format: string;
  bundle_id: string;
  checksum: string;
  archive_bytes: number;
  unpacked_bytes: number;
  releases: BundleRelease[];
  release_conflicts: string[];
  calendar_conflict: boolean;
}

export function submitBundle(preview: BundlePreview) {
  return fetchJSON<JobOut>("/data/bundles/imports", {
    method: "POST",
    body: JSON.stringify({ bundle_id: preview.bundle_id, checksum: preview.checksum }),
  });
}

export function blockedPreview(preview: BundlePreview) {
  return preview.calendar_conflict || preview.release_conflicts.length > 0;
}

export const getStarter = () => fetchJSON<{ available: boolean }>("/data/bundles/starter");
export const previewStarterBundle = () => fetchJSON<BundlePreview>("/data/bundles/starter/preview", { method: "POST" });
export const STARTER_ID = "synthetic-starter-v1";
