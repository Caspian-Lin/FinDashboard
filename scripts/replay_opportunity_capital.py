"""Fixed initial-capital sensitivity of the frozen D ledger (#657). No live data."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

import numpy as np
from scripts.single_account_metrics import measures, verify
from scripts.single_rank_study import summarize

from finboard_backtest.single_account import Row
from finboard_backtest.single_durability import Durable, income_rule, income_signals
from finboard_backtest.single_market import ANCHORS, BARS, Market, load_market
from finboard_backtest.strategy_spec.universe_precheck import name_at_decision
from finboard_data.releases import ResearchDatasetRelease, load_dataset_release

APP = Path(__file__).resolve().parents[1] / "packages/finboard-app/src/finboard_app"
BUDGETS = (5000, 10000, 50000, 100000, 200000)
START, END = "2018-01-02", "2026-11-27"


def execution(ledger: Durable) -> Row:
    """Separate signal-date lot exclusions from actual opening-day skips."""
    entered = [r for r in ledger.trades if r["entry_day"]]
    buy = [round(r["qty"] * r["entry"], 2) for r in entered]
    sell = [round(s["shares"] * s["price"], 2) for r in entered for s in r["sales"]]
    gross = round(sum(buy) + sum(sell), 2)
    idle = [round(r["cash_before"] - r["invested"], 2) / r["cash_before"] for r in entered]
    if any(not 0 <= x < 1 for x in idle):
        raise ValueError("capital_invalid_cash")
    excluded = []
    for r in ledger.trades:
        i = int(ledger.market.days.searchsorted(np.datetime64(r["day"])))
        floor = ledger.floors[int(r["day"][:4])]
        unlimited = income_signals(ledger.market, i, floor, float("inf"), 1, BARS)
        if len(unlimited) < r["pool"]:
            raise ValueError("capital_pool_drift")
        excluded.append(len(unlimited) - r["pool"])
    return {
        "bought": len(buy),
        "below_min_commission": sum(v * 0.0003 < 5 for v in buy),
        "mean_unspent": sum(idle) / len(idle) if idle else None,
        "turnover_yuan": gross,
        "fee_per_turnover": ledger.stats()["fees"] / gross if gross else None,
        "budget_skips": sum(t["status"] == "budget" for t in ledger.trades),
        "days_with_lot_exclusions": sum(x > 0 for x in excluded),
        "excluded_stock_days": sum(excluded),
    }


def replay(m: Market, cash: int, original: Row, *, control: bool) -> tuple[Durable, Row]:
    rule = income_rule()
    key = "baseline" if control else "selected"
    ledger = Durable(m, rule, cash=float(cash), baseline=control, extend=True)
    ledger.run(START, END)
    stats = ledger.stats()
    if cash == BUDGETS[0]:
        verify(stats, original[key])
        if not control and (
            ledger.equity != original["equity"] or ledger.trades != original["trades"]
        ):
            raise ValueError("capital_drift_original")
    stress = Durable(m, rule, cash=float(cash), baseline=control, extend=True, pressure=2)
    stress.run(START, END)
    costs = stress.stats()
    if cash == BUDGETS[0]:
        verify(costs, original[key], stress=True)
    return ledger, {
        **stats,
        "id": "D",
        "stress_return": costs["total_return"],
        "stress_win_rate": costs["win_rate"],
        "stress_closed": costs["closed"],
        "stress_issues": costs["issues"],
        **measures(ledger.equity, initial=ledger.opening_balance),
        "stress_metrics": measures(stress.equity, initial=stress.opening_balance),
    }


def compute(m: Market, bars: ResearchDatasetRelease, original: Row) -> Row:
    spec = {"rule": asdict(income_rule()), "max_extensions": 2, "protocol": "duration_647_carry"}
    rule_hash = hashlib.sha256(json.dumps(spec, ensure_ascii=False).encode()).hexdigest()
    if (
        bars.release_checksum != ANCHORS[BARS]
        or original["anchors"] != ANCHORS
        or original["rules"] != rule_hash
        or original["budget"] != BUDGETS[0]
        or original["verified"] is not False
        or original["stocks"] != len(m.codes)
    ):
        raise ValueError("capital_source_mismatch")
    records = {}
    for cash in BUDGETS:
        ledger, stats = replay(m, cash, original, control=False)
        _, baseline = replay(m, cash, original, control=True)
        diagnostic = execution(ledger)
        print(cash, stats["ending_equity"], stats["issues"], diagnostic, flush=True)
        if cash == BUDGETS[0]:
            records[str(cash)] = {"execution": diagnostic}
            continue
        report = summarize(ledger, stats, baseline, passed=False, validation=[])
        watch = Durable(m, income_rule(), cash=float(cash), extend=True)
        watch.step(len(m.days) - 1)
        first = watch.last()
        name = None
        if first["top"]:
            item = bars.instrument(first["top"][0]["symbol"])
            label, exact = name_at_decision(item, date.fromisoformat(END))
            name = label if exact else None
        report.update(
            version="single_capital_657_v1",
            budget=cash,
            rules=rule_hash,
            policy=original["policy"],
            policy_en=original["policy_en"],
            watch={**first, "budget": cash, "verified": False, "empty_start": True},
            execution=diagnostic,
            first_name=name,
        )
        records[str(cash)] = report
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--root", type=Path, default=Path("data_releases"))
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    original = json.loads((APP / "single_carry_evidence.json").read_text(encoding="utf-8"))
    bars = load_dataset_release(args.root / BARS)
    market = load_market(args.root, date.fromisoformat(END))
    records = compute(market, bars, original)
    payload = json.dumps(records, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    with args.output.open("x", encoding="utf-8", newline="\n") as target:
        target.write(payload + "\n")
    print(hashlib.sha256((payload + "\n").encode()).hexdigest())


if __name__ == "__main__":
    main()
