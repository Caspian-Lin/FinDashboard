"""Summarize archived sizing checks. No sizing, execution or ledger mutation."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_app.research_diagnostics import MAX_POINTS, bounded_read
from finboard_backtest.portfolio.contracts import CAPITAL_TIERS

type Row = dict[str, Any]
_TIERS = tuple(sorted(CAPITAL_TIERS, key=lambda t: CAPITAL_TIERS[t].total_capital))


# Project a fixed number of bounded scalar values before crossing the SQL boundary.
# The ledger, complete reasons, full symbol lists and order arrays never leave SQL.
# The decision index also accounts for archived dates missing the sizing stage.
_PROJECTION = text("""
    WITH ids AS MATERIALIZED (
        SELECT decision_id,
            coalesce(min(id) FILTER (WHERE stage='fills'),
                     min(id) FILTER (WHERE stage='orders'),
                     min(id) FILTER (WHERE stage='universe')) AS calendar_id,
            min(id) FILTER (WHERE stage='capital_feasibility') AS tier_id,
            count(*) FILTER (WHERE stage='capital_feasibility') AS entries
        FROM research_run_artifacts
        WHERE run_id=:run_id AND decision_id IS NOT NULL
        GROUP BY decision_id
    ), decisions AS MATERIALIZED (
        SELECT ids.*,left(coalesce(d.payload->>'business_date', c.payload->>'business_date'),11) AS day,
               left(c.payload->>'business_date',11) AS tier_day
        FROM ids
        LEFT JOIN research_run_artifacts d ON d.id=ids.calendar_id
        LEFT JOIN research_run_artifacts c ON c.id=ids.tier_id
    ), page AS MATERIALIZED (
        SELECT * FROM decisions
        WHERE day IS NULL OR day !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' OR day BETWEEN :start AND :end
        ORDER BY day,decision_id LIMIT :row_limit
    )
    SELECT page.decision_id,page.day,page.tier_day,page.entries,c.checksum,
           (SELECT json_agg(json_build_object(
              'tier',left(t->>'tier',8),
              'capital',CASE WHEN length(t->>'capital')<=40 THEN t->>'capital' END,
              'feasible',CASE WHEN json_typeof(t->'feasible')='boolean' THEN t->'feasible' END,
              'utilization',CASE WHEN length(t->>'cash_utilization')<=40 THEN t->>'cash_utilization' END,
              'cost',CASE WHEN length(t->>'estimated_costs')<=40 THEN t->>'estimated_costs' END,
              'input',CASE WHEN json_typeof(t->'input_checksum')='string'
                  AND length(t->>'input_checksum')<=128 THEN t->>'input_checksum' END,
              'minimum',CASE WHEN json_typeof(t->'reasons')='array' THEN
                  CASE WHEN json_array_length(t->'reasons')>0 THEN EXISTS(
                     SELECT 1 FROM json_array_elements_text(t->'reasons') reason
                     WHERE reason LIKE '%最小交易单位超过目标资金%'
                  ) END END,
              'unfilled',CASE WHEN json_typeof(t->'unfillable_symbols')='array'
                  THEN json_array_length(t->'unfillable_symbols') END,
              'sample',left(t->'unfillable_symbols'->>0,33)
           )) FROM json_array_elements(
              CASE WHEN json_typeof(c.payload->'tiers')='array' THEN
                CASE WHEN json_array_length(c.payload->'tiers')=3 THEN c.payload->'tiers' END
              END
           ) t) AS tiers
    FROM page LEFT JOIN research_run_artifacts c ON c.id=page.tier_id
    ORDER BY page.day,page.decision_id
