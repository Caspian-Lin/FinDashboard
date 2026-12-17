"""Join bounded C scan pages before assigning relative ranks. No caller-supplied factors."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from finboard_backtest.single_rank import ROUND1, RankSignal, Rule, rank_signals

type Row = dict[str, Any]
RULE = ROUND1[0]
MAX_POOLS = 4
TTL = 900.0


@dataclass
class Pages:
    touched: float
    pages: dict[int, tuple[RankSignal, ...]] = field(default_factory=dict)


class RankingCache:
    """Only release-derived data. No user holdings, account IDs or supplied scores."""

    def __init__(
        self, rule: Rule = RULE, *, policy: str = "C_screen_F_rank_v1", minimum: int = 1
    ) -> None:
        self._rule = rule
        self._policy = policy
        self._minimum = minimum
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
        hits: list[RankSignal],
        incomplete: bool = False,
    ) -> Row:
        out: Row = {
            "complete": False,
            "policy": self._policy,
            "factors": self._rule.factors(),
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
        out.update(
            complete=True,
            matched=len(signals),
            top=rank_signals(signals, self._rule) if len(signals) >= self._minimum else [],
        )
        return out


SCAN_RANKS = RankingCache()
