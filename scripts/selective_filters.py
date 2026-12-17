"""Point-in-time filters in the second and third precommitted #655 comparisons."""

from __future__ import annotations

import numpy as np
from scripts.large_move_capital import CAPITAL

from finboard_backtest.large_move import Account, Pool, rule_for
from finboard_backtest.opportunity_data import MAIN, Vector
from finboard_backtest.single_account import Row, lots
from finboard_backtest.single_market import Market
from finboard_backtest.single_rank import Rule

SCALES = np.array([0.25, 0.25, 0.10, 0.02, 0.03, 1.0, 0.20])
VALUE_WEIGHTS = {"yield": 30, "quality": 15, "defense": 20, "prior_move": 20, "recover": 15}
type Pools = dict[int, Pool]


def rule(key: str) -> Rule:
    if key == "W2":
        weights = {"prior_move": 30, "quality": 15, "risk": 20, "day_gain": 20, "recover": 15}
        return Rule(key, "极端普跌后修复弹性", key, weights, sessions=60, target=20)
    if key in {"Q", "D", "H", "W1"}:
        return Rule(
            key, "估值与回调企稳", key, VALUE_WEIGHTS, sessions=120 if key == "H" else 60, target=20
        )
    return rule_for("V")


def net_hit(t: Row) -> bool:
    return bool(5 * round(t["profit"] * 100) >= round(t["invested"] * 100))


