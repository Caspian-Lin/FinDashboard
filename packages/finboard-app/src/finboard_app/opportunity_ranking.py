"""Join bounded C scan pages before assigning relative ranks. No caller-supplied factors."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from finboard_backtest.single_rank import ROUND1, rank_order, scores

type Row = dict[str, Any]
RULE = ROUND1[0]
MAX_POOLS = 4
TTL = 900.0


@dataclass(frozen=True, slots=True)
class Signal:
    symbol: str
    link: str
    price: float
    pe: float
    pb: float
    risk: float
    turnover: float
    recovery: float


@dataclass
class Pages:
    touched: float
    pages: dict[int, tuple[Signal, ...]] = field(default_factory=dict)


def rank(signals: list[Signal]) -> list[Row]:
    if not signals:
        return []
    pe = np.array([s.pe for s in signals])
    values = {
        "value": -pe,
        "quality": np.array([s.pb for s in signals]) / pe,
        "defense": -np.array([s.risk for s in signals]),
        "quiet": -np.array([s.turnover for s in signals]),
        "recover": np.array([s.recovery for s in signals]),
    }
    if not all(np.isfinite(v).all() for v in values.values()):
        raise ValueError("opportunity_invalid_rank_input")
    points = scores(values, RULE)
    totals = points.sum(axis=1)
    order = rank_order(points, np.array([s.symbol for s in signals]))
    return [
        {
            "symbol": signals[i].symbol,
            "close": signals[i].price,
            "link": signals[i].link,
            "score": round(float(totals[i]), 6),
            "parts": [round(float(x), 6) for x in points[i]],
        }
        for i in order[:3]
    ]


class RankingCache:
    """Only release-derived data. No user holdings, account IDs or supplied scores."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pools: dict[str, Pages] = {}

    def record(
        self,
        key: str,
        *,
        offset: int,
        total: int,
        size: int,
        scanned: int,
        hits: list[Signal],
        incomplete: bool = False,
    ) -> Row:
        out: Row = {
            "complete": False,
            "policy": "C_screen_F_rank_v1",
            "factors": RULE.factors(),
            "matched": 0,
            "top": [],
            "verified": False,
        }
        with self._lock:
            now = time.monotonic()
            self._pools = {k: v for k, v in self._pools.items() if now - v.touched <= TTL}
            if (
                not 0 <= offset < total <= 10000
                or size < 1
                or offset % size
                or scanned != min(size, total - offset)
                or len(hits) > scanned
            ):
                return out
            if incomplete:
                self._pools.pop(key, None)
                return out
            if not offset:
                self._pools.setdefault(key, Pages(now))
            pool = self._pools.get(key)
            if pool is None:
                return out
            pool.touched = now
            if len(self._pools) > MAX_POOLS:
                self._pools.pop(min(self._pools, key=lambda k: self._pools[k].touched))
            pool.pages[offset] = tuple(hits)
            if offset + scanned != total or any(i not in pool.pages for i in range(0, total, size)):
                return out
            signals = [s for pos in range(0, total, size) for s in pool.pages[pos]]
        if len({s.symbol for s in signals}) != len(signals):
            return out
        out.update(complete=True, matched=len(signals), top=rank(signals))
        return out


SCAN_RANKS = RankingCache()
