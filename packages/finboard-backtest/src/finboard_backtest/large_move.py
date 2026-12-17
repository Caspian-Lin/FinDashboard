"""Seven fixed #653 screens. A signal can see the deciding close and its history only."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

from .opportunity_data import MAIN, Vector
from .single_account import Ledger, Row, Slot, fees, lots
from .single_market import Market
from .single_rank import Rule, percentile, rank_order

START = "2020-01-13"
SPLIT = "2023-12-29"
RECENT = "2024-01-02"
END = "2026-11-27"
LABELS = {
    "M": "主板蓄势突破",
    "T": "主板电子与软件突破",
    "G": "创业板蓄势突破",
    "S": "科创板蓄势突破",
    "P": "主板放量突破后缩量回踩",
    "V": "传统周期超跌修复",
    "R": "主板普跌修复",
}
WEIGHTS = {"prior_pressure": 30, "activity": 15, "recover": 20, "setup": 20, "prior_move": 15}
CYCLICAL = (6, 7, 8, 9, 10, 17, 22, 25, 26, 30, 31, 32, 33, 34, 44, 47, 48, 53, 54, 55)


def rule_for(key: str) -> Rule:
    return Rule(key, LABELS[key], key, WEIGHTS, sessions=60, target=20)


def quantity(cash: float, price: float, pressure: int, *, star: bool) -> int:
    if not star:
        return lots(cash, price, pressure)
    # STAR: the initial minimum is not a multiple. Test gross plus rounded costs.
    n = round(cash * 100) // round(price * 100)
    while n >= 200:
        gross = round(price * n, 2)
        if round(gross + fees(gross, sell=False, pressure=pressure), 2) <= cash:
            return n
        n -= 1
    return 0


@dataclass(frozen=True)
class Pool:
    ids: Vector
    fields: Vector


type Book = dict[tuple[str, bool], dict[int, Pool]]


def add(book: Book, key: str, control: bool, i: int, ok: Vector, *features: Vector) -> None:
    ids = np.flatnonzero(ok)
    if not len(ids):
        return
    fields = np.column_stack([x[ids] for x in features])
    if control:
        fields = fields[:, 2:]
    valid = np.isfinite(fields).all(axis=1)
    if valid.any():
        ids, fields = ids[valid], fields[valid]
        prior = book[key, control].get(i)
        if prior is not None:  # A retest can have different breakout dates for different stocks.
            ids = np.concatenate((prior.ids, ids))
            fields = np.vstack((prior.fields, fields))
        book[key, control][i] = Pool(ids, fields)


def pressure(location: Vector, turnover: Vector) -> Vector:
    """Mean signed close location weighted by turnover. No investor identities."""
    return np.asarray(((2 * location - 1) * turnover).sum(axis=0) / turnover.sum(axis=0))


def proportion(gate: Vector, up: Vector) -> float:
    return float(up[gate].mean()) if gate.any() else 0.0


def screens(m: Market, boards: list[str], mapping: dict[str, int]) -> Book:
    if len(boards) != len(m.codes) or any(b not in (*MAIN, "star", "chinext") for b in boards):
        raise ValueError("large_move_boards")
    board = np.array(boards)
    industry = np.array([mapping.get(code[:6], -1) for code in m.codes])
    main = np.isin(board, list(MAIN))
    groups = {"M": main, "G": board == "chinext", "S": board == "star"}
    technology = main & np.isin(industry, [39, 65])
    traditional = main & np.isin(industry, CYCLICAL)
    book: Book = {(k, c): {} for k in LABELS for c in (False, True)}
    history: deque[float] = deque(maxlen=5)
    breaks: deque[tuple[int, Vector, Vector, Vector]] = deque(maxlen=10)
    first = max(60, int(m.days.searchsorted(np.datetime64(START))) - 10)
    with np.errstate(invalid="ignore", divide="ignore"):
        close = m["close"] * m["factor"]
        high = m["high"] * m["factor"]
        turn = m["turnover"]
        loc = m["recovery"]
        for i in range(first, len(m.days)):
            price = m["close"][i]
            visible = m["eligible"][i] & m["tradable"][i]
            recent = slice(i - 20, i)
            past = slice(i - 60, i)
            base = (
                visible
                & m["tradable"][past].all(0)
                & (price >= 3)
                & (price < m["up"][i])
                & (price > m["down"][i])
                & (turn[i] >= 0.005)
                & (turn[i] <= 0.18)
                & (m["cap"][i] >= 2e9)
            )
            day = close[i] / close[i - 1] - 1
            r60 = close[i] / close[i - 60] - 1
            prev = close[i - 1] / close[i - 21] - 1
            r20 = close[i] / close[i - 20] - 1
            broad = {
                k: proportion(g & visible & np.isfinite(r20), r20 > 0) for k, g in groups.items()
            }
            rising = proportion(main & visible & np.isfinite(day), day > 0)
            mean = turn[recent].mean(0)
            expansion = turn[i] / mean
            quiet = turn[i - 5 : i].mean(0) / mean
            power = pressure(loc[recent], turn[recent])
            change = pressure(loc[i - 5 : i], turn[i - 5 : i]) - pressure(
                loc[i - 20 : i - 5], turn[i - 20 : i - 5]
            )
            above = close[i] / high[recent].max(0) - 1
            trigger = base & (day >= 0.02) & (loc[i] >= 0.65)
            impulse = trigger & (above > 0) & (prev >= -0.10) & (prev <= 0.15)
            confirm = (expansion >= 1.5) & (quiet <= 1.1) & (power >= 0.08)
            old_main = impulse & main & (broad["M"] >= 0.45)
            if m.days[i] < np.datetime64(START):
                # Only unclassified main-board price history warms up the retest.
                breaks.append((i, old_main, old_main & confirm, power))
                history.append(broad["M"])
                continue
            for control in (False, True):
                passed = impulse if control else impulse & confirm
                for key, subset in {**groups, "T": technology}.items():
                    if broad["M" if key == "T" else key] >= 0.45:
                        add(
                            book,
                            key,
                            control,
                            i,
                            passed & subset,
                            power,
                            expansion,
                            loc[i],
                            above,
                            r60,
                        )

                if broad["M"] >= 0.45:
                    seen = np.zeros(len(boards), dtype=bool)
                    for j, original, qualified, strength in reversed(breaks):
                        if i - j < 3:
                            continue
                        match = original if control else qualified
                        fresh = match & ~seen
                        seen |= match
                        if not fresh.any():
                            continue
                        move = close[i] / close[j]
                        ok = (
                            base
                            & fresh
                            & (day > 0)
                            & (loc[i] >= 0.60)
                            & (move >= 0.96)
                            & (move <= 1.05)
                        )
                        if not control:
                            ok &= turn[i] <= turn[j] * 0.70
                        add(
                            book,
                            "P",
                            control,
                            i,
                            ok,
                            strength,
                            -turn[i] / turn[j],
                            loc[i],
                            -abs(move - 1),
                            r60,
                        )

                rebound = trigger & main
                if not control:
                    rebound &= (expansion >= 1.3) & (change >= 0.10)
                relative = close[i] / high[i - 3 : i].max(0) - 1
                value = rebound & traditional & (prev <= -0.08) & (relative > 0)
                value &= close[i - 1] <= high[past].max(0) * 0.8
                add(book, "V", control, i, value, change, expansion, loc[i], relative, -prev)
                if history and min(history) < 0.30 and rising >= 0.65:
                    add(
                        book,
                        "R",
                        control,
                        i,
                        rebound & (prev <= -0.15),
                        change,
                        expansion,
                        loc[i],
                        relative,
                        -prev,
                    )
            breaks.append((i, old_main, old_main & confirm, power))
            history.append(broad["M"])
    return book


@dataclass(kw_only=True)
class Account(Ledger):
    pools: dict[int, Pool]
    one: bool = False
    spend_cap: float | None = None

    def _buy_quantity(self, sid: int, price: float) -> int:
        budget = self.cash if self.spend_cap is None else min(self.cash, self.spend_cap)
        return quantity(budget, price, self.pressure, star=self.rule.key == "S")

    def _pick(self, i: int) -> tuple[int, int, list[Row]] | None:
        pool = self.pools.get(i)
        if pool is None or (self.one and self.trades):
            return None
        prices = self.market["close"][i]
        keep = np.array([self._buy_quantity(j, float(prices[j])) > 0 for j in pool.ids])
        ids = pool.ids[keep]
        if not len(ids):
            return None
        fields = pool.fields[keep]
        keys = list(self.rule.weights)[2 if self.baseline else 0 :]
        weights = [self.rule.weights[k] for k in keys]
        pts = np.column_stack(
            [percentile(col) * w for col, w in zip(fields.T, weights, strict=True)]
        )
        codes = np.array([self.market.codes[j] for j in ids])
        first = int(rank_order(pts, codes)[0])
        sid = int(ids[first])
        top = {
            "symbol": self.market.codes[sid],
            "score": round(100 * float(pts[first].sum()) / sum(weights), 6),
            "fields": {k: round(float(v), 6) for k, v in zip(keys, fields[first], strict=True)},
            "parts": [round(100 * float(v) / sum(weights), 6) for v in pts[first]],
            "close": float(prices[sid]),
        }
        return sid, len(ids), [top]

    def _expired(self, i: int, s: Slot) -> bool:
        # The base ledger checks the closing target before the expiry hook.
        m, j = self.market, s.sid
        shares = s.qty + sum(s.pending_shares.values())
        if m["tradable"][i, j] and 100 * round((s.last * shares + s.dividend) * 100) <= 92 * round(
            s.row["entry"] * s.row["qty"] * 100
        ):
            s.row["stop"] = str(m.days[i])
            return True
        return super()._expired(i, s)

    def step(self, i: int) -> None:
        previous = self.slot
        observable = previous is not None and previous.entered >= 0 and not previous.due
        super().step(i)
        if previous is None or self.slot is not previous:
            return
        trade = previous.row
        if observable and self.market["tradable"][i, previous.sid]:
            if self.market["high"][i, previous.sid] >= trade["target"]:
                trade.setdefault("touch", str(self.market.days[i]))
            if trade["confirmed"]:
                trade["confirmed_day"] = i - previous.entered + 1
        if previous.due and "exit_signal" not in trade:
            trade["exit_signal"] = str(self.market.days[i])
            trade["reason"] = (
                "target" if trade["confirmed"] else "stop" if trade.get("stop") else "expiry"
            )
