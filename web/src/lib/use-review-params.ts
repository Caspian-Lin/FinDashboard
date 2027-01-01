import { useLayoutEffect, useRef } from "react";
import { useSearchParams } from "react-router-dom";

/** Merge rapid edits before BrowserRouter's pending transition reaches every control. */
export function useReviewParams() {
  const [params, navigate] = useSearchParams();
  const latest = useRef(params);
  useLayoutEffect(() => {
    latest.current = params;
  }, [params]);
  const update = (changes: Record<string, string | null>, replace = true) => {
    const next = new URLSearchParams(latest.current);
    for (const [name, value] of Object.entries(changes)) {
      if (value === null) next.delete(name);
      else next.set(name, value);
    }
    latest.current = next;
    navigate(next, { replace, preventScrollReset: true });
  };
  return { params, update };
}
