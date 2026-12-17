"""Dry spells, clustered signals and severe market washouts in #655."""

from __future__ import annotations

import numpy as np
from scripts.large_move_capital import CAPITAL
from scripts.large_move_flow import Flows
from scripts.selective_filters import Pools

from finboard_backtest.large_move import Pool
from finboard_backtest.opportunity_data import MAIN, Vector
from finboard_backtest.single_account import Row, lots
from finboard_backtest.single_market import Market


def consistent(data: Flows, symbol: str, days: list[str]) -> bool:
    if len(days) != 10:
        raise ValueError("selective_flow_window")
    values = [data[symbol][day] for day in days]
    return sum(v > 0 for v in values) >= 6 and sum(values[:5]) > 0 and sum(values[5:]) > 0


def concentration(
    m: Market, base: Pools, first: int, data: Flows
) -> tuple[dict[str, Pools], dict[str, dict[int, Row]], dict[str, int]]:
    groups: dict[str, Pools] = {k: {} for k in ("B1", "B2", "B3")}
    details: dict[str, dict[int, Row]] = {k: {} for k in groups}
    before = dict.fromkeys(groups, 0)
    previous = first - 1
    for i in sorted(base):
        p = base[i]
        if i - previous > 60:
            groups["B1"][i] = p
            details["B1"][i] = {"absent_sessions": i - previous - 1}
            before["B1"] += 1
        previous = i
        cluster = {int(j) for t in range(i - 4, i + 1) if t in base for j in base[t].ids}
        if len(cluster) >= 3 and i >= first + 4:
            before["B2"] += 1
            if not groups["B2"] or i - next(reversed(groups["B2"])) > 60:
                groups["B2"][i] = p
                details["B2"][i] = {"distinct_in_five": len(cluster)}
        window = [str(dt).replace("-", "") for dt in m.days[i - 10 : i]]
        keep = [n for n, j in enumerate(p.ids) if consistent(data, m.codes[j], window)]
        if keep:
            before["B3"] += 1
            if not groups["B3"] or i - next(reversed(groups["B3"])) > 20:
                groups["B3"][i] = Pool(p.ids[keep], p.fields[keep])
                details["B3"][i] = {"lookback_start": window[0], "lookback_end": window[-1]}
    return groups, details, before


def severe(state: Row) -> bool:
    return bool(state["low_10"] <= 0.10 and state["rising"] >= 0.90 and state["median"] >= 0.02)


@np.errstate(invalid="ignore", divide="ignore")
def washout_pool(m: Market, main: Vector, i: int) -> tuple[Pool, Pool] | None:
    price = m["close"][i]
    y = m["close"][i - 1] * m["factor"][i - 1]
    ret = price * m["factor"][i] / y - 1
    loc = m["recovery"][i]
    high = (m["high"][i - 60 : i] * m["factor"][i - 60 : i]).max(0)
    drop = 1 - y / high
    pe, pb = m["pe"][i], m["pb"][i]
    quality = pb / pe
    risk = m["risk"][i]
    income = m["yield_ttm"][i]
    turn = m["turnover"][i]
    eligible = (
        main
        & m["eligible"][i]
        & m["tradable"][i - 60 : i + 1].all(0)
        & (price >= 3)
        & (price > m["down"][i])
        & (price < m["up"][i])
        & (m["cap"][i] >= 1e10)
        & (turn >= 0.005)
        & (turn <= 0.10)
        & (pe > 0)
        & (pe <= 40)
        & (pb > 0)
        & (pb <= 6)
        & (quality >= 0.08)
        & (ret > 0)
        & (loc >= 0.6)
    )
    ids = np.flatnonzero(eligible)
    values = np.column_stack([v[ids] for v in (income, quality, risk, drop, loc, ret)])
    ids = ids[np.isfinite(values).all(1)]
    if not any(lots(CAPITAL, float(price[j]), 1) > 0 for j in ids):
        return None
    defensive = np.column_stack([v[ids] for v in (income, quality, -risk, drop, loc)])
    rebound = np.column_stack([v[ids] for v in (drop, quality, risk, ret, loc)])
    return Pool(ids, defensive), Pool(ids, rebound)


def washouts(m: Market, boards: list[str], states: dict[int, Row]) -> tuple[Pools, Pools, int]:
    main = np.isin(np.array(boards), list(MAIN))
    defense: Pools = {}
    recovery: Pools = {}
    count = 0
    for i in sorted(states):
        if not severe(states[i]):
            continue
        both = washout_pool(m, main, i)
        if both:
            count += 1
            if not defense or i - next(reversed(defense)) > 60:
                defense[i], recovery[i] = both
    return defense, recovery, count
