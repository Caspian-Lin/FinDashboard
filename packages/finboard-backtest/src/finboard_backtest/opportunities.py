"""Historical manual long-only observations. No orders, account or position access."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from .opportunity_data import Tape, Vector

RULES = ("A", "B", "C")
POLICY = "main_pullback_v1"
COST = {"commission": 0.0003, "minimum": 5, "sell_tax": 0.001, "slippage_bps": 10}


@dataclass(frozen=True, slots=True)
class Plan:
    budget: int = 5000
    sessions: int = 10
    target: int = 5

    def __post_init__(self) -> None:
        if not (
            1 <= self.budget <= 500000 and self.sessions in (5, 10, 20) and 1 <= self.target <= 30
        ):
            raise ValueError("opportunity_invalid_plan")


@dataclass(frozen=True, slots=True)
class Factors:
    base: Vector
    ret5: Vector
    risk: Vector
    cheap: Vector

    def mask(self, rule: str) -> Vector:
        if rule not in RULES:
            raise ValueError("opportunity_unknown_rule")
        hit = self.base & (self.ret5 <= (-0.08 if rule == "C" else -0.05) + 1e-12)
        if rule != "A":
            hit &= self.cheap & (self.risk <= 0.025)
        return hit


def buy_cost(gross: Vector, pressure: int = 1) -> Vector:
    return np.asarray(gross + pressure * (gross * 0.001 + np.maximum(5.0, gross * 0.0003)))


def features(t: Tape, plan: Plan) -> Factors:
    n = len(t.days)
    if n < 21:
        raise ValueError("opportunity_insufficient_history")
    price = np.where(t.tradable, t.close * t.factor, np.nan)
    ret = np.full(n, np.nan)
    risk = np.full(n, np.nan)
    ret[5:] = price[5:] / price[:-5] - 1
    daily = price[1:] / price[:-1] - 1
    risk[20:] = np.std(np.lib.stride_tricks.sliding_window_view(daily, 20), axis=1, ddof=1)
    base = (
        t.eligible
        & np.isfinite(risk)
        & (t.close >= 3)
        & (buy_cost(t.close * 100) <= plan.budget)
        & (t.pe > 0)
        & (t.pe <= 40)
        & (t.pb > 0)
        & (t.pb <= 5)
        & (t.turnover >= 0.002)
        & (t.turnover <= 0.10)
    )
    return Factors(base, ret, risk, t.pe <= 25)


def independent(indices: Vector, horizon: int) -> Vector:
    """Suppress overlapping signals per stock, even if the initial entry failed."""
    chosen = []
    last = -horizon - 2
    for i in indices:
        if i > last + horizon + 1:
            chosen.append(i)
            last = i
    return np.asarray(chosen, dtype=np.int64)


def _net(entry: Vector, exit_price: Vector, quantity: Vector, pressure: int) -> Vector:
    gross = quantity * exit_price
    sale = gross - pressure * (gross * 0.002 + np.maximum(5.0, gross * 0.0003))
    paid = buy_cost(quantity * entry, pressure)
    return np.asarray(sale / paid - 1)


def evaluate(t: Tape, signals: Vector, plan: Plan, *, pressure: int = 1) -> dict[str, Vector]:
    """Score a set of signal dates on the fixed session grid. Never read beyond the cut."""
    h = plan.sessions
    end = len(t.days) - 1
    tomorrow = np.minimum(signals + 1, end)
    entry = t.opening[tomorrow]
    price = np.where(np.isfinite(entry) & (entry > 0), entry, 1.0)
    lots = np.maximum(
        0.0,
        np.floor(
            np.minimum(
                (plan.budget - 5 * pressure) / (1 + 0.001 * pressure),
                plan.budget / (1 + 0.0013 * pressure),
            )
            / (100 * price)
        ),
    )
    qty = 100 * lots
    gap = np.abs(entry / t.close[signals] - 1)
    ok = (
        t.tradable[tomorrow]
        & t.eligible[tomorrow]
        & (entry < t.up[tomorrow])
        & (entry > t.down[tomorrow])
        & (gap <= 0.03 + 1e-12)
        & (qty > 0)
        & (signals < end)
        & (t.factor[tomorrow] == t.factor[signals])
    )
    status = np.full(len(signals), "no_entry", dtype="<U24")
    status[~t.tradable[tomorrow]] = "entry_unavailable"
    status[(entry >= t.up[tomorrow]) | (entry <= t.down[tomorrow])] = "entry_at_limit"
    status[gap > 0.03 + 1e-12] = "entry_gap"
    status[qty == 0] = "budget_short"
    status[ok] = "pending"
    status[signals == end] = "awaiting_open"
    mature = ok & (signals + h + 1 <= end)
    end_day = np.minimum(signals + h, end)
    # Integer cents, rounded up. A daily high only documents a touch.
    line = np.ceil(np.rint(price * 100) * (100 + plan.target) / 100) / 100
    touch = np.full(len(signals), -1, dtype=int)
    confirm = touch.copy()
    path = mature.copy()
    for delta in range(2, h + 1):
        day = np.minimum(signals + delta, end)
        path &= t.tradable[day] & (t.factor[day] == t.factor[tomorrow])
        first_high = path & (touch < 0) & (t.high[day] >= line)
        first_close = path & (confirm < 0) & (t.close[day] >= line)
        touch[first_high] = day[first_high]
        confirm[first_close] = day[first_close]
    sale = np.minimum(np.where(confirm >= 0, confirm, end_day) + 1, end)
    fixed = np.minimum(end_day + 1, end)
    status[mature] = "incomplete_path"
    status[path] = "exit_unavailable"
    complete = path.copy()
    for day in (fixed, sale):
        complete &= (
            t.tradable[day] & (t.factor[day] == t.factor[tomorrow]) & (t.opening[day] > t.down[day])
        )
    status[complete] = "closed"
    return {
        "day": signals,
        "status": status,
        "entry": np.where(ok, price, np.nan),
        "shares": np.where(ok, qty, 0),
        "target": np.where(ok, line, np.nan),
        "touch": np.where(path, touch, -1),
        "confirm": np.where(path, confirm, -1),
        "path": path,
        "up": path & (t.close[end_day] > entry),
        "exit": np.where(complete, sale, -1),
        "net": np.where(complete, _net(price, t.opening[sale], qty, pressure), np.nan),
        "hold": np.where(complete, _net(price, t.opening[fixed], qty, pressure), np.nan),
    }


def summary(events: dict[str, Vector]) -> dict[str, Any]:
    state = events["status"]
    path = events["path"]
    complete = state == "closed"
    net = events["net"][complete]
    hold = events["hold"][complete]

    def rate(mask: Vector) -> float | None:
        return float(mask[path].mean()) if path.any() else None

    return {
        "total": len(state),
        "paths": int(path.sum()),
        "closed": len(net),
        "states": {
            str(k): int(v) for k, v in zip(*np.unique(state, return_counts=True), strict=True)
        },
        "touch_rate": rate(events["touch"] >= 0),
        "close_rate": rate(events["confirm"] >= 0),
        "up_rate": rate(events["up"]),
        "win_rate": float((net > 0).mean()) if len(net) else None,
        "mean_net": float(net.mean()) if len(net) else None,
        "mean_hold": float(hold.mean()) if len(net) else None,
        "p05": float(np.quantile(net, 0.05)) if len(net) else None,
        "mean_loss": float(net[net < 0].mean()) if (net < 0).any() else None,
    }
