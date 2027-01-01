import { useLayoutEffect, useRef } from "react";
import { useNavigationType, useSearchParams } from "react-router-dom";

/** Merge rapid edits before BrowserRouter's pending transition reaches every control. */
export function useReviewParams() {
  const [params, navigate] = useSearchParams();
  const action = useNavigationType();
  const pending = useRef<URLSearchParams | null>(null);
  useLayoutEffect(() => {
    // An intermediate render may commit between two controls. It cannot
    // acknowledge the next navigation. Only the matching URL or Back can.
    if (action === "POP" || params.toString() === pending.current?.toString()) {
      pending.current = null;
    }
  }, [action, params]);
  const update = (changes: Record<string, string | null>, replace = true) => {
    const next = new URLSearchParams(pending.current ?? params);
    for (const [name, value] of Object.entries(changes)) {
      if (value === null) next.delete(name);
      else next.set(name, value);
    }
    pending.current = next;
    navigate(next, { replace, preventScrollReset: true });
  };
  return { params, update };
}
