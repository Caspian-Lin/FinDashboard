"""Check the frozen C ledger independently and build a portable Web/MCP report."""

from __future__ import annotations

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from itertools import groupby
from pathlib import Path
from statistics import fmean
from typing import Any

import numpy as np

from finboard_backtest.opportunities import Plan, evaluate, features, independent
from finboard_backtest.opportunity_data import Sample, Tape, eligible_stock
from finboard_backtest.strategy_spec.universe_precheck import name_at_decision
from finboard_data.releases import load_dataset_release

DOC = Path("docs/research/rounds/2026-12-17-opportunities")
OUTPUT = Path("packages/finboard-app/src/finboard_app/opportunity_evidence.json")
type Row = dict[str, Any]


def check(t: Tape, i: int, events: Row, j: int) -> float:
    entry = float(t.opening[i + 1])
    shares = 0
    while (shares + 100) * entry * 1.001 + 5 <= 5000:
        shares += 100
    if shares == 0:
        raise ValueError("unaffordable fill")
    threshold = (round(entry * 100) * 105 + 99) // 100
    touch = confirm = -1
    for d in range(i + 2, i + 11):
        if touch < 0 and round(float(t.high[d]) * 100) >= threshold:
            touch = d
        if confirm < 0 and round(float(t.close[d]) * 100) >= threshold:
            confirm = d
    sale = confirm + 1 if confirm >= 0 else i + 11
    paid = shares * entry * 1.001 + 5
    net = (shares * float(t.opening[sale]) * 0.998 - 5 - paid) / paid
    if (
        any(
            events[k][j] != v
            for k, v in {
                "shares": shares,
                "target": threshold / 100,
                "touch": touch,
                "confirm": confirm,
                "exit": sale,
            }.items()
        )
        or abs(net - events["net"][j]) > 1e-10
    ):
        raise ValueError(f"reconciliation failed {t.symbol} {t.days[i]}")
    return net


def aggregate(rows: list[Row]) -> Row:
    complete = [r["net"] for r in rows if r["net"] is not None]
    return {
        "total": len(rows),
        "closed": len(complete),
        "wins": sum(x > 0 for x in complete),
        "states": dict(Counter(r["status"] for r in rows)),
        "win_rate": fmean(x > 0 for x in complete) if complete else None,
        "mean_net": fmean(complete) if complete else None,
    }


def main() -> None:
    dev = json.loads((DOC / "development.json").read_text(encoding="utf-8"))
    report = json.loads((DOC / "holdout.json").read_text(encoding="utf-8"))
    if not dev["selected"] == report["selected"] == "C" or dev["anchors"] != report["anchors"]:
        raise ValueError("invalid protocol")
    root = Path("data_releases")
    releases = tuple(load_dataset_release(root / rid) for rid in report["anchors"])
    if {r.release_id: r.release_checksum for r in releases} != report["anchors"]:
        raise ValueError("unexpected releases")
    end = date.fromisoformat(report["ranges"]["holdout"][1])
    sample = Sample.prepare(root, releases, end)
    days = sample.days
    start = int(days.searchsorted(np.datetime64(report["ranges"]["holdout"][0])))

    def process(code: str) -> tuple[list[Row], Row | None]:
        t = sample.read(code)
        mask = features(t, Plan()).mask("C")
        signals = independent(np.flatnonzero(mask[start:-11]) + start, 10)
        events = evaluate(t, signals, Plan())
        rows = []
        for j, i in enumerate(signals):
            status = str(events["status"][j])
            net = check(t, i, events, j) if status == "closed" else None
            rows.append({"symbol": code, "day": int(i), "status": status, "net": net})
        last = None
        if mask[-1] and independent(np.flatnonzero(mask), 10)[-1] == len(days) - 1:
            name, exact = name_at_decision(sample.bars.instrument(code), end)
            last = {"symbol": code, "name": name if exact else None, "close": float(t.close[-1])}
        return rows, last

    collected = []
    latest = []
    symbols = sorted(i.code for i in sample.bars.instruments if eligible_stock(i))
    with ThreadPoolExecutor(4) as pool:
        for rows, last in pool.map(process, symbols):
            collected.extend(rows)
            if last:
                latest.append(last)
    collected.sort(key=lambda r: (r["day"], r["symbol"]))
    original = report["holdout"]["C"]
    for k, v in aggregate(collected).items():
        if isinstance(v, float):
            if abs(v - original[k]) > 1e-10:
                raise ValueError(k)
        elif v != original[k]:
            raise ValueError(k)
    daily = []
    serial: list[Row] = []
    for day, group in groupby(collected, key=lambda r: r["day"]):
        items = list(group)
        if not serial or day > serial[-1]["day"] + 11:
            serial.append(items[0])
        batch = aggregate(items)
        if batch["closed"]:
            daily.append(batch)
    report["audit"] = {
        "date_weighted": {
            "dates": len(daily),
            "win_rate": fmean(x["win_rate"] for x in daily),
            "mean_net": fmean(x["mean_net"] for x in daily),
            "largest_day": max(x["closed"] for x in daily),
        },
        "one_at_a_time": aggregate(serial),
    }
    report["latest"] = latest
    report["ranges"].update(dev["ranges"])
    for stage in ("development", "validation"):
        report[stage] = {
            key: {k: v for k, v in values.items() if k != "by_year"}
            for key, values in dev[stage].items()
        }
    capacity = json.loads((DOC / "capacity.json").read_text(encoding="utf-8"))
    if capacity["anchors"] != report["anchors"]:
        raise ValueError("capacity release mismatch")
    report["capacity"] = {
        stage: {
            rule: {k: v for k, v in values.items() if k != "by_year"}
            for rule, values in capacity[stage].items()
        }
        for stage in ("development", "validation")
    }
    OUTPUT.write_text(
        json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8"
    )
    print(report["audit"], "latest", len(latest))


if __name__ == "__main__":
    main()
