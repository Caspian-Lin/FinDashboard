"""Reproduce #647 from immutable local releases. Never overwrite prior evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

import numpy as np

from finboard_backtest.single_account import INITIAL, Ledger, Row
from finboard_backtest.single_market import ANCHORS, Market, load_market
from finboard_backtest.single_rank import RULES, Rule

VERSION = "single_rank_647_v1"
DEV = ("2016-01-01", "2020-12-31")
VALID = ("2021-01-01", "2023-12-29")
TEST = ("2024-01-01", "2026-11-27")
RULE_HASH = hashlib.sha256(
    json.dumps([asdict(r) for r in RULES], ensure_ascii=False).encode()
).hexdigest()


def evaluate_pair(
    m: Market, r: Rule, window: tuple[str, str], *, baseline: bool = False
) -> tuple[Ledger, Row]:
    base = Ledger(m, r, baseline=baseline).run(*window)
    stress = Ledger(m, r, pressure=2, baseline=baseline).run(*window)
    record = base.stats()
    stressed = stress.stats()
    record.update(
        stress_return=stressed["total_return"],
        stress_win_rate=stressed["win_rate"],
        stress_issues=stressed["issues"],
        stress_closed=stressed["closed"],
    )
    return base, record


def eligible(s: Row) -> bool:
    return bool(
        s["closed"] >= 30
        and (s["win_rate"] or 0) > 0.5
        and s["total_return"] > 0
        and s["stress_return"] > 0
        and s["max_drawdown"] <= 0.25
        and not s["issues"]
        and not s["stress_issues"]
    )


def priority(s: Row) -> tuple[bool, float]:
    def clip(x: float) -> float:
        return max(-1.0, min(1.0, x))

    return (
        eligible(s),
        4 * ((s["win_rate"] or 0) - 0.5)
        + clip(s["total_return"])
        + clip(s["stress_return"])
        - s["max_drawdown"],
    )


def compare(m: Market) -> Row:
    report: Row = {
        "version": VERSION,
        "anchors": ANCHORS,
        "rules": RULE_HASH,
        "development": [],
        "validation": [],
    }
    for name, window in (("development", DEV), ("validation", VALID)):
        for r in RULES:
            _, s = evaluate_pair(m, r, window)
            code = Ledger(m, r, baseline=True).run(*window).stats()
            s.update(code_return=code["total_return"], code_win_rate=code["win_rate"])
            print(
                name,
                r.key,
                s["closed"],
                " ".join(
                    f"{(s[k] or 0):.2%}"
                    for k in (
                        "win_rate",
                        "total_return",
                        "stress_return",
                        "max_drawdown",
                        "code_return",
                    )
                ),
                len(s["issues"]),
                flush=True,
            )
            report[name].append(s)
    chosen = max(report["validation"], key=priority)
    report.update(selected=chosen["id"], validation_passed=eligible(chosen))
    print("frozen", report["selected"], report["validation_passed"], flush=True)
    return report


def locked(prior: Row) -> Rule:
    rows = prior["validation"]
    selected = max(rows, key=priority)
    if (
        prior["anchors"] != ANCHORS
        or prior["version"] != VERSION
        or prior["rules"] != RULE_HASH
        or [s["id"] for s in rows] != [r.key for r in RULES]
        or any(s["end"] != VALID[1] for s in rows)
        or prior["selected"] != selected["id"]
        or prior["validation_passed"] != eligible(selected)
    ):
        raise ValueError("single_rank_invalid_selection")
    return next(r for r in RULES if r.key == prior["selected"])


def matched(ledger: Ledger) -> Row:
    """Recreate the first code with identical decision date and spendable cash."""
    m = ledger.market
    count = won = code_won = same = 0
    difference = 0.0
    gaps = 0
    for trade in ledger.trades:
        day = int(m.days.searchsorted(np.datetime64(trade["day"])))
        shadow = Ledger(m, ledger.rule, baseline=True, cash=trade["cash_before"])
        shadow.step(day)
        other = shadow.trades[0]
        if trade["pool"] != other["pool"]:
            raise ValueError("single_rank_not_same_pool")
        if trade["top"][0]["symbol"] == other["top"][0]["symbol"]:
            same += 1
        for t in range(day + 1, len(m.days)):
            shadow.step(t)
            if other["status"] not in ("awaiting_open", "open"):
                break
        if shadow.issues:
            gaps += 1
            continue
        if trade["status"] == other["status"] == "closed":
            count += 1
            won += int(trade["profit"] > 0)
            code_won += int(other["profit"] > 0)
            difference += trade["profit"] - other["profit"]
    return {
        "paired": count,
        "excluded": len(ledger.trades) - count,
        "issues": gaps,
        "same_pick": same,
        "rank_wins": won,
        "code_wins": code_won,
        "mean_profit_delta": round(difference / count, 2) if count else None,
    }


def evidence(m: Market, prior: Row) -> Row:
    r = locked(prior)
    picked, s = evaluate_pair(m, r, TEST)
    _, b = evaluate_pair(m, r, TEST, baseline=True)
    pairs = matched(picked)
    failed = {
        "unstable": not prior["validation_passed"],
        "small_sample": s["closed"] < 200,
        "win_rate": (s["win_rate"] or 0) < 0.55,
        "negative_return": s["total_return"] <= 0,
        "mean_net": (s["mean_net"] or 0) <= 0,
        "drawdown": s["max_drawdown"] > 0.20,
        "stress": s["stress_return"] <= 0,
        "confidence": not s["win_ci"] or s["win_ci"][0] <= 0.5,
        "baseline": s["total_return"] <= b["total_return"],
        "relative_win": b["win_rate"] is None or (s["win_rate"] or 0) - b["win_rate"] < 0.03,
        "data_quality": bool(
            s["issues"]
            or b["issues"]
            or s["stress_issues"]
            or b["stress_issues"]
            or pairs["issues"]
        ),
    }
    gaps = [k for k, v in failed.items() if v]
    return {
        "version": VERSION,
        "anchors": ANCHORS,
        "rules": RULE_HASH,
        "verified": False,
        "budget": INITIAL,
        "sessions": r.sessions,
        "target_pct": r.target,
        "factors": r.factors(),
        "selected": s,
        "baseline": {**b, "name": "同规则按代码首只", "en": "First code in same screen"},
        "paired": pairs,
        "validation": prior["validation"],
        "trades": picked.trades,
        "equity": picked.equity,
        "latest": picked.last(),
        "gaps": [*gaps, "fresh_oos"],
        "historical_passed": not gaps,
        "quality": "warnings",
        "stocks": len(m.codes),
        "policy": f"{r.name}。每日收盘筛选,按当日候选内百分位加权。持仓期间不另选,买不到不递补。收盘确认或到期后次日开盘尝试退出。",
        "policy_en": f"{r.en}. Percentile scores within the pool at the close. No replacement or overlapping positions. Attempt to exit at the next open after confirmation or expiry.",
    }


def save(path: Path, report: Row) -> None:
    raw = json.dumps(report, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    with path.open("x", encoding="utf-8", newline="\n") as file:
        file.write(raw + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--root", type=Path, default=Path("data_releases"))
    parser.add_argument("--selection", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    prior = None
    if args.selection:
        prior = json.loads(args.selection.read_text(encoding="utf-8"))
        locked(prior)
    end = TEST[1] if prior else VALID[1]
    market = load_market(args.root, date.fromisoformat(end))
    result = evidence(market, prior) if prior else compare(market)
    save(args.output, result)


if __name__ == "__main__":
    main()
