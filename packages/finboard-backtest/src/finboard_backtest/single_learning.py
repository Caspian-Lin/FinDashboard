"""Two frozen rolling estimators for #647. No fit uses a not-yet-closed label."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from .opportunity_data import Vector
from .single_account import INITIAL, Ledger, Row
from .single_market import ANCHORS, Market
from .single_rank import Rule, basic_pool, percentile

COLUMNS = (
    "overnight",
    "intraday",
    "max_daily",
    "amplitude",
    "pe",
    "pb",
    "profitability",
    "yield",
    "size",
    "turnover",
    "turn_ratio",
    "risk",
    "ret5",
)
type Pick = tuple[int, int, list[Row]] | None


def inputs(m: Market, i: int, cash: float, pressure: int) -> tuple[Vector, Vector] | None:
    if i < 20:
        return None
    row = {k: v[i] for k, v in m.data.items()}
    eligible = basic_pool(row, cash, pressure)
    if np.count_nonzero(eligible) < 100:
        return None
    days = slice(i - 19, i + 1)
    closes = m["close"][i - 20 : i + 1] * m["factor"][i - 20 : i + 1]
    opening = m["opening"][days]
    with np.errstate(invalid="ignore", divide="ignore"):
        fields = (
            np.log(opening * m["factor"][days] / closes[:-1]).sum(0),
            np.log(m["close"][days] / opening).sum(0),
            (closes[1:] / closes[:-1] - 1).max(0),
            ((m["high"][days] - m["low"][days]) / opening).mean(0),
            row["pe"],
            row["pb"],
            row["pb"] / row["pe"],
            row["yield_ttm"],
            row["cap"],
            row["turnover"],
            row["turn_ratio"],
            row["risk"],
            row["ret5"],
        )
    for col in fields:
        eligible &= np.isfinite(col)
    idx = np.flatnonzero(eligible)
    if len(idx) < 100:
        return None
    return idx, np.column_stack([percentile(col[idx]) for col in fields]) - 0.5


@dataclass
class Trial(Ledger):
    """One counterfactual training label. Never start another trade at exit."""

    once: Pick = None

    def _pick(self, i: int) -> Pick:
        result, self.once = self.once, None
        return result


def historical_label(
    m: Market, rule: Rule, i: int, stock: int, stop: int
) -> tuple[str, float | None]:
    if not 0 <= i < stop <= len(m.days):
        raise ValueError("single_training_cutoff")
    ledger = Trial(m, rule, once=(stock, 1, []))
    for t in range(i, stop):
        ledger.step(t)
        if ledger.slot is None:
            break
    r = ledger.trades[0]
    if ledger.issues:
        return "unresolved", None
    if r["status"] != "closed":
        return str(r["status"]), None
    return "closed", float(r["net"])


def ridge(xs: list[Vector], ys: list[Vector]) -> Vector:
    """Day-balanced average loss with unpenalized intercept."""
    if not xs or len(xs) != len(ys):
        raise ValueError("single_training_sample")
    p = xs[0].shape[1] + 1
    a = np.eye(p) * 0.01
    a[0, 0] = 0
    b = np.zeros((p, 2))
    for x, y in zip(xs, ys, strict=True):
        design = np.column_stack([np.ones(len(x)), x])
        outcomes = np.column_stack([y > 0, np.clip(y, -0.2, 0.2)])
        den = len(x) * len(xs)
        a += design.T @ design / den
        b += design.T @ outcomes / den
    return np.asarray(np.linalg.solve(a, b))


def fit(m: Market, rule: Rule, year: int) -> tuple[Vector, Row]:
    start = int(m.days.searchsorted(np.datetime64(f"{year - 3}-01-01")))
    stop = int(m.days.searchsorted(np.datetime64(f"{year}-01-01")))
    if stop <= start or stop >= len(m.days):
        raise ValueError("single_training_window")
    seen: Counter[str] = Counter()
    xs: list[Vector] = []
    ys: list[Vector] = []
    for i in range(start, stop, 5):
        row = inputs(m, i, INITIAL, 1)
        if row is None:
            continue
        ids, values = row
        keep, labels = [], []
        sample = np.random.default_rng(647 + i).choice(len(ids), min(len(ids), 64), replace=False)
        for j in sample:
            status, ret = historical_label(m, rule, i, int(ids[j]), stop)
            seen[status] += 1
            if ret is not None:
                keep.append(j)
                labels.append(ret)
        if keep:
            xs.append(values[keep])
            ys.append(np.asarray(labels))
    coefs = ridge(xs, ys)
    return coefs, {
        "prediction_year": year,
        "first": str(m.days[start]),
        "last": str(m.days[stop - 1]),
        "days": len(xs),
        "labels": dict(seen),
        "coefficients": np.round(coefs, 10).tolist(),
    }


@dataclass
class Rolling(Ledger):
    weights: dict[int, Vector] = field(default_factory=dict)

    def _pick(self, i: int) -> Pick:
        row = inputs(self.market, i, self.cash, self.pressure)
        if row is None:
            return None
        idx, x = row
        year = int(str(self.market.days[i])[:4])
        coef = self.weights[year]
        win, net = (coef[0] + x @ coef[1:]).T
        keep = np.flatnonzero((win >= 0.55) & (net >= 0.006))
        if not len(keep):
            return None
        scores = win + 5 * net
        j = int(keep[0]) if self.baseline else int(keep[np.argmax(scores[keep])])
        sid = int(idx[j])
        return (
            sid,
            len(keep),
            [
                {
                    "symbol": self.market.codes[sid],
                    "win_score": round(float(win[j]), 6),
                    "return_score": round(float(net[j]), 6),
                }
            ],
        )


def rolling_account(
    m: Market, rule: Rule, weights: dict[int, Vector], pressure: int = 1, *, baseline: bool = False
) -> Rolling:
    ledger = Rolling(m, rule, pressure=pressure, baseline=baseline, weights=weights)
    ledger.run("2018-01-01", "2023-12-29")
    return ledger


def learning(m: Market) -> Row:
    if str(m.days[-1]) != "2023-12-29":
        raise ValueError("single_learning_window_locked")
    results = []
    for horizon, target in ((5, 3), (20, 5)):
        rule = Rule(f"ridge_{horizon}", "滚动学习", "Rolling", {"learned": 100}, horizon, target)
        weights: dict[int, Vector] = {}
        fits = []
        for year in range(2018, 2024):
            weights[year], info = fit(m, rule, year)
            fits.append(info)

        led = rolling_account(m, rule, weights)
        result: Row = {
            "fits": fits,
            "account": led.stats(),
            "pressure": rolling_account(m, rule, weights, 2).stats(),
            "baseline": rolling_account(m, rule, weights, baseline=True).stats(),
            "choices": [
                {
                    "day": r["day"],
                    "pool": r["pool"],
                    **r["top"][0],
                    "status": r["status"],
                    "profit": r["profit"],
                }
                for r in led.trades
            ],
        }
        results.append(result)
        print(
            rule.key,
            result["account"]["closed"],
            result["account"]["win_rate"],
            result["account"]["total_return"],
            result["pressure"]["total_return"],
            flush=True,
        )
    return {
        "version": "rolling_647_v1",
        "anchors": ANCHORS,
        "verified": False,
        "columns": ["intercept", *COLUMNS],
        "results": results,
    }
