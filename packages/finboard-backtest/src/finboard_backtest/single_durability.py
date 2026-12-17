"""Historical dividend continuity and downside risk in a single slot."""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise

import numpy as np

from .opportunity_data import Vector
from .single_account import Ledger, Row
from .single_market import ANCHORS, Market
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

    def _pick(self, i: int) -> tuple[int, int, list[Row]] | None:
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
            basic_pool(row, self.cash, self.pressure, min_turnover=0.0002)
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
        best = 0 if self.baseline else int(rank_order(points, codes)[0])
        return (
            int(idx[best]),
            len(idx),
            [
                {
                    "symbol": str(codes[best]),
                    "score": round(float(points[best].sum()), 6),
                    "parts": np.round(points[best], 6).tolist(),
                }
            ],
        )


def durability(m: Market) -> Row:
    if str(m.days[-1]) != "2023-12-29":
        raise ValueError("single_duration_locked")
    rows = []
    for horizon, target in ((20, 5), (60, 8)):
        rule = Rule(
            f"durable_{horizon}",
            "连续现金分红",
            "Dividend continuity",
            {"floor": 25, "yield": 20, "drawdown": 20, "downside": 20, "large": 15},
            horizon,
            target,
        )
        led = Durable(m, rule)
        led.run("2018-01-01", "2023-12-29")
        stress = Durable(m, rule, pressure=2).run("2018-01-01", "2023-12-29")
        code = Durable(m, rule, baseline=True).run("2018-01-01", "2023-12-29")
        rows.append(
            {
                "account": led.stats(),
                "pressure": stress.stats(),
                "baseline": code.stats(),
                "trades": led.trades,
                "factors": rule.factors(),
            }
        )
    return {"version": "durability_647_v1", "anchors": ANCHORS, "verified": False, "results": rows}
