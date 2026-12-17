"""Reproduce #641 from local frozen releases, without a database or broker."""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from finboard_backtest.opportunities import (
    COST,
    POLICY,
    RULES,
    Plan,
    evaluate,
    features,
    independent,
    summary,
)
from finboard_backtest.opportunity_data import Sample, Vector, eligible_stock
from finboard_data.releases import load_dataset_release

ANCHORS = {
    "desktop-full-bars-none-20150105-20261127-v11": "d05231837e8c673f0a09eaaeba3cd3c97dfbf1371fd7db27f1170bfafe478490",
    "desktop-full-daily-metrics-20150105-20261127-v4": "429c2e98e6cca91774560118b00283892b3c16fb446ee5b5c66b560df9678c92",
    "desktop-full-equity-execution-daily-20150105-20261127-v13": "e5fc6b5b241c2fe80df8d5972e3a3538ef736f44694641a2e4f2154950bc8dc3",
}
PLAN = Plan()
type Events = dict[str, Vector]
type Result = dict[str, Any]


def interval(days: Vector, value: Vector) -> list[float] | None:
    if len(value) == 0:
        return None
    months, blocks = np.unique(days.astype("datetime64[M]"), return_inverse=True)
    n = len(months)
    counts = np.bincount(blocks)
    sums = np.bincount(blocks, value)
    sample = np.random.default_rng(641).integers(n, size=(2000, n))
    lower, upper = np.quantile(
        sums[sample].sum(axis=1) / counts[sample].sum(axis=1), [0.025, 0.975]
    )
    return [float(lower), float(upper)]


def describe(days: Vector, rows: list[Events], ctrl: Vector) -> Result:
    events = {k: np.concatenate([r[k] for r in rows]) for k in rows[0]}
    result = summary(events)
    complete = events["status"] == "closed"
    d = events["day"][complete]
    net = events["net"][complete]
    count, wins, total = ctrl[:, d]
    paired = count > 0
    stress = events["stress"]
    years = days[events["day"]].astype("datetime64[Y]").astype(str)
    result.update(
        wins=int((net > 0).sum()),
        dates=len(np.unique(d)),
        win_ci=interval(days[d], net > 0),
        stress_closed=int(np.isfinite(stress).sum()),
        stress_net=float(np.nanmean(stress)) if np.isfinite(stress).any() else None,
        by_year={
            str(y): summary({k: v[years == y] for k, v in events.items()}) for y in np.unique(years)
        },
        paired=int(paired.sum()),
        control_win=None,
        control_net=None,
        lift=None,
        lift_ci=None,
    )
    if paired.any():
        win_control = wins[paired] / count[paired]
        lift = (net[paired] > 0) - win_control
        result.update(
            control_win=float(win_control.mean()),
            control_net=float((total[paired] / count[paired]).mean()),
            lift=float(lift.mean()),
            lift_ci=interval(days[d[paired]], lift),
            net_lift=float((net[paired] - total[paired] / count[paired]).mean()),
        )
    return result


def acceptable(r: Result) -> bool:
    return bool(
        r["closed"] >= 200 and r["dates"] >= 50 and r["mean_net"] > 0 and r.get("net_lift", 0) > 0
    )


def capacity(sample: Sample, cuts: dict[str, tuple[str, str]], symbols: list[str]) -> Result:
    days = sample.days
    base = np.zeros(len(days))
    down = np.zeros_like(base)
    controls = np.zeros((3, len(days)))
    basket: dict[int, list[tuple[str, float, float, float]]] = {}
    for code in sorted(symbols):
        tape = sample.read(code)
        f = features(tape, PLAN)
        base += f.base
        down += f.mask("A")
        for i in np.flatnonzero(f.mask("B")):
            basket.setdefault(int(i), []).append(
                (code, tape.pe[i], f.risk[i], tape.pb[i] / tape.pe[i])
            )
        rows = evaluate(tape, np.flatnonzero(f.base), PLAN)
        keep = rows["status"] == "closed"
        index = rows["day"][keep]
        values = rows["net"][keep]
        controls[0, index] += 1
        controls[1, index] += values > 0
        controls[2, index] += values
    report: Result = {"ranges": cuts, "anchors": ANCHORS, "policy": "single_slot_v1"}
    for period, (a, b) in cuts.items():
        report[period] = {}
        lo, hi = (
            days.searchsorted(np.datetime64(a)),
            days.searchsorted(np.datetime64(b), side="right") - 11,
        )
        for variant in ("D", "E"):
            ctrl = controls.copy()
            scores: list[Events] = []
            wait = -1
            for day in range(lo, hi):
                if day <= wait or base[day] < 100 or down[day] < 0.2 * base[day]:
                    continue
                choices = [x for x in basket.get(day, []) if variant == "D" or x[3] >= 0.10]
                if not choices:
                    continue
                # Equal-rank ties share the first position in each component.
                pe = np.asarray([x[1] for x in choices])
                risk = np.asarray([x[2] for x in choices])
                rank = np.sort(pe).searchsorted(pe) + np.sort(risk).searchsorted(risk)
                stock = choices[int(rank.argmin())][0]
                wait = day + 11
                tape = sample.read(stock)
                current = evaluate(tape, np.array([day]), PLAN)
                current["stress"] = evaluate(tape, np.array([day]), PLAN, pressure=2)["net"]
                scores.append(current)
                if current["status"][0] == "closed":
                    net = current["net"][0]
                    ctrl[:, day] -= np.array([1, net > 0, net])
            report[period][variant] = describe(days, scores, ctrl) if scores else {"total": 0}
    return report


