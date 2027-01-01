"""Read-only re-ranking of a cash-only account against local releases."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_app.opportunity_comparison import CAPITALS, prior_outcomes
from finboard_app.opportunity_ranking import RankingCache
from finboard_app.opportunity_study import (
    BUSY,
    CST,
    PAGE,
    Anchors,
    Key,
    OpportunityRequest,
    Row,
    _release,
    resolve,
    single_report,
)
from finboard_app.single_account_metrics import entry_reference
from finboard_backtest.opportunity_data import Sample, eligible_stock
from finboard_backtest.single_account import INITIAL
from finboard_backtest.single_durability import income_rule, income_signals, minimum_yield
from finboard_backtest.single_market import ANCHORS, assemble_market
from finboard_backtest.strategy_spec.universe_precheck import name_at_decision
from finboard_data.releases import DatasetReleaseError
from finboard_persistence.models import ResearchDatasetReleaseModel as Release

POLICY = "income_continuity_647_v1"
RANKING = RankingCache(income_rule(), policy=POLICY, minimum=5)


class CarryScan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    as_of: date | None = None
    budget: int = Field(default=int(INITIAL), strict=True)
    releases: tuple[Key, Key, Key, Key] | None = None
    offset: int = Field(0, ge=0, lt=10000, strict=True)

    @model_validator(mode="after")
    def page(self) -> CarryScan:
        if self.budget not in CAPITALS:
            raise ValueError("opportunity_unsupported_capital")
        if self.offset and (self.offset % PAGE or not self.releases or self.as_of is None):
            raise ValueError("opportunity_page_scope")
        if self.releases and len(set(self.releases)) != 4:
            raise ValueError("opportunity_release_order")
        return self


async def resolve_carry(session: AsyncSession, q: CarryScan) -> Anchors:
    anchors = await resolve(
        session,
        OpportunityRequest(
            mode="scan",
            as_of=q.as_of,
            releases=q.releases[:3] if q.releases else None,
            budget=q.budget,
            sessions=20,
            target=5,
            offset=q.offset,
        ),
    )
    # Corporate actions are published separately with mixed source identity.
    query = select(Release.release_id, Release.release_checksum).where(
        Release.quality_status.in_(("passed", "warnings")),
        Release.manifest["dataset_kind"].as_string() == "corporate_actions",
        Release.source.in_(("mixed", "tushare")),
        Release.period == "1d",
        Release.adjustment == "none",
    )
    if q.releases:
        query = query.where(Release.release_id == q.releases[3])
    if q.as_of:
        query = query.where(Release.start_date <= q.as_of, Release.end_date >= q.as_of)
    actions = (
        await session.execute(
            query.order_by(
                Release.end_date.desc(),
                Release.published_at.desc(),
                Release.symbol_count.desc(),
                Release.release_id,
            ).limit(1)
        )
    ).first()
    if actions is None:
        raise LookupError("opportunity_corporate_release_missing")
    return (*anchors, (actions[0], actions[1]))


def rank_page(root: Path, q: CarryScan, anchors: Anchors, now: datetime) -> Row:
    releases = tuple(_release(root, *pair) for pair in anchors)
    end = q.as_of or min(r.end_date for r in releases)
    if end > now.date() or (end == now.date() and now.hour < 17):
        raise ValueError("opportunity_not_available")
    sample = Sample.prepare(root, releases[:3], end)
    actions = releases[3]
    if (
        actions.dataset_kind.value != "corporate_actions"
        or actions.source not in {"tushare", "mixed"}
        or actions.period.value != "1d"
        or actions.adjustment != "none"
        or not actions.is_usable
        or end > actions.end_date
        or actions.start_date > date(end.year - 3, 1, 31)
    ):
        raise ValueError("opportunity_corporate_coverage")
    universe = sorted(s.code for s in sample.bars.instruments if eligible_stock(s))
    if not q.offset < len(universe) <= 10000 or len(universe) != len(set(universe)):
        raise ValueError("opportunity_scan_universe")
    stocks = universe[q.offset : q.offset + PAGE]
    market = assemble_market(sample, actions, stocks)
    try:
        floor = minimum_yield(market, end.year)
    except ValueError as exc:
        raise ValueError("opportunity_dividend_history") from exc
    hits = income_signals(market, len(market.days) - 1, floor, q.budget, 1, sample.bars.release_id)
    # Preserve legacy receipts at ¥5,000. Pages from other balances must never interleave.
    identity: list[object] = [POLICY, anchors, str(end), universe]
    if q.budget != INITIAL:
        identity.append(q.budget)
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    ranking = RANKING.record(
        key, offset=q.offset, total=len(universe), size=PAGE, scanned=len(stocks), hits=hits
    )
    if ranking["complete"] and ranking["top"]:
        first = ranking["top"][0]
        name, exact = name_at_decision(sample.bars.instrument(first["symbol"]), end)
        ranking["reference"] = entry_reference(
            first, q.budget, income_rule().target, name=name if exact else None
        )
        ranking["prior"] = (
            prior_outcomes(single_report("carry", budget=q.budget), end, first["symbol"])
            if dict(anchors) == ANCHORS
            else {"status": "different_releases"}
        )
    offset = q.offset + len(stocks)
    return {
        "policy": POLICY,
        "as_of": str(end),
        "age_days": (now.date() - end).days,
        "budget": float(q.budget),
        "empty_start": True,
        "verified": False,
        "scanned": len(stocks),
        "total": len(universe),
        "next_offset": offset if offset < len(universe) else None,
        "releases": [k for k, _ in anchors],
        "checksums": [digest for _, digest in anchors],
        "quality": [r.quality_status.value for r in releases],
        "receipt": key,
        "ranking": ranking,
    }


def _scan(q: CarryScan, anchors: Anchors, now: datetime) -> Row:
    if not BUSY.acquire(blocking=False):
        raise RuntimeError("opportunity_busy")
    try:
        root = Path(os.getenv("FINBOARD_DATA_RELEASE_ROOT", "data_releases")).resolve(strict=True)
        return rank_page(root, q, anchors, now)
    except (DatasetReleaseError, OSError, KeyError, TypeError) as exc:
        raise ValueError("opportunity_release_integrity") from exc
    finally:
        BUSY.release()


async def scan_carry(session: AsyncSession, q: CarryScan) -> Row:
    anchors = await resolve_carry(session, q)
    return await asyncio.to_thread(_scan, q, anchors, datetime.now(UTC).astimezone(CST))
