"""Read-only joins to independently checksummed ledgers and fixed-window comparisons."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

from finboard_app.cash_reference import CASH_SHA256, CASH_VERSION
from finboard_backtest.single_account import Row
from finboard_backtest.single_market import ANCHORS, BARS

CAPITALS = (5000, 10000, 50000, 100000, 200000)
COMPARISON_SHA256 = "882e66c0f2882e678f131aa457520aee409740f1df3fb1cad0b583d520a9a04b"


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


def comparison(key: str, *, source: tuple[str, str] | None = None) -> Row:
    data = _comparisons()
    if source and hashlib.sha256(source[1].encode()).hexdigest() != data["sources"][source[0]]:
        raise ValueError("opportunity_comparison_ledger")
    result = {k: data[k] for k in ("release", "checksum", "version", "cash_version")}
    result["windows"] = deepcopy(data["windows"][key])
    if key.isdigit():
        result["capital_options"] = deepcopy(data["capital_options"])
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
