"""Read-only, same-window comparisons for research and exploratory reports (#657)."""

from __future__ import annotations

import asyncio
import math
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Any, Literal

import pyarrow as pa
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_app.capital_diagnostics import capital_review
from finboard_app.cash_reference import CASH_VERSION, cash_returns
from finboard_app.research_diagnostics import (
    MAX_POINTS,
    bounded_read,
    equity_points,
    frozen_input,
    interval_metrics,
    interval_report,
)
from finboard_backtest.data_catalog.symbol import _table
from finboard_backtest.data_catalog.symbol_sources import (
    SHANGHAI,
    _headers,
    _instrument,
    artifact,
    instant,
)
from finboard_backtest.metrics import total_return
from finboard_backtest.research_run.contracts import manifest_from_json
from finboard_backtest.research_run.window import research_window
from finboard_data.cache import _normalise_timestamp
from finboard_data.releases import DatasetReleaseError, d1_available_at
from finboard_persistence.models import BacktestRunModel, ResearchRunModel
from finboard_shared.models import Symbol
from finboard_shared.types import BarPeriod, Market

type Row = dict[str, Any]
type Curve = list[tuple[date, Decimal]]
type IntervalView = Literal["full", "performance", "capital"]


@dataclass(frozen=True)
class Benchmark:
    source: str | None
    values: dict[date, Decimal]
    symbol: str | None = None
    release_id: str | None = None
    checksum: str | None = None
    reason: str | None = None

    def metadata(self) -> Row:
        return {
            "status": "partial" if self.reason and self.values else (
                "available" if self.values else "unavailable"
            ),
            "source": self.source, "symbol": self.symbol, "release_id": self.release_id,
            "release_checksum": self.checksum, "reason": self.reason,
            "observations": len(self.values),
        }


def _period(
    curve: Curve, initial: Decimal, start: date, end: date, benchmark: Benchmark,
) -> Row:
    requested = {"requested_start": start.isoformat(), "requested_end": end.isoformat()}
    dates = [day for day, _ in curve if start <= day <= end]
    if not dates:
        return {**requested, "status": "unsupported", "reason": "empty_equity_window"}
    try:
        row = interval_metrics(curve, start, end, initial)
    except (ArithmeticError, ValueError):
        return {**requested, "status": "unsupported", "reason": "invalid_equity"}
    anchor = date.fromisoformat(row["anchor_date"])
    if anchor == dates[-1]:
        return {**requested, "status": "unsupported", "reason": "insufficient_observations"}
    if anchor != dates[0]:
        dates.insert(0, anchor)
    # A gap can also straddle the year-end. Check the tail up to the last
    # archived valuation, preserving a legitimately partial final year.
    tail = min(end, curve[-1][0])
    if (tail - dates[-1]).days > 14 or any((b - a).days > 14 for a, b in pairwise(dates)):
        return {**requested, "status": "unsupported", "reason": "equity_calendar_gap"}
    try:
        row["cash_returns"] = cash_returns(anchor, dates[-1])
    except (ValueError, OSError):
        row["cash_returns"] = {"demand": None, "treasury": None}
        row["cash_reason"] = "cash_reference_unavailable"
    if all(day in benchmark.values for day in dates):
        series = [(day, benchmark.values[day]) for day in dates]
        reference = total_return(series)
        row.update(benchmark_return=reference, excess_return=row["net_return"] - reference)
    else:
        row.update(benchmark_return=None, excess_return=None)
    return row


def _anniversary(day: date, years: int) -> date:
    year = day.year - years
    return day.replace(year=year, day=min(day.day, monthrange(year, day.month)[1]))


def period_performance(
    curve: Curve,
    initial: Decimal,
    start: date,
    end: date,
    benchmark: Benchmark,
    *,
    yearly: bool = True,
) -> Row:
    """Anchor each period to the preceding observation, preserving account continuity."""
    if start > end or end.year - start.year >= 100:
        raise ValueError("invalid_performance_window")
    if len(curve) > MAX_POINTS or any(a[0] >= b[0] for a, b in pairwise(curve)):
        raise ValueError("invalid_equity_calendar")
    period = _period(curve, initial, start, end, benchmark)
    years = [
        _period(curve, initial, max(start, date(y, 1, 1)), min(end, date(y, 12, 31)), benchmark)
        for y in range(start.year, end.year + 1)
    ] if yearly else []
    latest = max((day for day, _ in curve if start <= day <= end), default=None)

    def trailing(offset: int) -> Row:
        # (anniversary, end] uses the last recorded close at or before the
        # anniversary. Never label a shorter available window as a full year.
        short = {"status": "unsupported", "reason": "short_history"}
        if latest is None or latest.year <= offset + 1:
            return short
        lower = _anniversary(latest, offset + 1)
        upper = _anniversary(latest, offset)
        # The day after an anniversary can be a non-trading day. Only a
        # missing anchor or an excluded valuation shortens the actual window.
        if lower < curve[0][0] or any(lower < day < start for day, _ in curve):
            return short
        return _period(curve, initial, lower + timedelta(days=1), upper, benchmark)

    return {
        "schema_version": "performance_v1",
        "cash_reference": CASH_VERSION,
        "period": period,
        "years": years,
        "trailing_12m": trailing(0),
        "previous_12m": trailing(1),
        "benchmark": benchmark.metadata(),
    }


