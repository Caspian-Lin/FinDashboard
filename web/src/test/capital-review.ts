export function capitalReview(runId: string, start: string, end: string, checksum: string | null) {
  const common = { feasible: 1, blocked: 1, minimum_lot: 0, resolved_vs_lowest: 0, additional_vs_lowest: 0,
    mean_cash_utilization: 0.87, mean_estimated_costs: 28.8,
    first_blocked: { day: end, minimum_lot: false, example: "600010.SH", unfillable_count: 1 } };
  return {
    schema_version: "capital_review_v1", run_id: runId, start, end,
    provenance: { status: "completed", result_checksum: checksum },
    basis: "archived_targets_from_cash", averages: "feasible_decisions_only",
    assessed: 2, decisions: 4, missing: 1, inconsistent: 1, undated_in_run: 1,
    tiers: [
      { ...common, tier: "100k", capital: 100000, minimum_lot: 1,
        first_blocked: { ...common.first_blocked, day: start, minimum_lot: true } },
      { ...common, tier: "200k", capital: 200000, blocked: 0, feasible: 2, resolved_vs_lowest: 1, first_blocked: null },
      { ...common, tier: "500k", capital: 500000, resolved_vs_lowest: 1, additional_vs_lowest: 1 },
    ],
  };
}