""")


def _read_tiers(row: Mapping[str, Any]) -> dict[str, Row] | None:
    tiers = row["tiers"]
    if (
        row["entries"] != 1
        or row["tier_day"] != row["day"]
        or not tiers
        or len(tiers) != len(_TIERS)
    ):
        return None
    indexed = {t["tier"]: t for t in tiers}
    if set(indexed) != set(_TIERS) or len({t["input"] for t in tiers}) != 1:
        return None
    for tier, t in indexed.items():
        if (
            not t["input"]
            or not t["input"].strip()
            or type(t["feasible"]) is not bool
            or type(t["minimum"]) is not bool
            or t["unfilled"] is None
            or (t["feasible"] and (t["unfilled"] or t["minimum"]))
        ):
            return None
        try:
            capital = float(t["capital"])
            utilization = float(t["utilization"])
            cost = float(t["cost"])
        except (TypeError, ValueError, OverflowError):
            return None
        if (
            capital != CAPITAL_TIERS[tier].total_capital
            or not math.isfinite(utilization)
            or not 0 <= utilization <= 1.000001
            or not math.isfinite(cost)
            or cost < 0
            or cost > capital
        ):
            return None
    return indexed


def _empty(tier: str) -> Row:
    return {
        "tier": tier,
        "capital": CAPITAL_TIERS[tier].total_capital,
        "feasible": 0,
        "blocked": 0,
        "minimum_lot": 0,
        "resolved_vs_lowest": 0,
        "additional_vs_lowest": 0,
        "first_blocked": None,
        "utilization_total": 0.0,
        "cost_total": 0.0,
    }


def _consume(result: dict[str, Row], issues: Counter[str], row: Mapping[str, Any]) -> None:
    try:
        if date.fromisoformat(row["day"]).isoformat() != row["day"]:
            raise ValueError("unknown_date")
    except (ValueError, TypeError):
        issues["unknown_date"] += 1
        return
    if row["entries"] == 0:
        issues["missing"] += 1
        return
    batch = _read_tiers(row)
    if not batch:
        issues["inconsistent"] += 1
        return
    baseline = batch[_TIERS[0]]["feasible"]
    for tier, item in batch.items():
        counters = result[tier]
        if item["feasible"]:
            counters["feasible"] += 1
            counters["resolved_vs_lowest"] += int(not baseline)
            counters["utilization_total"] += float(item["utilization"])
            counters["cost_total"] += float(item["cost"])
        else:
            counters["blocked"] += 1
            counters["minimum_lot"] += int(item["minimum"])
            counters["additional_vs_lowest"] += int(baseline)
            if counters["first_blocked"] is None:
                symbol = item["sample"]
                counters["first_blocked"] = {
                    "day": row["day"],
                    "decision_id": row["decision_id"],
                    "checksum": row["checksum"],
                    "minimum_lot": item["minimum"],
                    "unfillable_count": item["unfilled"],
                    "example": symbol
                    if symbol and re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", symbol)
                    else None,
                }


async def capital_review(session: AsyncSession, *, run_id: str, first: date, last: date) -> Row:
    """Each matched decision contributes once to all three tiers or to none."""
    result = {tier: _empty(tier) for tier in _TIERS}
    issues: Counter[str] = Counter()
    async with bounded_read(session):
        info = (
            (
                await session.execute(
                    text("""
            SELECT status,manifest_checksum,result_checksum
            FROM research_runs WHERE run_id=:id
        """),
                    {"id": run_id},
                )
            )
            .mappings()
            .one_or_none()
        )
        if info is None:
            raise LookupError("research_run_not_found")
        if info["status"] != "completed":
            raise ValueError("capital_requires_completed_run")
        args = {
            "run_id": run_id,
            "start": str(first),
            "end": str(last),
            "row_limit": MAX_POINTS + 1,
        }
        rows = await session.stream(_PROJECTION, args, execution_options={"yield_per": 32})
        try:
            count = 0
            async for row in rows.mappings():
                count += 1
                if count > MAX_POINTS:
                    raise ValueError("payload_too_large: capital review exceeds 10000 decisions")
                _consume(result, issues, dict(row))
        finally:
            await rows.close()
    assessed = count - sum(issues.values())
    for stats in result.values():
        n = stats["feasible"]
        util = stats.pop("utilization_total")
        costs = stats.pop("cost_total")
        stats["mean_cash_utilization"] = util / n if n else None
        stats["mean_estimated_costs"] = costs / n if n else None
    return {
        "schema_version": "capital_review_v1",
        "run_id": run_id,
        "start": str(first),
        "end": str(last),
        "provenance": dict(info),
        "decisions": count - issues["unknown_date"],
        "assessed": assessed,
        "missing": issues["missing"],
        "inconsistent": issues["inconsistent"],
        "undated_in_run": issues["unknown_date"],
        "tiers": list(result.values()) if assessed else [],
        "basis": "archived_targets_from_cash",
        "averages": "feasible_decisions_only",
    }