def backtest_chart_point(item: Row) -> Row:
    """Project damaged benchmark prices as gaps without altering the stored point."""
    raw = item.get("benchmark")
    if raw is None:
        return item
    try:
        price = float(raw)
    except (ArithmeticError, TypeError, ValueError):
        price = math.nan
    if isinstance(raw, bool) or not 0 < price < math.inf:
        return {**item, "benchmark": None}
    return item if isinstance(raw, (int, float)) else {**item, "benchmark": price}


def backtest_performance(row: BacktestRunModel) -> Row:
    """Use full archived points before transport downsampling. Never fetch new bars."""
    if len(row.equity_curve or []) > MAX_POINTS:
        return {"status": "unsupported", "reason": "equity_point_limit"}
    try:
        curve: Curve = []
        prices: dict[date, Decimal] = {}
        for item in row.equity_curve or []:
            day = date.fromisoformat(item["date"])
            curve.append((day, Decimal(str(item["equity"]))))
            price = backtest_chart_point(item).get("benchmark")
            if price is not None:
                prices[day] = Decimal(str(price))
        if not curve:
            return {"status": "unsupported", "reason": "empty_equity_window"}
        configured = (row.benchmark_config or {}).get("symbol")
        symbol = configured if isinstance(configured, str) else None
        actual = (row.metrics or {}).get("benchmark_source")
        source = actual if isinstance(actual, str) else None
        if source and source.startswith("explicit_symbol:"):
            symbol = source.split(":", 1)[1]
        reason = None
        if not prices:
            reason = "benchmark_missing"
        elif len(prices) != len(curve):
            reason = "benchmark_calendar_mismatch"
        benchmark = Benchmark(source, prices, symbol=symbol, reason=reason)
        # The event-driven engine measures returns from the first equity point,
        # unlike a formal run whose starting capital is the first denominator.
        report = period_performance(
            curve, curve[0][1], date.fromisoformat(row.start), date.fromisoformat(row.end),
            benchmark,
        )
        return {**report, "run_id": row.id}
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return {"status": "unsupported", "reason": "invalid_equity"}


def _closes(source: Row, reference: tuple[str, str], window: dict[str, date] | None) -> Curve:
    """Use the verified bytes / PIT clock of the report, without a market-wide manifest."""
    start = window["decision_start"] if window else source["start_date"]
    end = window["valuation_end"] if window else source["end_date"]
    if start < source["start_date"] or end > source["end_date"] or source["row_count"] > MAX_POINTS:
        raise ValueError("unsupported_benchmark_release")
    # Same day normalization and information cutoff as load_benchmark_closes.
    cutoff = datetime.combine(source["end_date"], time(17, tzinfo=SHANGHAI))
    symbol = Symbol(code=source["symbol"], market=Market(source["market"]))
    table = _table(source, *reference)
    columns = ["timestamp", "close"]
    if "available_at" in table.column_names:
        columns.append("available_at")
    prices: Curve = []
    for row in table.select(columns).to_pylist():
        day = _normalise_timestamp(row["timestamp"], symbol, BarPeriod.D1).date()
        visible = d1_available_at(symbol.market, day)
        if "available_at" in row:
            visible = max(visible, instant(row["available_at"]))
        if start <= day <= end and visible <= cutoff:
            prices.append((day, Decimal(str(row["close"]))))
    return sorted(prices)