def run(root: Path, prior: Result | None, workers: int, *, small: bool = False) -> Result:
    rels = tuple(load_dataset_release(root / key) for key in ANCHORS)
    if {r.release_id: r.release_checksum for r in rels} != ANCHORS:
        raise ValueError("unexpected data release")
    if prior:
        if (
            prior["anchors"] != ANCHORS
            or prior["policy"] != POLICY
            or prior["selected"] not in RULES
        ):
            raise ValueError("invalid development record")
        rules: tuple[str, ...] = (prior["selected"],)
        cuts = {"holdout": ("2024-01-01", "2026-11-27")}
    else:
        rules = RULES
        cuts = {
            "development": ("2016-01-01", "2020-12-31"),
            "validation": ("2021-01-01", "2023-12-29"),
        }
    sample = Sample.prepare(root, rels, date.fromisoformat(list(cuts.values())[-1][1]))
    days = sample.days
    symbols = [s.code for s in sample.bars.instruments if eligible_stock(s)]
    if small:
        if prior:
            raise ValueError("capacity study excludes the holdout")
        return capacity(sample, cuts, symbols)
    study: dict[tuple[str, str], list[Events]] = {(period, r): [] for period in cuts for r in rules}
    controls = {k: np.zeros((3, len(days))) for k in study}
    ranges = {
        p: (
            days.searchsorted(np.datetime64(a)),
            days.searchsorted(np.datetime64(b), side="right") - PLAN.sessions - 1,
        )
        for p, (a, b) in cuts.items()
    }

    def observe(code: str) -> dict[tuple[str, str], tuple[Events, Vector, Vector]]:
        tape = sample.read(code)
        f = features(tape, PLAN)
        out = {}
        for p, (lo, hi) in ranges.items():
            base = np.flatnonzero(f.base[lo:hi]) + lo
            all_rows = evaluate(tape, base, PLAN)
            for rule in rules:
                mask = f.mask(rule)[base]
                chosen = independent(base[mask], PLAN.sessions)
                ix = np.searchsorted(base, chosen)
                sub = {k: v[ix] for k, v in all_rows.items()}
                sub["stress"] = evaluate(tape, chosen, PLAN, pressure=2)["net"]
                other = ~mask & (all_rows["status"] == "closed")
                out[p, rule] = (sub, base[other], all_rows["net"][other])
        return out

    print(f"Reading {len(symbols)} stocks, {cuts} ...", flush=True)
    with ThreadPoolExecutor(workers) as pool:
        for start in range(0, len(symbols), 100):
            for output in pool.map(observe, symbols[start : start + 100]):
                for key, (sub, d, net) in output.items():
                    study[key].append(sub)
                    ctrl = controls[key]
                    ctrl[0, d] += 1
                    ctrl[1, d] += net > 0
                    ctrl[2, d] += net
            print(start + len(symbols[start : start + 100]), flush=True)
    result: Result = {
        "policy": POLICY,
        "anchors": ANCHORS,
        "stocks": len(symbols),
        "cost": COST,
        "ranges": cuts,
        "quality": [r.quality_status.value for r in rels],
    }
    for p in cuts:
        result[p] = {r: describe(days, study[p, r], controls[p, r]) for r in rules}
    if not prior:
        valid = result["validation"]
        approved = [r for r in rules if acceptable(valid[r])]
        result["selected"] = max(approved or rules, key=lambda r: valid[r]["win_rate"] or 0)
        result["validation_passed"] = bool(approved)
    else:
        result["selected"] = rules[0]
        r = result["holdout"][rules[0]]
        result["threshold_passed"] = bool(
            prior["validation_passed"]
            and acceptable(r)
            and r["win_rate"] >= 0.55
            and r["lift"] >= 0.03
            and (r["stress_net"] or 0) > 0
            and r["win_ci"][0] > 0.50
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("data_releases"))
    parser.add_argument("--development", type=Path, help="Only for the single historical holdout")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--capacity", action="store_true")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    previous = (
        json.loads(args.development.read_text(encoding="utf-8")) if args.development else None
    )
    doc = run(args.root, previous, args.workers, small=args.capacity)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(doc, stream, allow_nan=False, indent=2)
        stream.write("\n")
