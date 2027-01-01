import { fetchJSON } from "@/lib/api";
import type { RankedPool } from "@/lib/opportunities";
import type { EntryReference, PriorOutcomes } from "@/lib/single-opportunity";

export interface CarryPage {
  budget?: number;
  receipt?: string;
  as_of: string;
  age_days: number;
  releases: string[];
  checksums: string[];
  scanned: number;
  total: number;
  next_offset: number | null;
  verified: false;
  quality: string[] | string;
  ranking: RankedPool & { complete: boolean; matched: number; reference?: EntryReference; prior?: PriorOutcomes };
}

export interface CarryProgress {
  as_of: string;
  completed: number;
  total: number;
}

function fourStrings(values: string[]) {
  return Array.isArray(values) && values.length === 4 && values.every(item => typeof item === "string" && item.length > 0);
}

/** Only a final, contiguous scan of one frozen set can yield an account D ranking. */
export async function scanCarry(signal: AbortSignal, progress: (state: CarryProgress) => void, budget = 5000, asOf = "") {
  let first: CarryPage | undefined;
  let offset = 0;
  while (!signal.aborted) {
    const page = await fetchJSON<CarryPage>("/research/opportunities/carry-scan", {
      method: "POST",
      body: JSON.stringify({
        ...(first ? { offset, as_of: first.as_of, releases: first.releases } : asOf ? { as_of: asOf } : {}),
        ...(budget === 5000 ? {} : { budget }),
      }),
      signal,
    });
    signal.throwIfAborted();
    first ??= page;
    if (!page?.as_of || (asOf && page.as_of !== asOf) || (page.budget ?? 5000) !== budget || page.receipt !== first.receipt ||
        page.verified !== false || page.total !== first.total || page.as_of !== first.as_of ||
        !fourStrings(page.releases) || !fourStrings(page.checksums) ||
        page.releases.some((id, i) => first!.releases[i] !== id || first!.checksums[i] !== page.checksums[i])) {
      throw new Error("carry_data_changed");
    }
    if (!Number.isSafeInteger(page.total) || !Number.isInteger(page.scanned) || page.scanned < 1 ||
        page.scanned > 80 || offset + page.scanned > page.total) throw new Error("carry_incomplete");
    offset += page.scanned;
    if (page.next_offset === null) {
      const ranked = page.ranking;
      if (offset !== page.total || !ranked?.complete || !Number.isInteger(ranked.matched) ||
          ranked.matched < 0 || ranked.matched > page.total || !Array.isArray(ranked.top) ||
          ranked.top.length > ranked.matched || !ranked.factors?.length ||
          ranked.top.some(c => c.parts.length !== ranked.factors.length)) throw new Error("carry_incomplete");
      return page;
    }
    if (offset !== page.next_offset || offset === page.total) throw new Error("carry_incomplete");
    progress({ as_of: first.as_of, completed: offset, total: first.total });
  }
  throw new DOMException("Cancelled", "AbortError");
}