async def _frozen_benchmark(
    session: AsyncSession, run_id: str, frozen: Row, curve: Curve,
) -> Benchmark:
    """Resolve one registered bars release and one verified file. No network or fallback."""
    configured = frozen["manifest"].get("benchmark_config")
    symbol = configured.get("symbol") if isinstance(configured, dict) else None
    source = "frozen_symbol"
    if not isinstance(symbol, str) or not symbol:
        return Benchmark(None, {}, reason="benchmark_not_configured")
    try:
        manifest = manifest_from_json(frozen["manifest"])
        if manifest.run_id != run_id or manifest.checksum != frozen["manifest_checksum"]:
            raise ValueError("manifest_checksum")
        window = research_window(manifest.parameters)
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return Benchmark(source, {}, symbol, reason="benchmark_manifest_mismatch")

    recorded = (await session.execute(select(
        ResearchRunModel.result["benchmark_symbol"].as_string(),
        ResearchRunModel.result["benchmark_return"].as_string(),
    ).where(ResearchRunModel.run_id == run_id))).one()
    try:
        recorded_return = float(recorded[1])
    except (ValueError, TypeError):
        return Benchmark(source, {}, symbol, reason="benchmark_missing")
    if recorded[0] != symbol or not math.isfinite(recorded_return):
        return Benchmark(source, {}, symbol, reason="benchmark_missing")

    refs = {ref.artifact_id: ref for ref in manifest.dataset_releases}
    if not refs or len(refs) > 64 or len(refs) != len(manifest.dataset_releases):
        return Benchmark(source, {}, symbol, reason="benchmark_release_mismatch")
    # Project only registered release headers, then the one benchmark file.
    # Unlike catalog browsing this path never backfills missing index rows.
    headers = await _headers(session, ids=list(refs))
    bars = [header for header in headers if header["kind"] == "bars"]
    if len(bars) != 1 or len(headers) != len(refs) or any(
        refs[h["release_id"]].version != h["version"] or refs[h["release_id"]].checksum != h["release_checksum"]
        for h in headers
    ):
        return Benchmark(source, {}, symbol, reason="benchmark_release_mismatch")

    ref = refs[bars[0]["release_id"]]
    instrument = await _instrument(session, ref.artifact_id, symbol)
    if not instrument:
        return Benchmark(source, {}, symbol, ref.artifact_id, ref.checksum, "benchmark_not_indexed")
    meta = {**bars[0], **instrument}
    try:
        reference = await artifact(session, meta)
        closes = await asyncio.to_thread(_closes, meta, reference, window)
    except (DatasetReleaseError, ValueError, TypeError, KeyError, OSError, ArithmeticError, pa.ArrowException):
        return Benchmark(source, {}, symbol, ref.artifact_id, ref.checksum, "benchmark_unreadable")
    reason = None
    if len(closes) < 2 or any(not price.is_finite() or price <= 0 for _, price in closes):
        reason = "benchmark_missing"
    elif [d for d, _ in closes] != [d for d, _ in curve]:
        reason = "benchmark_calendar_mismatch"
    elif not math.isclose(total_return(closes), recorded_return, abs_tol=1e-9):
        reason = "benchmark_return_mismatch"
    return Benchmark(
        source, {} if reason else dict(closes), symbol, ref.artifact_id, ref.checksum, reason,
    )


async def diagnostics_view(
    session: AsyncSession, *, run_id: str, start: str, end: str,
    yearly: bool = True, view: IntervalView = "full",
) -> Row:
    if view == "full":
        return await interval_report(session, run_id=run_id, start=start, end=end, yearly=yearly)
    if view not in {"performance", "capital"}:
        raise ValueError("invalid_interval_view")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last or last.year - first.year >= 100:
        raise ValueError("invalid_performance_window")
    if view == "capital":
        return await capital_review(session, run_id=run_id, first=first, last=last)
    async with bounded_read(session):
        frozen = await frozen_input(session, run_id)
        if frozen["status"] != "completed":
            raise ValueError("performance_requires_completed_run")
        try:
            initial = Decimal(str(frozen["manifest"]["initial_capital"]))
        except (ArithmeticError, KeyError, TypeError) as exc:
            raise ValueError("invalid_initial_capital") from exc
        if not initial.is_finite() or initial <= 0:
            raise ValueError("invalid_initial_capital")
        try:
            curve = await equity_points(session, run_id)
        except (ArithmeticError, TypeError) as exc:
            raise ValueError("invalid_equity") from exc
        benchmark = await _frozen_benchmark(session, run_id, frozen, curve) if curve else (
            Benchmark(None, {}, reason="empty_equity_window")
        )
        return {
            **period_performance(curve, initial, first, last, benchmark, yearly=yearly),
            "run_id": run_id,
            "provenance": {k: frozen[k] for k in ("status", "manifest_checksum", "result_checksum")},
        }
