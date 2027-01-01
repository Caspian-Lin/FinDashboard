import { useMemo } from "react";
import { useLocation } from "react-router-dom";

/** Never derive a review request, capital or return path from a shared data URL. */
export function reviewState(value: unknown) {
  if (!value || typeof value !== "object") return null;
  const { opportunity, budget, account } = value as Record<string, unknown>;
  if (typeof opportunity !== "string" || !/^\/research\/opportunities\?[^#\r\n]*$/.test(opportunity)) return null;
  if (budget != null && (typeof budget !== "number" || !Number.isInteger(budget) || budget < 1 || budget > 500_000)) return null;
  return {
    opportunity,
    ...(typeof budget === "number" ? { budget } : {}),
    ...(typeof account === "string" ? { account } : {}),
  };
}

export function useReviewState() {
  const { state } = useLocation();
  return useMemo(() => reviewState(state), [state]);
}
