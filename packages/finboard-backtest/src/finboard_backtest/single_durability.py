"""Historical dividend continuity and downside risk in a single slot."""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise
from urllib.parse import urlencode

import numpy as np

from .opportunity_data import Vector
from .single_account import Ledger, Row, Slot
from .single_market import ANCHORS, BARS, Market
from .single_rank import Rule, basic_pool, rank_order, scores


def minimum_yield(m: Market, year: int) -> Vector:
    limits = [
        int(m.days.searchsorted(np.datetime64(f"{y}-01-01"))) for y in range(year - 3, year + 1)
    ]
    if limits[-1] >= len(m.days) or m.days[0] > np.datetime64(f"{year - 3}-01-31"):
        raise ValueError("single_missing_years")
    floor = np.full(len(m.codes), np.inf)
    for start, end in pairwise(limits):
        if end <= start or m.days[end - 1] < np.datetime64(str(m.days[start])[:4] + "-12-01"):
            raise ValueError("single_missing_years")
        paid = np.zeros(len(m.codes), dtype=bool)
        for (i, j), action in m.actions.items():
            if (
                start <= i < end
                and action.cash > 0
                and 0 <= action.record < i
                and i <= action.pay < limits[-1]
            ):
                paid[j] = True
        floor = np.minimum(floor, np.where(paid, m["yield_ttm"][end - 1], 0.0))
    return floor


@dataclass
class Durable(Ledger):
    floors: dict[int, Vector] = field(default_factory=dict)

    extend: bool = False

    def _expired(self, i: int, s: Slot) -> bool:
        if not self.extend:
            return super()._expired(i, s)
        extensions = s.row.get("extensions", [])
        if i - s.entered + 1 < self.rule.sessions * (len(extensions) + 1):
            return False
        if len(extensions) >= 2 or s.pending_shares or not self.market["tradable"][i, s.sid]:
            return True
        budget = round(self.cash + s.qty * s.last, 2)
        found = self._rank(i, budget)
        if found is None or found[0] != s.sid:
            return True
        s.row.setdefault("extensions", []).append(
            {"day": str(self.market.days[i]), "pool": found[1], "budget": budget, **found[2][0]}
        )
        return False

    def _pick(self, i: int) -> tuple[int, int, list[Row]] | None:
        return self._rank(i, self.cash)

    def _rank(self, i: int, budget: float) -> tuple[int, int, list[Row]] | None:
        if i < 120:
            return None
        m = self.market
        row = {k: v[i] for k, v in m.data.items()}
        year = int(str(m.days[i])[:4])
        if year not in self.floors:
            self.floors[year] = minimum_yield(m, year)
        floor = self.floors[year]
        div = row["yield_ttm"]
        cap = row["cap"]
        idx = np.flatnonzero(
            basic_pool(row, budget, self.pressure, min_turnover=0.0002)
            & (floor >= 0.02)
            & (div >= 0.03)
            & (cap >= 20e9)
            & np.isfinite(cap)
            & np.isfinite(floor)
            & (div * row["pe"] <= 0.80)
        )
        sl = slice(i - 120, i + 1)
        prices = m["close"][sl, idx] * m["factor"][sl, idx]
        complete = (np.isfinite(prices) & (prices > 0) & m["tradable"][sl, idx]).all(axis=0)
        idx = idx[complete]
        if len(idx) < 5:
            return None
        prices = prices[:, complete]
        drawdown = (prices / np.maximum.accumulate(prices, axis=0) - 1).min(axis=0)
        negative = np.minimum(0, prices[1:] / prices[:-1] - 1)
        downside = np.sqrt(np.mean(negative**2, axis=0))
        values = {
            "floor": floor[idx],
            "yield": div[idx],
            "drawdown": drawdown,
            "downside": -downside,
            "large": cap[idx],
        }
        points = scores(values, self.rule)
        codes = np.array([m.codes[j] for j in idx])
        order = np.arange(len(idx)) if self.baseline else rank_order(points, codes)
        top = []
        for j in order[:3]:
            symbol = str(codes[j])
            top.append(
                {
                    "symbol": symbol,
                    "close": float(row["close"][idx[j]]),
                    "link": "/research/symbol?"
                    + urlencode({"symbol": symbol, "date": str(m.days[i]), "release": BARS}),
                    "score": round(float(points[j].sum()), 6),
                    "parts": np.round(points[j], 6).tolist(),
                }
            )
        return int(idx[order[0]]), len(idx), top


def income_rule(horizon: int = 20, target: int = 5) -> Rule:
    return Rule(
        f"durable_{horizon}",
        "连续现金分红",
        "Dividend continuity",
        {"floor": 25, "yield": 20, "drawdown": 20, "downside": 20, "large": 15},
        horizon,
        target,
    )


def durability(m: Market, *, extend: bool = False) -> Row:
    if str(m.days[-1]) != "2023-12-29":
        raise ValueError("single_duration_locked")
    rows = []
    for horizon, target in ((20, 5), (60, 8)):
        rule = income_rule(horizon, target)
        led = Durable(m, rule, extend=extend)
        led.run("2018-01-01", "2023-12-29")
        stress = Durable(m, rule, pressure=2, extend=extend).run("2018-01-01", "2023-12-29")
        code = Durable(m, rule, baseline=True, extend=extend).run("2018-01-01", "2023-12-29")
        rows.append(
            {
                "account": led.stats(),
                "pressure": stress.stats(),
                "baseline": code.stats(),
                "trades": led.trades,
                "factors": rule.factors(),
            }
        )
    version = "carry_647_v1" if extend else "durability_647_v1"
    return {"version": version, "anchors": ANCHORS, "verified": False, "results": rows}
