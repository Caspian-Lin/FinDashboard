"""Reconcile flat starts with the existing D windows. Historical diagnostics only."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np
from scripts.opportunity_comparisons import (
    Marks,
    Prices,
    compare,
    minimum_charges,
    prices,
    stock_closes,
)
from scripts.replay_opportunity_capital import END, START, execution

from finboard_app.opportunity_comparison import (
    CAPITALS,
    COMPARISON_SHA256,
    _capital,
    _comparisons,
    _verified,
)
from finboard_backtest.single_account import Row
from finboard_backtest.single_durability import Durable, income_rule
from finboard_backtest.single_market import ANCHORS, Market, load_market


def market_through(m: Market, end: str) -> Market:
    """Keep signal history but remove later sessions and ex-dates before each replay."""
    stop = int(m.days.searchsorted(np.datetime64(end), side="right"))
    if stop == 0 or str(m.days[stop - 1]) != end:
        raise ValueError("start_missing_close")
    return Market(
        m.days[:stop],
        m.codes,
        {name: values[:stop] for name, values in m.data.items()},
        {k: event for k, event in m.actions.items() if k[0] < stop},
    )


def reconcile_start(
    ledger: Durable, continuous: Row, window: Row, cash: float, market: Prices, marks: Marks
) -> Row:
    """Check cash, dates, positions, valued prices and same-period references."""
    start, end = window["anchor"], window["end"]
    stats = ledger.stats()
    reference = {p["day"]: p["value"] for p in continuous["equity"]}
    if (
        stats["start"] != start
        or stats["end"] != end
        or stats["issues"]
        or ledger.opening_balance != cash
        or ledger.equity[0]["value"] != cash
        or any(
            r["entry_day"] and not start <= r["day"] < r["entry_day"] <= end for r in ledger.trades
        )
        or not math.isclose(reference[end] / reference[start] - 1, window["net"], abs_tol=1e-12)
    ):
        raise ValueError(f"start_account_mismatch:{cash}:{start}:{end}")
    summary = compare(
        {"equity": ledger.equity, "trades": ledger.trades},
        market,
        budget=cash,
        target=ledger.rule.target,
        marks=marks,
        whole_only=True,
    )["all"]
    if (
        any(summary[k] != window[k] for k in ("anchor", "end", "indices", "cash"))
        or not math.isclose(summary["net"], stats["total_return"], abs_tol=1e-12)
        or not math.isclose(summary["drawdown"], stats["max_drawdown"], abs_tol=1e-12)
        or summary["closed"] != stats["closed"]
    ):
        raise ValueError("start_reference_mismatch")
    if (start, end) == (START, END) and (
        ledger.equity != continuous["equity"]
        or ledger.trades != continuous["trades"]
        or summary != window
    ):
        raise ValueError("start_full_control_mismatch")
    entered = [r for r in ledger.trades if r["entry_day"]]
    held = [
        r
        for r in continuous["trades"]
        if r["entry_day"]
        and r["entry_day"] <= start
        and (not r["exit_day"] or r["exit_day"] > start)
    ]
    execution_stats = execution(ledger)
    costs = minimum_charges(ledger.trades)
    if len(held) > 1 or len(entered) != summary["closed"] + int(stats["open"]):
        raise ValueError("start_holding_mismatch")
    for trade in entered:
        if trade["status"] != "closed":
            continue
        proceeds = sum(
            Decimal(str(sale["price"])) * sale["shares"] - Decimal(str(sale["charge"]))
            for sale in trade["sales"]
        )
        dividends = sum(Decimal(str(d["cash"])) for d in trade["distributions"])
        profit = proceeds + dividends - Decimal(str(trade["invested"]))
        if round(profit, 2) != Decimal(str(trade["profit"])):
            raise ValueError("start_profit_mismatch")
    return {
        **{
            k: summary[k]
            for k in (
                "anchor",
                "end",
                "net",
                "drawdown",
                "closed",
                "won",
                "confirmed",
                "met",
                "met_on_cash",
                "exposure",
            )
        },
        "continuous_opening": reference[start],
        "continuous_holding": held[0]["top"][0]["symbol"] if held else None,
        "ending_equity": stats["ending_equity"],
        "first_entry": entered[0]["entry_day"] if entered else None,
        "first_symbol": entered[0]["top"][0]["symbol"] if entered else None,
        "skipped": stats["skipped"],
        "open": stats["open"],
        "fees": stats["fees"],
        "mean_unspent": execution_stats["mean_unspent"],
        "fills": costs["fills"],
        "minimum_charged": costs["minimum_charged"],
    }


def trade_projection(rows: list[Row]) -> list[Row]:
    return [
        {
            "symbol": r["top"][0]["symbol"],
            **{
                k: r.get(k)
                for k in (
                    "day",
                    "status",
                    "entry_day",
                    "entry",
                    "qty",
                    "confirmed",
                    "exit_day",
                    "exit_price",
                    "cash_before",
                    "invested",
                    "fees",
                    "profit",
                    "net",
                )
            },
        }
        for r in rows
    ]


def build(m: Market, market: Prices, marks: Marks) -> Row:
    data = _comparisons()
    source = "single_carry_evidence.json"
    original = _verified(source, data["sources"][source])
    spec = {"rule": asdict(income_rule()), "max_extensions": 2, "protocol": "duration_647_carry"}
    rule_hash = hashlib.sha256(json.dumps(spec, ensure_ascii=False).encode()).hexdigest()
    result: Row = {}
    for cash in CAPITALS:
        key = str(cash)
        continuous = original if cash == CAPITALS[0] else _capital()[key]
        if (
            continuous["budget"] != cash
            or continuous["anchors"] != ANCHORS
            or continuous["rules"] != rule_hash
            or continuous["verified"] is not False
            or continuous["selected"]["id"] != "D"
            or continuous["selected"]["start"] != START
            or continuous["selected"]["end"] != END
        ):
            raise ValueError("start_source_mismatch")
        summaries: dict[tuple[str, str], Row] = {}
        joined: Row = {}
        for name, window in data["windows"][key].items():
            period = window["anchor"], window["end"]
            if period not in summaries:
                history = market_through(m, period[1])
                ledger = Durable(history, income_rule(), cash=float(cash), extend=True)
                ledger.run(*period)
                fresh = reconcile_start(ledger, continuous, window, cash, market, marks)
                amount = fresh["continuous_opening"]
                if amount == cash:
                    matched = fresh
                else:
                    equal = Durable(history, income_rule(), cash=amount, extend=True)
                    equal.run(*period)
                    matched = reconcile_start(equal, continuous, window, amount, market, marks)
                summaries[period] = {
                    **fresh,
                    "equal_opening": {
                        k: matched[k]
                        for k in (
                            "net",
                            "drawdown",
                            "closed",
                            "met",
                            "met_on_cash",
                            "open",
                            "fees",
                            "ending_equity",
                        )
                    },
                    "trades": trade_projection(ledger.trades),
                }
            joined[name] = summaries[period]
        result[key] = joined
        print(cash, len(summaries), joined["12m"]["net"], flush=True)
    return {
        "version": "opportunity_starts_v1",
        "comparisons_sha256": COMPARISON_SHA256,
        "windows": result,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--root", type=Path, default=Path("data_releases"))
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    market = load_market(args.root, date.fromisoformat(END))
    values = build(market, prices(args.root), stock_closes(args.root))
    payload = json.dumps(values, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
    with args.output.open("x", encoding="utf-8", newline="\n") as target:
        target.write(payload)
    print(hashlib.sha256(payload.encode()).hexdigest())


if __name__ == "__main__":
    main()