def neighbors(days: Vector, features: Vector, outcomes: dict[int, Row], first: int, i: int) -> Row:
    """Exclude partial horizons, delayed exits and same-day exits before reading returns."""
    stop = max(first, i - 61)
    prior = np.flatnonzero(np.isfinite(features[first:stop, 0])) + first
    settled = []
    for j in prior:
        t = outcomes.get(int(j))
        if t and t["status"] == "closed" and t["exit_day"] < str(days[i]) and not t["issues"]:
            settled.append(int(j))
    dist = np.square((features[settled] - features[i]) / SCALES).sum(axis=1)
    nearest: dict[int, int] = {}
    for pos in np.lexsort((-np.asarray(settled), dist)):
        j = settled[pos]
        nearest.setdefault((j - first) // 5, j)
        if len(nearest) == 30:
            break
    hits = sum(net_hit(outcomes[j]) for j in nearest.values())
    wins = sum(outcomes[j]["profit"] > 0 for j in nearest.values())
    return {
        "count": len(nearest),
        "hits": hits,
        "wins": wins,
        "allow": len(nearest) == 30 and hits >= 12 and wins >= 16,
    }


def analogs(
    m: Market, v: Pools, states: dict[int, Row], outcomes: dict[int, Row]
) -> tuple[Pools, dict[int, Row]]:
    a = Account(m, rule_for("V"), pools=v, spend_cap=CAPITAL, cash=CAPITAL)
    selected: Pools = {}
    details: dict[int, Row] = {}
    features = np.full((len(m.days), len(SCALES)), np.nan)
    first = min(states)
    for i in sorted(v):
        pick = a._pick(i)
        if not pick:
            continue
        j, n, top = pick
        fields = v[i].fields[v[i].ids == j]
        state = states[i]
        ret = (
            m["close"][i, j] * m["factor"][i, j] / (m["close"][i - 1, j] * m["factor"][i - 1, j])
            - 1
        )
        features[i] = [
            state["breadth"],
            state["rising"],
            m["ret20"][i, j],
            m["risk"][i, j],
            ret,
            fields[0, 1],
            fields[0, 0],
        ]
        if not np.isfinite(features[i]).all():
            raise ValueError("selective_analog_inputs")
        test = neighbors(m.days, features, outcomes, first, i)
        details[i] = {"analogs": test, "original_pool": n, "original_pick": top[0]}
        if test["allow"]:
            selected[i] = Pool(np.array([j]), fields)
    return selected, details


@np.errstate(invalid="ignore", divide="ignore")
def value_turn(m: Market, boards: list[str], first: int) -> tuple[Pools, Pools, dict[int, Row]]:
    main = np.isin(np.array(boards), list(MAIN))
    close = m["close"] * m["factor"]
    high = m["high"] * m["factor"]
    q: Pools = {}
    d: Pools = {}
    details: dict[int, Row] = {}
    history: list[float] = []
    for i in range(first - 9, len(m.days)):
        y = close[i - 1]
        peak = high[i - 60 : i].max(0)
        valid = (
            main
            & m["eligible"][i - 1]
            & m["tradable"][i - 60 : i].all(0)
            & np.isfinite(peak)
            & (peak > 0)
            & (close[i - 21] > 0)
        )
        depressed = (y <= 0.8 * peak) & (y <= 0.92 * close[i - 21])
        if not valid.any():
            raise ValueError("selective_pressure_empty")
        history.append(float(depressed[valid].mean()))
        if i < first:
            continue
        pe, pb = m["pe"][i], m["pb"][i]
        income = m["yield_ttm"][i]
        price = m["close"][i]
        quality = pb / pe
        loc = m["recovery"][i]
        turn = m["turnover"][i]
        ok = (
            main
            & m["eligible"][i]
            & m["tradable"][i - 60 : i + 1].all(0)
            & (price >= 3)
            & (price < m["up"][i])
            & (price > m["down"][i])
            & (m["cap"][i] >= 5e9)
            & (turn >= 0.002)
            & (turn <= 0.10)
            & (pe > 0)
            & (pe <= 25)
            & (pb > 0)
            & (pb <= 3)
            & (quality >= 0.08)
            & (income >= 0.02)
            & depressed
            & (y <= close[i - 5 : i].mean(0))
            & (close[i] > close[i - 4 : i + 1].mean(0))
            & (close[i] >= 1.01 * y)
            & (close[i] <= 1.06 * y)
            & (loc >= 0.6)
        )
        ids = np.flatnonzero(ok)
        if not len(ids):
            continue
        vals = np.column_stack(
            [x[ids] for x in (income, quality, -m["risk"][i], 1 - y / peak, loc)]
        )
        good = np.isfinite(vals).all(axis=1)
        pool = Pool(ids[good], vals[good])
        if not any(lots(CAPITAL, float(price[j]), 1) > 0 for j in pool.ids):
            continue
        worst = max(history[-10:])
        details[i] = {"depressed_prior_10": worst}
        if not q or i > next(reversed(q)) + 20:
            q[i] = pool
        if worst >= 0.1 and (not d or i > next(reversed(d)) + 20):
            d[i] = pool
    return q, d, details


# Each screen reuses its own #653 source pool and original five-factor ordering.
PARENTS = {"E": "B", "F": "T", "J": "P", "K": "T", "R": "P"}


def sector_strength(
    groups: Vector, j: int, ok: Vector, ret20: Vector, ret60: Vector, median: float
) -> bool:
    if groups[j] < 0:
        return False
    peers = (groups == groups[j]) & ok
    peers[j] = False
    return bool(
        peers.sum() >= 10
        and np.median(ret20[peers]) >= median + 0.03
        and np.median(ret60[peers]) > 0
    )


def thrust(widths: list[float], width: float, rising: float) -> bool:
    return min(widths[-20:]) <= 0.3 and widths[-1] < 0.6 <= width and rising >= 0.65


@np.errstate(invalid="ignore", divide="ignore")
def leadership(
    m: Market,
    boards: list[str],
    mapping: dict[str, int],
    choices: dict[str, Pools],
    states: dict[int, Row],
) -> tuple[dict[str, dict[int, Row]], dict[str, int]]:
    main = np.isin(np.array(boards), list(MAIN))
    groups = np.array([mapping.get(c[:6], -1) if main[j] else -1 for j, c in enumerate(m.codes)])
    close = m["close"] * m["factor"]
    first = min(states)
    until = first - 1
    widths: list[float] = []
    data: dict[str, dict[int, Row]] = {k: {} for k in PARENTS}
    before = dict.fromkeys(PARENTS, 0)
    for i in range(first - 20, len(m.days)):
        active = main & m["eligible"][i] & m["tradable"][i]
        r20 = close[i] / close[i - 20] - 1
        r60 = close[i] / close[i - 60] - 1
        ok20 = active & np.isfinite(r20)
        ok60 = active & np.isfinite(r60)
        if not ok20.any() or not ok60.any():
            raise ValueError("selective_leadership_empty")
        width = float((r20[ok20] > 0).mean())
        if i < first:
            widths.append(width)
            continue
        long_width = float((r60[ok60] > 0).mean())
        market_median = float(np.median(r20[ok20]))
        if thrust(widths, width, states[i]["rising"]):
            until = i + 4
        widths.append(width)
        for k, parent in PARENTS.items():
            pool = choices[parent].get(i)
            if pool is None:
                continue
            fast = k in {"K", "R"}
            if fast:
                if i > until or width < 0.5:
                    continue
            else:
                if min(width, long_width) < 0.55:
                    continue
                good = [
                    pos
                    for pos, j in enumerate(pool.ids)
                    if sector_strength(groups, int(j), ok20 & ok60, r20, r60, market_median)
                ]
                if not good:
                    continue
                pool = Pool(pool.ids[good], pool.fields[good])
            if not any(lots(CAPITAL, float(m["close"][i, j]), 1) > 0 for j in pool.ids):
                continue
            before[k] += 1
            dest = choices[k]
            if dest and i - next(reversed(dest)) <= (60 if fast else 20):
                continue
            dest[i] = pool
            data[k][i] = {
                "breadth_60": long_width,
                "median_20": market_median,
                "turning_day": str(m.days[until - 4]) if fast else None,
            }
    return data, before
