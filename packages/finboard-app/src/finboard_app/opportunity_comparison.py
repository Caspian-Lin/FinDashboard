"""Read-only joins to independently checksummed ledgers and fixed-window comparisons."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

from finboard_app.cash_reference import CASH_SHA256, CASH_VERSION
from finboard_backtest.single_account import Row
from finboard_backtest.single_market import ANCHORS, BARS

CAPITALS = (5000, 10000, 50000, 100000, 200000)
COMPARISON_SHA256 = "eeeaab886cc8258fd6d8c1de7a5f1ccecd67ceb8bcb5f55dc222197fb3133419"
STARTS_SHA256 = "6148984f063a63cf4502916fda85dfdf5ef4ccf291cde2129923ffdfb42e4ec1"


def _verified(name: str, digest: str) -> Row:
    raw = Path(__file__).with_name(name).read_text(encoding="utf-8")
    if hashlib.sha256(raw.encode()).hexdigest() != digest:
        raise ValueError("opportunity_comparison_checksum")
    model: Row = json.loads(raw)
    return model


@lru_cache(maxsize=1)
def _comparisons() -> Row:
    data = _verified("single_comparisons_v1.json", COMPARISON_SHA256)
    if (
        data["version"] != "opportunity_comparison_v1"
        or data["release"] != BARS
        or data["checksum"] != ANCHORS[BARS]
        or data["cash_sha256"] != CASH_SHA256
        or data["cash_version"] != CASH_VERSION
        or tuple(r["budget"] for r in data["capital_options"]) != CAPITALS
    ):
        raise ValueError("opportunity_comparison_source")
    return data


@lru_cache(maxsize=1)
def _capital() -> Row:
    return _verified("single_capital_v1.json", _comparisons()["sources"]["single_capital_v1.json"])


def capital_ledger(budget: int) -> Row:
    if budget not in CAPITALS[1:]:
        raise ValueError("opportunity_unsupported_capital")
    report: Row = deepcopy(_capital()[str(budget)])
    if (
        report["version"] != "single_capital_657_v1"
        or report["budget"] != budget
        or report["anchors"] != ANCHORS
        or report["verified"] is not False
        or report["selected"]["id"] != "D"
    ):
        raise ValueError("opportunity_capital_source")
    return report


@lru_cache(maxsize=1)
def _starts() -> Row:
    data = _verified("single_starts_v1.json", STARTS_SHA256)
    if (
        data["version"] != "opportunity_starts_v1"
        or data["comparisons_sha256"] != COMPARISON_SHA256
        or set(data["windows"]) != {str(n) for n in CAPITALS}
    ):
        raise ValueError("opportunity_start_source")
    existing = _comparisons()["windows"]
    for key, windows in data["windows"].items():
        if set(windows) != set(existing[key]) or any(
            w[field] != existing[key][name][field]
            for name, w in windows.items()
            for field in ("anchor", "end")
        ):
            raise ValueError("opportunity_start_dates")
    return data


def _start_summary(key: str, interval: str) -> Row:
    starts = _starts()["windows"]
    item = starts[key][interval]
    result = {k: v for k, v in item.items() if k != "trades"}
    result["capital_options"] = [
        {
            "budget": cash,
            **{
                k: starts[str(cash)][interval][k]
                for k in (
                    "net",
                    "drawdown",
                    "closed",
                    "met",
                    "met_on_cash",
                    "fees",
                )
            },
        }
        for cash in CAPITALS
    ]
    return deepcopy(result)


def flat_period(budget: int, interval: str, *, offset: int = 0, limit: int = 100) -> Row:
    """Never join a fresh slot's fills to the continuous account's decisions."""
    if budget not in CAPITALS:
        raise ValueError("opportunity_unsupported_capital")
    key = str(budget)
    if interval not in _starts()["windows"][key] or offset < 0 or not 1 <= limit <= 100:
        raise ValueError("opportunity_start_interval")
    detail = _starts()["windows"][key][interval]
    trades = detail["trades"][::-1]
    stop = offset + limit
    params = {
        "mode": "single",
        "study": "carry",
        "capital": str(budget),
        "interval": interval,
        "basis": "flat",
    }
    return {
        "version": _starts()["version"],
        "verified": False,
        "budget": budget,
        "interval": interval,
        "basis": "flat",
        "target_pct": 5,
        "release": BARS,
        "checksum": ANCHORS[BARS],
        "starts_sha256": STARTS_SHA256,
        "continuous": deepcopy(_comparisons()["windows"][key][interval]),
        "flat": _start_summary(key, interval),
        "trades": deepcopy(trades[offset:stop]),
        "total": len(trades),
        "next_offset": stop if stop < len(trades) else None,
        "link": "/research/opportunities?" + urlencode(params),
    }


def comparison(key: str, *, source: tuple[str, str] | None = None) -> Row:
    data = _comparisons()
    if source and hashlib.sha256(source[1].encode()).hexdigest() != data["sources"][source[0]]:
        raise ValueError("opportunity_comparison_ledger")
    result = {k: data[k] for k in ("release", "checksum", "version", "cash_version")}
    result["windows"] = deepcopy(data["windows"][key])
    if key.isdigit():
        result["capital_options"] = deepcopy(data["capital_options"])
        result["flat_start"] = {
            "version": _starts()["version"],
            "starts_sha256": STARTS_SHA256,
            "budget": int(key),
            "windows": {name: _start_summary(key, name) for name in result["windows"]},
        }
    return result


def prior_outcomes(report: Row, day: date, symbol: str) -> Row:
    """Only exits already known at this close, including same-day opening sales."""
    if not report["selected"]["start"] <= str(day) <= report["selected"]["end"]:
        return {"status": "outside_ledger"}
    closed = [
        r
        for r in report["trades"]
        if r["status"] == "closed" and r["day"] < str(day) and r["exit_day"] <= str(day)
    ]
    recent_start = str(day - timedelta(days=364))

    def counts(rows: list[Row]) -> Row:
        return {
            "closed": len(rows),
            "met": sum(r["net"] >= report["target_pct"] / 100 for r in rows),
            "profitable": sum(r["profit"] > 0 for r in rows),
            "last_exit": rows[-1]["exit_day"] if rows else None,
            "worst_net": min((r["net"] for r in rows), default=None),
        }

    return {
        "status": "observed",
        "day": str(day),
        "symbol": symbol,
        "target": report["target_pct"],
        "recent_start": max(recent_start, report["selected"]["start"]),
        "recent": counts([r for r in closed if r["exit_day"] >= recent_start]),
        "same_symbol": counts([r for r in closed if r["top"][0]["symbol"] == symbol]),
    }


def attach_prior(report: Row) -> None:
    """Augment the read projection, leaving the archived ledger and ranking intact."""
    for row in report["trades"] + ([report["watch"]] if report.get("watch") else []):
        if row["top"]:
            row["prior"] = prior_outcomes(
                report, date.fromisoformat(row["day"]), row["top"][0]["symbol"]
            )
