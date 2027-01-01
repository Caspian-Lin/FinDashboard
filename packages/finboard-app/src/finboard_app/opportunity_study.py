"""Bounded exploratory A-share studies shared by the Web and external harness."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields
from datetime import UTC, date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_app.opportunity_comparison import (
    attach_prior,
    capital_ledger,
    comparison,
    flat_period,
)
from finboard_app.opportunity_ranking import SCAN_RANKS
from finboard_app.opportunity_targets import (
    TARGET_BUDGET_LIMIT,
    CostModel,
    benchmark_openings,
    budget_case,
    compare_target_budgets,
    observed_progress,
    target_quote,
    target_review,
)
from finboard_app.single_account_metrics import attach_terms, enrich_single
from finboard_backtest.opportunities import (
    COST,
    POLICY,
    Plan,
    buy_cost,
    evaluate,
    features,
    independent,
    summary,
)
from finboard_backtest.opportunity_data import CLOCK, KINDS, Sample, Tape, Vector, eligible_stock
from finboard_backtest.single_rank import RankSignal
from finboard_backtest.strategy_spec.universe_precheck import name_at_decision
from finboard_data.releases import (
    RELEASE_MANIFEST_FILENAME,
    DatasetReleaseError,
    ReleaseCapabilityError,
    ResearchDatasetRelease,
    load_dataset_release,
)
from finboard_persistence.models import ResearchDatasetReleaseInstrumentModel as Instrument
from finboard_persistence.models import ResearchDatasetReleaseModel as Release

type Stock = Annotated[str, Field(pattern=r"^[0-9]{6}\.(SH|SZ)$")]
type Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")]
type Anchors = tuple[tuple[str, str], ...]
type Row = dict[str, Any]
CST = timezone(timedelta(hours=8))
BUSY = threading.BoundedSemaphore(2)
LOCK = threading.Lock()
PAGE = 80
ROUTE = "/research/opportunities"


class OpportunityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["evidence", "study", "scan", "target"] = "evidence"
    symbols: tuple[Stock, ...] = Field(default=(), max_length=20)
    as_of: date | None = None
    follow_until: date | Literal["latest"] | None = None
    follow_releases: tuple[Key, Key, Key] | None = None
    releases: tuple[Key, Key, Key] | None = None
    budget: int = Field(5000, ge=1, le=TARGET_BUDGET_LIMIT, strict=True)
    sessions: Literal[5, 10, 20] = 10
    target: int = Field(5, ge=1, le=30, strict=True)
    offset: int = Field(0, ge=0, le=100000, strict=True)
    entry_cents: int | None = Field(default=None, ge=1, le=100000000, strict=True)
    exit_cents: int | None = Field(default=None, ge=1, le=100000000, strict=True)
    cost_model: CostModel | None = None

    @model_validator(mode="after")
    def scope(self) -> OpportunityRequest:
        if self.mode == "target":
            if (
                self.entry_cents is None
                or self.cost_model is None
                or self.as_of
                or self.releases
                or self.sessions != 10
            ):
                raise ValueError("opportunity_target_scope")
        elif self.entry_cents is not None or self.exit_cents is not None or self.cost_model is not None:
            raise ValueError("opportunity_target_scope")
        if (self.mode == "study") != bool(self.symbols) or len(set(self.symbols)) != len(
            self.symbols
        ):
            raise ValueError("opportunity_symbols")
        if self.mode == "evidence" and (
            self.as_of
            or self.releases
            or (self.budget, self.sessions, self.target) != (5000, 10, 5)
        ):
            raise ValueError("opportunity_evidence_fixed")
        if self.follow_releases and not self.follow_until:
            raise ValueError("opportunity_follow_scope")
        if self.follow_until and (
            self.mode != "study"
            or not self.as_of
            or not self.releases
            or (isinstance(self.follow_until, date) and self.follow_until <= self.as_of)
        ):
            raise ValueError("opportunity_follow_scope")
        if self.offset and (self.mode != "scan" or not self.as_of or not self.releases):
            raise ValueError("opportunity_page_scope")
        return self


def single_report(study: str = "original", *, budget: int = 5000) -> Row:
    """Frozen read model. No mutable cache or work dispatched by a page view."""
    if budget != 5000:
        if study != "carry":
            raise ValueError("opportunity_unsupported_capital")
        account = capital_ledger(budget)
        attach_terms(account, account.pop("first_name"))
        account["comparison"] = comparison(str(budget))
        attach_prior(account)
        return account
    if study == "carry":
        filename, version = "single_carry_evidence.json", "single_carry_647_v1"
    elif study == "original":
        filename, version = "single_rank_evidence.json", "single_rank_647_v1"
    else:
        raise ValueError("opportunity_invalid_study")
    raw = Path(__file__).with_name(filename).read_text(encoding="utf-8")
    report: Row = json.loads(raw)
    if report["version"] != version or report["verified"] is not False:
        raise ValueError("opportunity_unexpected_single_report")
    enrich_single(report, raw, study)
    report["comparison"] = comparison(
        str(budget) if study == "carry" else "original", source=(filename, raw)
    )
    attach_prior(report)
    return report


def _large_move_page(offset: int, limit: int) -> Row:
    """Read the seven frozen screens without touching rankings, live accounts or data jobs."""
    raw = Path(__file__).with_name("large_move_evidence.json").read_text(encoding="utf-8")
    if hashlib.sha256(raw.encode()).hexdigest() != (
        "f6c5f3f6cc36a32ccf65d626eb0ef90c31e3c858d73aace3eedc6a95efb81129"
    ):
        raise ValueError("opportunity_large_move_checksum")
    data: Row = json.loads(raw)
    records = data["records"]
    extension = Path(__file__).with_name("large_move_flow.json").read_text(encoding="utf-8")
    if hashlib.sha256(extension.encode()).hexdigest() != (
        "3855fe452d917ae7decc0b36146cc22166afbb233396dd1c039401f36c7f37ab"
    ):
        raise ValueError("opportunity_large_flow_checksum")
    flow: Row = json.loads(extension)
    by_id = {r["id"]: r for r in flow.pop("records")}
    expanded = Path(__file__).with_name("large_move_50k.json").read_text(encoding="utf-8")
    if hashlib.sha256(expanded.encode()).hexdigest() != (
        "3a68ba1d76e4b10d434ea1c5873e1a5124d8799168a935a510682422ddd3fe57"
    ):
        raise ValueError("opportunity_large_capital_checksum")
    capital: Row = json.loads(expanded)
    larger = {r["id"]: r for r in capital["records"]}
    stop = offset + limit
    page = records[offset:stop]
    for record in page:
        record["capital_50000"] = larger[record["id"]]
        if extra := by_id.get(record["id"]):
            if extra.pop("base") != record["capped"]:
                raise ValueError("opportunity_large_flow_baseline")
            record["large_orders"] = extra
    return {
        **data,
        "records": page,
        "total": len(records),
        "large_order_source": flow,
        "large_order_source_50000": capital["large_order_source"],
        "next_offset": stop if stop < len(records) else None,
        "link": "https://github.com/Caspian-Lin/FinDashboard/blob/dev/docs/research/rounds/2026-12-18-large-move/report.md",
        "limitations": [
            "exploratory_used_history", "small_sample", "fixed_fee_assumptions",
            "overlapping_pairs_not_independent", "turnover_not_institutional_orders",
            "star_and_chinext_permission_required", "fixed_industries_2019q4",
            "unresolved_actions_in_diagnostics", "historical_flow_vintage_unknown",
            "order_size_does_not_identify_investor", "conditional_mean_not_calibrated",
        ],
    }


def _selective_page(offset: int, limit: int) -> Row:
    """Read the pinned low-frequency accounts. No market access or replay on this path."""
    raw = Path(__file__).with_name("selective_evidence.json").read_text(encoding="utf-8")
    if hashlib.sha256(raw.encode()).hexdigest() != (
        "773936b4328e06dfc23c9685f70b3fd213940228e72a5e4815f13b928fbce9d7"
    ):
        raise ValueError("opportunity_selective_checksum")
    data: Row = json.loads(raw)
    records = data.pop("records")
    stop = offset + limit
    for row in records[offset:stop]:
        row["comparison"] = comparison(
            "selective_" + row["id"], source=("selective_evidence.json", raw)
        )
    return {
        **data,
        "records": records[offset:stop],
        "total": len(records),
        "next_offset": stop if stop < len(records) else None,
        "link": "https://github.com/Caspian-Lin/FinDashboard/blob/dev/docs/research/rounds/2026-12-18-selective/report.md",
        "limitations": [
            "exploratory_used_history", "small_sample", "multiple_comparisons",
            "overlapping_pairs_not_independent", "historical_flow_vintage_unknown",
            "fixed_fee_assumptions", "fixed_industries_2019q4", "no_verified_signal",
        ],
    }


def selective_report() -> Row:
    """Public projection of the same bounded, immutable research records used by MCP."""
    data = _selective_page(0, 30)
    if data["next_offset"] is not None:
        raise ValueError("opportunity_selective_limit")
    records = []
    for row in data["records"]:
        summary = {k: row[k] for k in ("id", "name", "sessions", "comparison", "ledger_sha256")}
        for key in ("account", "early", "recent", "double_cost"):
            summary[key] = {
                k: row[key][k] for k in (
                    "start", "end", "signals", "completed", "profitable", "touched", "confirmed",
                    "net_20", "net_20_wilson", "total_return", "max_drawdown", "skipped", "open",
                )
            }
        records.append(summary)
    return {**data, "records": records}


def single_page(
    day: str | None = None, offset: int = 0, limit: int = 3, *, study: str = "original",
    budget: int | None = None, flat_interval: str | None = None,
) -> Row:
    if offset < 0 or offset > 10000 or not 1 <= limit <= 10 or (day and offset):
        raise ValueError("opportunity_single_page")
    if flat_interval is not None:
        if study != "carry" or day is not None:
            raise ValueError("opportunity_start_interval")
        return flat_period(
            5000 if budget is None else budget, flat_interval, offset=offset, limit=limit
        )
    if budget is not None and study not in ("carry", "original"):
        raise ValueError("opportunity_unsupported_capital")
    if study == "selective":
        if day is not None:
            raise ValueError("opportunity_selective_frozen")
        return _selective_page(offset, limit)
    if study == "large_move":
        if day is not None:
            raise ValueError("opportunity_large_move_frozen")
        return _large_move_page(offset, limit)
    data = single_report(study, budget=5000 if budget is None else budget)
    rows = data.pop("trades")
    curve = data.pop("equity")
    data.pop("validation")
    closed = [r for r in rows if r["status"] == "closed"]
    # Keep whole-account denominators even when the response shows one decision.
    data["outcomes"] = {
        "closed": len(closed),
        "symbols": len({t["top"][0]["symbol"] for t in closed}),
        "confirmed": sum(bool(t["confirmed"]) for t in closed),
        "confirmed_in_first_period": sum(
            bool(t["confirmed"]) and not t.get("extensions") for t in closed
        ),
        "net_at_least_target": sum(t["net"] >= data["target_pct"] / 100 for t in closed),
        "extended": sum(bool(t.get("extensions")) for t in closed),
    }
    params = {"mode": "single", "study": study}
    if budget is not None and budget != 5000:
        params["capital"] = str(budget)
    if day is not None:
        value = next((q["value"] for q in curve if q["day"] == day), None)
        if value is None:
            raise ValueError("opportunity_single_day")
        params["date"] = day
        rows = [r for r in rows if r["day"] == day]
        data["closing_equity"] = value
    rows.reverse()
    stop = offset + limit
    return {
        **data,
        "trades": rows[offset:stop],
        "total": len(rows),
        "next_offset": stop if stop < len(rows) else None,
        "link": ROUTE + "?" + urlencode(params),
    }


def evidence() -> Row:
    report: Row = json.loads(
        Path(__file__).with_name("opportunity_evidence.json").read_text(encoding="utf-8")
    )
    return {**report, "mode": "evidence", "verified": False, "link": ROUTE}


# The immutable checksum pins the kind. Re-read the indexed headers on every request.
_KINDS: dict[tuple[str, str], str] = {}


async def resolve(session: AsyncSession, q: OpportunityRequest) -> Anchors:
    # Project small release headers only. Never transfer entire market manifests over SQL.
    query = select(
        Release.release_id,
        Release.release_checksum,
        select(Instrument.release_id)
        .where(
            Instrument.release_id == Release.release_id,
            Instrument.code == CLOCK,
            Instrument.ready.is_(True),
        )
        .exists(),
    ).where(
        Release.quality_status.in_(("passed", "warnings")),
        Release.source == "tushare",
        Release.period == "1d",
        Release.adjustment == "none",
    )
    if q.releases:
        query = query.where(Release.release_id.in_(q.releases))
    if q.as_of:
        query = query.where(Release.start_date <= q.as_of, Release.end_date >= q.as_of)
    query = query.order_by(Release.end_date.desc())
    if not q.releases:
        # A narrow backfill with the same end date must not displace a broader
        # scan release or one covering the requested stocks. Never change dates
        # to improve coverage, and never change the caller's frozen identities.
        day = q.as_of if q.as_of is not None else Release.end_date
        # A one-day patch cannot supply even 21 calendar days. The actual
        # session count and remaining coverage are still checked in Sample.
        query = query.order_by((Release.start_date <= day - timedelta(days=20)).desc())
        if q.symbols:
            matched = (
                select(func.count(Instrument.code))
                .where(
                    Instrument.release_id == Release.release_id,
                    Instrument.code.in_(q.symbols),
                    Instrument.ready.is_(True),
                    Instrument.start_date <= day,
                    Instrument.end_date >= day,
                )
                .correlate(Release)
                .scalar_subquery()
            )
            query = query.order_by(
                matched.desc(), Release.published_at.desc(), Release.symbol_count.desc()
            )
        else:
            query = query.order_by(Release.symbol_count.desc(), Release.published_at.desc())
    query = query.order_by(Release.release_id)
    found: dict[str, tuple[str, str]] = {}
    # Stream a consistent set of headers. 64 is a fetch size, never the
    # number of releases beyond which a valid dataset disappears.
    stream = await session.stream(query.execution_options(yield_per=64))
    try:
        async for headers in stream.partitions(64):
            known = {(rid, digest): _KINDS.get((rid, digest)) for rid, digest, _ in headers}
            unknown = [rid for (rid, _), kind in known.items() if not kind]
            if unknown:
                kinds = await session.execute(
                    select(
                        Release.release_id,
                        Release.release_checksum,
                        Release.manifest["dataset_kind"].as_string(),
                    ).where(Release.release_id.in_(unknown))
                )
                for rid, digest, kind in kinds:
                    known[rid, digest] = kind or "bars"
                if len(_KINDS) + len(unknown) > 256:
                    _KINDS.clear()
                _KINDS.update({k: v for k, v in known.items() if v})
            for rid, digest, has_clock in headers:
                kind = known[rid, digest]
                if kind is not None and kind in KINDS and (kind != "bars" or has_clock):
                    found.setdefault(kind, (rid, digest))
            if len(found) == len(KINDS):
                break
    finally:
        await stream.close()
    if not all(k in found for k in KINDS):
        raise LookupError("opportunity_release_missing")
    result = tuple(found[k] for k in KINDS)
    if q.releases and tuple(k for k, _ in result) != q.releases:
        raise ValueError("opportunity_release_order")
    return result


@lru_cache(maxsize=4)
def _load(directory: Path, digest: str, stamp: int, size: int) -> ResearchDatasetRelease:
    # Recompute the manifest digest, then compare to the immutable DB record.
    if not 0 < size <= 64_000_000:
        raise ValueError("opportunity_manifest_size")
    rel = load_dataset_release(directory)
    if rel.release_id != directory.name or rel.release_checksum != digest:
        raise ValueError("opportunity_checksum_mismatch")
    return rel


def _release(root: Path, key: str, digest: str) -> ResearchDatasetRelease:
    folder = (root / key).resolve(strict=True)
    if folder.parent != root or folder.name != key:
        raise ValueError("opportunity_invalid_path")
    manifest = (folder / RELEASE_MANIFEST_FILENAME).resolve(strict=True)
    if manifest.parent != folder:
        raise ValueError("opportunity_invalid_path")
    stat = manifest.stat()
    with LOCK:
        return _load(folder, digest, stat.st_mtime_ns, stat.st_size)


def number(value: float) -> float | None:
    return float(value) if math.isfinite(value) else None


def _review(
    t: Tape, p: Plan, rule: str, *, scan: bool, openings: Vector | None = None
) -> Row | None:
    f = features(t, p)
    flags = f.mask(rule)
    if scan and not flags[-1]:
        return None
    selected = independent(np.flatnonzero(flags), p.sessions)
    hit = bool(len(selected) and selected[-1] == len(t.days) - 1)
    if scan and not hit:
        return None
    price = t.close[-1]
    one_lot = float(buy_cost(t.close[-1:] * 100)[0])
    failures = {
        "history": not (t.eligible[-1] and np.isfinite(f.risk[-1])),
        "price": not price >= 3,
        "budget": not one_lot <= p.budget,
        "pe": not 0 < t.pe[-1] <= (40 if rule == "A" else 25),
        "pb": not 0 < t.pb[-1] <= 5,
        "turnover": not 0.002 <= t.turnover[-1] <= 0.10,
        "return": not f.ret5[-1] <= (-0.08 if rule == "C" else -0.05) + 1e-12,
        "risk": rule != "A" and not f.risk[-1] <= 0.025,
        "overlap": bool(flags[-1] and not hit),
    }
    scored = evaluate(t, selected, p)
    result: Row = {
        "symbol": t.symbol,
        "matched": hit,
        "blocked_by": [k for k, v in failures.items() if v],
        "price": number(price),
        "one_lot": number(one_lot),
        "ret5": number(f.ret5[-1]),
        "risk": number(f.risk[-1]),
        "pe": number(t.pe[-1]),
        "pb": number(t.pb[-1]),
        "turnover": number(t.turnover[-1]),
        "history": summary(scored),
        "examples": [],
    }
    if scan:
        return result

    result["target_review"] = target_review(t.days, scored, p.target, openings, budget=p.budget)
    if hit:
        result["flat_open"] = target_quote(
            entry_cents=round(float(price) * 100),
            budget=p.budget,
            target=p.target,
            cost_model="screen",
        )

    # Paired counterfactuals for this stock, never substituted for the market-wide evidence.
    closed = scored["status"] == "closed"
    result["hold_win_rate"] = float((scored["hold"][closed] > 0).mean()) if closed.any() else None
    controls = independent(np.flatnonzero(f.base & ~flags), p.sessions)
    result["other_days"] = summary(evaluate(t, controls, p))
    adverse = []
    for index in np.flatnonzero(scored["path"]):
        start = int(selected[index]) + 1
        low = t.low[start : start + p.sessions]
        if (
            np.isfinite(low)
            & (low > 0)
            & (low <= t.opening[start : start + p.sessions])
            & (low <= t.close[start : start + p.sessions])
        ).all():
            adverse.append(float(low.min() / scored["entry"][index] - 1))
    result["adverse_paths"] = len(adverse)
    result["worst_excursion"] = min(adverse, default=None)

    def session(i: int) -> str | None:
        return str(t.days[i]) if i >= 0 else None

    for j in range(len(selected) - 1, max(-1, len(selected) - 6), -1):
        day = selected[j]
        sale = int(scored["exit"][j])
        entry = number(scored["entry"][j])
        result["examples"].append(
            {
                "day": session(day),
                "status": str(scored["status"][j]),
                "observed": observed_progress(t, scored, j, p),
                "entry": entry,
                "entry_day": session(day + 1) if entry is not None else None,
                "shares": int(scored["shares"][j]),
                "target": number(scored["target"][j]),
                "touch": session(scored["touch"][j]),
                "confirmation": session(scored["confirm"][j]),
                "exit_day": session(sale),
                "exit_price": number(t.opening[sale]) if sale >= 0 else None,
                "net": number(scored["net"][j]),
                "hold": number(scored["hold"][j]),
                **budget_case(scored, j, p),
            }
        )
    return result


def _follow(t: Tape, updated: Tape, p: Plan) -> Row:
    # No hindsight substitution, including changed calendars, corporate actions or restatements.
    n = len(t.days)
    if updated.symbol != t.symbol or len(updated.days) <= n:
        raise ValueError("opportunity_no_new_sessions")
    for field in fields(Tape):
        if field.name == "symbol":
            continue
        if not np.array_equal(
            getattr(t, field.name), getattr(updated, field.name)[:n], equal_nan=True
        ):
            raise ValueError("opportunity_history_drift")
    event = evaluate(updated, np.array([n - 1]), p)

    def session(key: str) -> str | None:
        d = int(event[key][0])
        return str(updated.days[d]) if d >= 0 else None

    return {
        "status": str(event["status"][0]),
        "observed": observed_progress(updated, event, 0, p),
        "entry": number(event["entry"][0]),
        "shares": int(event["shares"][0]),
        "target": number(event["target"][0]),
        "exit_day": session("exit"),
        "touch": session("touch"),
        "confirmation": session("confirm"),
        "net": number(event["net"][0]),
        "hold": number(event["hold"][0]),
        **budget_case(event, 0, p),
    }


def inspect_sample(
    sample: Sample, q: OpportunityRequest, rule: str, future: Sample | None = None
) -> Row:
    plan = Plan(q.budget, q.sessions, q.target)
    end = str(sample.days[-1])
    scan = q.mode == "scan"
    universe = (
        sorted(s.code for s in sample.bars.instruments if eligible_stock(s))
        if scan
        else list(q.symbols)
    )
    stocks = universe[q.offset : q.offset + PAGE]
    hits: list[RankSignal] = []
    invalid_rank = False
    rows: list[Row] = []
    missing: list[str] = []
    rid = sample.bars.release_id
    openings = None if scan else benchmark_openings(sample)

    def review(code: str) -> tuple[Tape | None, Row | None]:
        try:
            tape = sample.read(code)
        except (DatasetReleaseError, ValueError) as exc:
            if str(exc) == "opportunity_main_board_only" or isinstance(exc, ReleaseCapabilityError):
                return None, None
            raise
        row = _review(tape, plan, rule, scan=scan, openings=openings)
        return tape, row

    # Map preserves page order. Thread count and input batch are both capped.
    if scan and len(stocks) > 1:
        with ThreadPoolExecutor(max_workers=3) as pool:
            reviews = list(pool.map(review, stocks))
    else:
        reviews = [review(code) for code in stocks]
    for code, (tape, row) in zip(stocks, reviews, strict=True):
        if tape is None:
            missing.append(code)
            continue
        if row:
            name, exact = name_at_decision(sample.bars.instrument(code), date.fromisoformat(end))
            row["name"] = name if exact else None
            row["link"] = "/research/symbol?" + urlencode(
                {"symbol": code, "date": end, "release": rid}
            )
            if scan:
                hi, lo = float(tape.high[-1]), float(tape.low[-1])
                if not 0 < lo <= row["price"] <= hi or not math.isfinite(hi):
                    invalid_rank = True
                else:
                    hits.append(
                        RankSignal(
                            code,
                            row["link"],
                            row["price"],
                            {
                                "value": -row["pe"],
                                "quality": row["pb"] / row["pe"],
                                "defense": -row["risk"],
                                "quiet": -row["turnover"],
                                "recover": (row["price"] - lo) / (hi - lo) if hi > lo else 0.5,
                            },
                        )
                    )
            if future is not None and row["matched"]:
                row["follow"] = _follow(tape, future.read(code), plan)
                row.pop("flat_open", None)
            rows.append(row)
    releases = [sample.bars, sample.metrics, sample.execution]
    keys = [r.release_id for r in releases]
    params = {
        "date": end,
        "symbols": ",".join(q.symbols),
        "releases": ",".join(keys),
        "mode": q.mode,
        "sessions": str(q.sessions),
        "target": str(q.target),
        "offset": str(q.offset),
    }
    offset = q.offset + len(stocks)
    signature = {
        "policy": POLICY,
        "rule": rule,
        "date": end,
        "plan": [q.budget, q.sessions, q.target],
        "cost": COST,
        "anchors": [(r.release_id, r.release_checksum) for r in releases],
        "symbols": stocks,
        "matched": [item["symbol"] for item in rows if item["matched"]],
        "missing": missing,
    }
    receipt = hashlib.sha256(
        json.dumps(signature, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    follow_refs = [future.bars, future.metrics, future.execution] if future else []
    if future:
        params["through"] = str(future.days[-1])
        params["follow"] = ",".join(r.release_id for r in follow_refs)
    extra: Row = {}
    if scan and rule == "C":
        key = hashlib.sha256(
            json.dumps(
                [POLICY, rule, end, signature["anchors"], signature["plan"], universe]
            ).encode()
        ).hexdigest()
        extra["ranking"] = SCAN_RANKS.record(
            key,
            offset=q.offset,
            total=len(universe),
            size=PAGE,
            scanned=len(stocks),
            hits=hits,
            incomplete=bool(missing) or invalid_rank,
        )
    return {
        **extra,
        "receipt": receipt,
        "follow_until": str(future.days[-1]) if future else None,
        "follow_releases": [r.release_id for r in follow_refs],
        "follow_checksums": [r.release_checksum for r in follow_refs],
        "mode": q.mode,
        "policy": POLICY,
        "rule": rule,
        "as_of": end,
        "start": str(sample.days[0]),
        "releases": keys,
        "quality": [r.quality_status.value for r in releases],
        "checksums": [r.release_checksum for r in releases],
        "cost": COST,
        "verified": False,
        "rows": rows,
        "missing": missing,
        "scanned": len(stocks),
        "total": len(universe),
        "next_offset": offset if offset < len(universe) else None,
        "plan": {"budget": q.budget, "sessions": q.sessions, "target": q.target},
        "link": ROUTE + "?" + urlencode(params),
        "budget_in_link": False,
    }


def study(
    q: OpportunityRequest, anchors: Anchors, now: datetime, following: Anchors | None = None
) -> Row:
    if not BUSY.acquire(blocking=False):
        raise RuntimeError("opportunity_busy")
    try:
        root = Path(os.getenv("FINBOARD_DATA_RELEASE_ROOT", "data_releases")).resolve(strict=True)
        releases = tuple(_release(root, *pair) for pair in anchors)
        end = q.as_of or min(r.end_date for r in releases)
        if end > now.date() or (end == now.date() and now.hour < 17):
            raise ValueError("opportunity_not_available")
        sample = Sample.prepare(root, releases, end)
        future = None
        if following:
            more = tuple(_release(root, *pair) for pair in following)
            through = (
                q.follow_until
                if isinstance(q.follow_until, date)
                else min(r.end_date for r in more)
            )
            if through > now.date() or (through == now.date() and now.hour < 17):
                raise ValueError("opportunity_not_available")
            if through <= end:
                raise ValueError("opportunity_no_new_sessions")
            future = Sample.prepare(root, more, through)
        row = inspect_sample(sample, q, evidence()["selected"], future)
        row["age_days"] = (now.date() - end).days
        return row
    except (DatasetReleaseError, OSError, KeyError, TypeError) as exc:
        raise ValueError("opportunity_release_integrity") from exc
    finally:
        BUSY.release()


async def opportunities(session: AsyncSession, q: OpportunityRequest) -> Row:
    if q.mode == "target":
        if q.entry_cents is None or q.cost_model is None:
            raise ValueError("opportunity_target_scope")
        return compare_target_budgets(
            entry_cents=q.entry_cents, budget=q.budget, target=q.target, cost_model=q.cost_model,
            exit_cents=q.exit_cents,
        )
    if q.mode == "evidence":
        return evidence()
    anchors = await resolve(session, q)
    following = None
    if q.follow_until:
        following = await resolve(
            session,
            q.model_copy(
                update={
                    "releases": q.follow_releases,
                    "as_of": q.follow_until if isinstance(q.follow_until, date) else None,
                }
            ),
        )
    return await asyncio.to_thread(study, q, anchors, datetime.now(UTC).astimezone(CST), following)
