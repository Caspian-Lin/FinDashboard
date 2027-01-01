"""Frozen opportunity costs, independent of ledger balances or the rf=0 Sharpe."""

from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

CASH_VERSION = "cn_cash_v1"
CASH_START = date(2015, 1, 1)
CASH_END = date(2026, 12, 31)
CASH_SHA256 = "6f4b3c34e7035ddc4dfb3a5d9e29ea1eb81a2721ee94c550e726b790d62ab139"
DAY = timedelta(days=1)
DAILY_BP_DENOMINATOR = 10_000 * 365

type Schedule = tuple[tuple[date, int], ...]


def _next_month(day: date) -> date:
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)


@lru_cache(maxsize=1)
def _schedules() -> tuple[Schedule, Schedule]:
    """Use each Treasury observation only in the following month."""
    raw = Path(__file__).with_name("cash_rates_v1.json").read_text(encoding="utf-8")
    if hashlib.sha256(raw.encode()).hexdigest() != CASH_SHA256:
        raise ValueError("cash_reference_checksum")
    rates = json.loads(raw)
    if rates["version"] != CASH_VERSION or rates["as_of"] != CASH_END.isoformat():
        raise ValueError("cash_reference_version")
    demand = tuple((date.fromisoformat(d), bp) for d, bp in rates["demand"].items())
    treasury = tuple(
        (_next_month(date.fromisoformat(d)), bp) for d, bp in rates["treasury"].items()
    )
    month = CASH_START
    for effective, _ in treasury:
        if effective != month:
            raise ValueError("cash_reference_month")
        month = _next_month(month)
    if month != CASH_END + DAY or not demand or demand[0][0] > CASH_START:
        raise ValueError("cash_reference_coverage")
    return demand, treasury


@lru_cache(maxsize=4096)
def _compound(schedule: Schedule, start: date, end: date) -> float:
    # Account values are end-of-day. Apply the rate for each day in (start, end].
    # Rates are integer bp. Keep the product exact until the final division:
    # platform libm differences in log1p/expm1 would change the frozen JSON digest.
    stop = end + DAY
    first = start + DAY
    numerator = 1
    for index, (effective, bp) in enumerate(schedule):
        if effective >= stop:
            break
        until = min(stop, schedule[index + 1][0]) if index + 1 < len(schedule) else stop
        days = (until - max(first, effective)).days
        if days > 0:
            numerator *= (DAILY_BP_DENOMINATOR + bp) ** days
    denominator: int = DAILY_BP_DENOMINATOR ** (end - start).days
    return (numerator - denominator) / denominator


def cash_returns(start: date, end: date) -> dict[str, float | None]:
    """ACT/365 daily proxies. No extrapolation, live downloads or ledger interest."""
    if end < start:
        raise ValueError("cash_reference_invalid_window")
    if start < CASH_START or end > CASH_END:
        return {"demand": None, "treasury": None}
    demand, treasury = _schedules()
    return {
        "demand": _compound(demand, start, end),
        "treasury": _compound(treasury, start, end),
    }
