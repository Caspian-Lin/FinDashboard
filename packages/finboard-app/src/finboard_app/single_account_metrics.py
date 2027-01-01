"""Bounded read projection for the two immutable single-account archives."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from finboard_backtest.single_account import Row, fees, lots, target_price

METRICS_SHA256 = "c99d7b4be7755fc601d74d58b95f481a74e7b5f6884de59ecee57650e66d88ca"


def entry_reference(first: Row, budget: float, target_pct: int, *, name: str | None = None) -> Row:
    """Illustrate a flat next open, never assume that this is an executable quote."""
    price = first["close"]
    qty = lots(budget, price, 1)
    return {
        "basis": "if_next_open_equals_close",
        "filled": False,
        "symbol": first["symbol"],
        **({"name": name} if name else {}),
        "entry": price,
        "qty": qty,
        "fees": fees(round(qty * price, 2), sell=False, pressure=1) if qty else None,
        "target": target_price(price, target_pct) if qty else None,
    }


def enrich_single(report: Row, raw: str, study: str) -> None:
    """Join only to the exact study that generated these daily-return metrics."""
    text = Path(__file__).with_name("single_account_metrics_v1.json").read_text(encoding="utf-8")
    if hashlib.sha256(text.encode()).hexdigest() != METRICS_SHA256:
        raise ValueError("single_metrics_checksum")
    metrics = json.loads(text)[study]
    if hashlib.sha256(raw.encode()).hexdigest() != metrics["source_sha256"]:
        raise ValueError("single_metrics_source")
    for key in ("selected", "baseline"):
        report[key].update(metrics[key]["standard"])
        report[key]["stress_metrics"] = metrics[key]["stress"]
    for row in report["validation"]:
        row.update(metrics["validation"][row["id"]])
    if "early" in report:
        report["early"].update(metrics["early"])

    attach_terms(report, metrics.get("first_name"))


def attach_terms(report: Row, first_name: str | None) -> None:
    # The fee assumptions belong to #647. Live account settings must not change them.
    report["fee_model"] = {
        "basis": "fixed_research",
        "buy_lot": 100,
        "commission_rate": 0.0003,
        "minimum_commission": 5,
        "transfer_rate": 0.00001,
        "slippage_rate": 0.001,
        "sell_stamp_rate": 0.001,
        "stress_multiplier": 2,
    }
    watch = report.get("watch")
    if watch and watch["top"]:
        watch["reference"] = entry_reference(
            watch["top"][0], report["budget"], report["target_pct"], name=first_name
        )
    last = report["latest"]
    if last["holding"]:
        trade = report["trades"][-1]
        if trade["status"] != "open" or trade["top"][0]["symbol"] != last["holding"]:
            raise ValueError("single_metrics_holding")
        last["position"] = {
            "symbol": last["holding"],
            "entry_day": trade["entry_day"],
            "qty": trade["qty"],
            "entry": trade["entry"],
            "target": trade["target"],
        }
