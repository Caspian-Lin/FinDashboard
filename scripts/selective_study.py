"""Reproduce the #655 low-frequency comparison offline on the four #653 releases."""

from __future__ import annotations

import argparse
import itertools
import json
import math
from pathlib import Path

import numpy as np
from scripts.large_move_capital import CAPITAL
from scripts.large_move_flow import filter_book, load_flows, requests_for
from scripts.large_move_study import event, outcomes, save, summary
from scripts.selective_extremes import concentration, washouts
from scripts.selective_filters import PARENTS, Pools, analogs, leadership, net_hit, rule, value_turn

from finboard_backtest.large_move import (
    END,
    RECENT,
    SPLIT,
    START,
    Account,
    Book,
    Pool,
    pressure,
    screens,
)
from finboard_backtest.large_move_market import industry_map, load_inputs
from finboard_backtest.opportunity_data import MAIN, Vector
from finboard_backtest.single_account import Row, lots, win_interval
from finboard_backtest.single_market import Market

VERSION = "selective_655_v1"
LABELS = {
    "B": "传统周期与大单承接",
    "A": "大单承接与市场复苏",
    "I": "大单承接与行业共振",
    "L": "传统周期与行业先行",
    "C": "传统周期与市场行业共振",
    "X": "传统周期与急跌后普涨",
    "Y": "主板深跌与急跌后普涨",
    "Z": "主板深跌与宽度恢复",
    "U": "传统周期不筛大单",
    "N": "历史相似信号过滤",
    "Q": "低估值深跌后企稳",
    "D": "低估值企稳与集中超跌",
    "H": "低估值企稳延长持有",
    "T": "主板科技蓄势突破",
    "P": "主板放量突破后缩量回踩",
    "E": "大单承接与强势行业",
    "F": "科技突破与强势行业",
    "J": "缩量回踩与强势行业",
    "K": "市场转强初期科技突破",
    "R": "市场转强初期缩量回踩",
    "B1": "大单信号长期消失后重现",
    "B2": "大单信号集中出现",
    "B3": "同股大单持续净买入",
    "W1": "极端普跌后低波动与股息",
    "W2": "极端普跌后修复弹性",
}
ARCHIVE = Path("docs/research/rounds/2026-12-18-large-move/50k/V-flow.json")
FLOWS = "99e6878bc38067483b61e3164600e1aa31d285b0c437f70820fcc105cebdfe7b"
type Screens = dict[str, Pools]


def market_state(m: Market, main: Vector, close: Vector, i: int) -> Row:
    valid = main & m["eligible"][i] & m["tradable"][i]
    r20 = close[i] / close[i - 20] - 1
    r1 = close[i] / close[i - 1] - 1
    active = r1[valid & np.isfinite(r1)]
    window = r20[valid & np.isfinite(r20)]
    if not len(active) or not len(window):
        raise ValueError("selective_empty_market")
    return {
        "breadth": float((window > 0).mean()),
        "rising": float((active > 0).mean()),
        "median": float(np.median(active)),
    }


def peer_flags(m: Market, industry: Vector, close: Vector, i: int, j: int) -> tuple[bool, bool]:
    """The stock cannot change its own corroborating industry signal."""
    if industry[j] < 0:
        return False, False
    ok = (industry == industry[j]) & m["eligible"][i] & m["tradable"][i]
    ok[j] = False
    today = close[i] / close[i - 1] - 1
    peers = np.flatnonzero(ok & np.isfinite(today))
    if len(peers) < 10 or 3 * np.count_nonzero(today[peers] > 0) < 2 * len(peers):
        return False, False
    cap = m["cap"][i - 1, peers]
    if not np.isfinite(cap).all() or np.min(cap) <= 0:
        return True, False
    # The market input is sorted by symbol, so stable ties are deterministic.
    leaders = peers[np.argsort(-cap, kind="stable")[: math.ceil(len(peers) / 4)]]
    returns = close[i - 1, leaders] / close[i - 6, leaders] - 1
    return True, bool(np.isfinite(returns).all() and np.median(returns) > 0)


def deep(m: Market, main: Vector, close: Vector, high: Vector, i: int) -> Pool | None:
    yesterday = close[i - 1]
    prior = slice(i - 20, i)
    turn = m["turnover"]
    loc = m["recovery"]
    price = m["close"][i]
    expansion = turn[i] / turn[prior].mean(axis=0)
    breakout = close[i] / high[i - 3 : i].max(axis=0) - 1
    valid = (
        main
        & m["eligible"][i]
        & m["tradable"][i - 60 : i + 1].all(0)
        & (price >= 3)
        & (price < m["up"][i])
        & (price > m["down"][i])
        & (turn[i] >= 0.005)
        & (turn[i] <= 0.18)
        & (m["cap"][i] >= 2e9)
        & (yesterday <= 0.8 * high[i - 60 : i].max(axis=0))
        & (close[i] / yesterday - 1 >= 0.02)
        & (breakout > 0)
        & (loc[i] >= 0.65)
        & (expansion >= 1.3)
    )
    ids = np.flatnonzero(valid)
    if not len(ids):
        return None
    change = pressure(loc[i - 5 : i], turn[i - 5 : i]) - pressure(
        loc[i - 20 : i - 5], turn[i - 20 : i - 5]
    )
    vals = np.column_stack(
        [v[ids] for v in (change, expansion, loc[i], breakout, 1 - yesterday / close[i - 21])]
    )
    good = np.isfinite(vals).all(axis=1)
    return Pool(ids[good], vals[good]) if good.any() else None


def retain(source: Pools, dest: Pools, i: int, flags: dict[int, bool]) -> None:
    if i in source:
        pool = source[i]
        keep = [n for n, j in enumerate(pool.ids) if flags[int(j)]]
        if keep:
            dest[i] = Pool(pool.ids[keep], pool.fields[keep])


def gates(widths: list[float], state: Row) -> tuple[bool, bool, bool]:
    up = state["rising"]
    low = min(widths[-10:])
    return (
        low <= 0.25 and up >= 0.65,
        low <= 0.15 and up >= 0.80 and state["median"] >= 0.015,
        min(widths[-15:]) <= 0.15 and widths[-1] < 0.5 <= state["breadth"] and up >= 0.6,
    )


@np.errstate(invalid="ignore", divide="ignore")
def build(
    m: Market, boards: list[str], mapping: dict[str, int], legacy: Book, base: Pools
) -> tuple[Screens, dict[int, Row]]:
    main = np.isin(np.array(boards), list(MAIN))
    industry = np.array(
        [mapping.get(code[:6], -1) if main[j] else -1 for j, code in enumerate(m.codes)]
    )
    v = legacy["V", False]
    result: Screens = {k: {} for k in LABELS}
    states: dict[int, Row] = {}
    first = int(m.days.searchsorted(np.datetime64(START)))
    if first < 75 or str(m.days[-1]) != END:
        raise ValueError("selective_horizon")
    result["B"] = {i: p for i, p in base.items() if i >= first}
    result["U"] = {i: p for i, p in v.items() if i >= first}
    close = m["close"] * m["factor"]
    high = m["high"] * m["factor"]
    widths = []
    next_free = dict.fromkeys(("X", "Y", "Z"), first)
    for i in range(first - 15, len(m.days)):
        st = market_state(m, main, close, i)
        if i < first:
            widths.append(st["breadth"])
            continue
        recovery, panic, turn = gates(widths, st)
        states[i] = {
            **st,
            "low_10": min(widths[-10:]),
            "low_15": min(widths[-15:]),
            "recovery": recovery,
            "panic": panic,
            "turn": turn,
        }
        widths.append(st["breadth"])
        if recovery and i in base:
            result["A"][i] = base[i]
        if i in v and st["rising"] >= 0.55:
            peers = {int(j): peer_flags(m, industry, close, i, int(j)) for j in v[i].ids}
            sector = {j: u[0] for j, u in peers.items()}
            retain(base, result["I"], i, sector)
            retain(v, result["L"], i, {j: u[1] for j, u in peers.items()})
            if recovery:
                retain(v, result["C"], i, sector)
        if not (panic or turn):
            continue
        larger = deep(m, main, close, high, i)
        for k, pool in (("X", v.get(i)), ("Y", larger), ("Z", larger)):
            if pool is None or i < next_free[k] or not (turn if k == "Z" else panic):
                continue
            if any(lots(CAPITAL, float(m["close"][i, j]), 1) > 0 for j in pool.ids):
                result[k][i] = pool
                next_free[k] = i + 21
    return result, states


def account(
    m: Market,
    pools: Pools,
    cost: int = 1,
    *,
    one: bool = False,
    cash: float = CAPITAL,
    key: str = "B",
) -> Account:
    return Account(m, rule(key), pools=pools, spend_cap=CAPITAL, cash=cash, pressure=cost, one=one)


def wilson(k: int, n: int) -> list[float] | None:
    if not n:
        return None
    z = 1.959963984540054
    p = k / n
    center = p + z * z / (2 * n)
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n)
    return [
        max(0, (center - margin) / (1 + z * z / n)),
        min(1, (center + margin) / (1 + z * z / n)),
    ]


def metrics(a: Account) -> Row:
    closed = [t for t in a.trades if t["status"] == "closed"]
    count = len(closed)
    stats = summary(a)
    months = np.array([t["day"] for t in closed], dtype="datetime64[M]")
    hits = np.array([net_hit(t) for t in closed], dtype=bool)
    best = max((t["profit"] for t in closed), default=0)
    streak = max(
        (
            len(list(rows))
            for loss, rows in itertools.groupby(closed, lambda t: t["profit"] < 0)
            if loss
        ),
        default=0,
    )
    return {
        **stats,
        "net_20_rate": stats["net_20"] / count if count else None,
        "profit_wilson": wilson(stats["profitable"], count),
        "net_20_wilson": wilson(stats["net_20"], count),
        "net_20_month_ci": win_interval(months, hits),
        "gain_10000": sum(t["profit"] >= 10_000 for t in closed),
        "invested_days": a.exposure,
        "sessions_total": len(a.equity),
        "closed_per_year": count * 252 / len(a.equity),
        "longest_loss_streak": streak,
        "closed_profit_without_best": round(sum(t["profit"] for t in closed) - best, 2)
        if count
        else None,
        "symbols": len({t["top"][0]["symbol"] for t in closed}),
        "signal_months": len(np.unique(months)),
    }


def underwater(a: Account) -> Row:
    """Include flat cash days since the last high, even if never recovered."""
    peak = a.opening_balance
    last = -1
    maximum = 0.0
    result: Row = {"peak_day": None, "trough_day": None, "drop_yuan": 0.0}
    for i, e in enumerate(a.equity):
        value = e["value"]
        if value >= peak:
            peak = value
            last = i
        decline = 1 - value / peak
        if decline > maximum:
            maximum = decline
            result = {
                "peak_day": a.equity[last]["day"] if last >= 0 else None,
                "trough_day": e["day"],
                "drop_yuan": round(peak - value, 2),
            }
    return {
        **result,
        "last_high": a.equity[last]["day"] if last >= 0 else None,
        "sessions_since_high": len(a.equity) - 1 - last,
        "current_drawdown": 1 - a.equity[-1]["value"] / peak,
    }


def subset_diagnostic(reference: Account, trial: Account, days: dict[str, Row]) -> Row:
    """Descriptive count after screening. Never interpreted as a significance test."""
    closed = [t for t in reference.trades if t["status"] == "closed"]
    subset = [t for t in trial.trades if t["status"] == "closed"]

    def identity(t: Row) -> tuple[str, str, str, str, bool]:
        return t["day"], t["top"][0]["symbol"], t["entry_day"], t["exit_day"], net_hit(t)

    if not {identity(t) for t in subset}.issubset({identity(t) for t in closed}):
        raise ValueError("selective_not_a_subset")
    n = len(closed)
    hits = sum(net_hit(t) for t in closed)
    take = len(subset)
    threshold = sum(net_hit(t) for t in subset)
    cases = math.comb(n, take)
    count = sum(
        math.comb(hits, j) * math.comb(n - hits, take - j) for j in range(threshold, take + 1)
    )
    return {
        "population": n,
        "hits": hits,
        "sample": take,
        "at_least": threshold,
        "subsets": cases,
        "matching_subsets": count,
        "fraction": count / cases,
        "decisions": [
            {
                "day": t["day"],
                "absence": days[t["day"]]["absent_sessions"],
                "symbol": t["top"][0]["symbol"],
                "status": t["status"],
                "entry_day": t["entry_day"],
                "entry": t["entry"],
                "qty": t["qty"],
                "initial_target": t.get("initial_target"),
                "exit_day": t["exit_day"],
                "exit_price": t["exit_price"],
                "reason": t.get("reason"),
                "fees": t["fees"],
                "net": t.get("net"),
                "profit": t["profit"],
            }
            for t in trial.trades
        ],
    }


def ledger(a: Account) -> Row:
    return {"trades": a.trades, "equity": a.equity, "by_year": a.stats()["by_year"]}


def original_audit(m: Market, pools: Pools, reference: Account, key: str) -> Row:
    """Replay eligibility on original dates with the original account's cash."""
    ids = {c: j for j, c in enumerate(m.codes)}
    days = {str(d): i for i, d in enumerate(m.days)}
    kept: list[Row] = []
    lost: list[Row] = []
    different = 0
    other = 0
    for t in reference.trades:
        if t["status"] != "closed":
            continue
        day = days[t["day"]]
        pool = pools.get(day)
        j = ids[t["top"][0]["symbol"]]
        present = pool is not None and j in pool.ids
        (kept if present else lost).append(t)
        pick = account(m, pools, cash=t["cash_before"], key=key)._pick(day)
        if pick and pick[0] != j:
            different += 1
        if pick and not present:
            other += 1
    return {
        "eligible": outcomes(kept),
        "excluded": outcomes(lost),
        "changed": different,
        "replaced": other,
    }


def events(m: Market, pools: Pools, key: str = "B", *, min_days: int = 61) -> dict[int, Row]:
    horizon = max(min_days, rule(key).sessions + 1)
    paths = {}
    for i in pools:
        if i + horizon >= len(m.days):
            continue
        row = event(account(m, pools, one=True, key=key), i)
        if row:
            paths[i] = row
    return paths


def contrast(base: dict[int, Row], test: dict[int, Row]) -> Row:
    kept: list[Row] = []
    missed: list[Row] = []
    pairs: list[tuple[Row, Row]] = []
    issues = 0
    for i, t in base.items():
        if t["status"] != "closed" or t["issues"]:
            continue
        other = test.get(i)
        (kept if other else missed).append(t)
        if other is not None and other["status"] == "closed":
            if other["issues"]:
                issues += 1
            else:
                pairs.append((t, other))
    clean = [x for x in test.values() if x["status"] == "closed" and not x["issues"]]
    return {
        "eligible_days": len(test),
        "issues": sum(bool(t["issues"]) for t in test.values()),
        "unfilled_or_pending": sum(t["status"] != "closed" for t in test.values()),
        "all": outcomes(clean),
        "retained_base_days": outcomes(kept),
        "excluded_base_days": outcomes(missed),
        "paired": len(pairs),
        "paired_issues": issues,
        "changed_symbol": sum(a["top"][0]["symbol"] != b["top"][0]["symbol"] for a, b in pairs),
        "base_only_hit": sum(net_hit(a) and not net_hit(b) for a, b in pairs),
        "test_only_hit": sum(not net_hit(a) and net_hit(b) for a, b in pairs),
        "both_hit": sum(net_hit(a) and net_hit(b) for a, b in pairs),
    }


def simulate(
    m: Market, pools: Pools, start: str = START, stop: str = END, cost: int = 1, *, key: str = "B"
) -> Account:
    a = account(m, pools, cost, key=key)
    a.run(start, stop)
    return a


def study(
    m: Market,
    choices: Screens,
    states: dict[int, Row],
    folder: Path,
    details: dict[str, dict[int, Row]],
    before: dict[str, int],
    archive: Path = ARCHIVE,
) -> None:
    controls = {}
    samples = {}
    for k in ("B", "T", "P", "U"):
        controls[k] = simulate(m, choices[k])
        path = archive if k == "B" else archive.with_name(f"{'V' if k == 'U' else k}.json")
        archived = json.loads(path.read_text(encoding="utf8"))
        if any(
            ledger(controls[k])[field] != archived[field]
            for field in ("trades", "equity", "by_year")
        ):
            raise ValueError(f"selective_reference_changed_{k}")
        samples[k] = events(m, choices[k])
    samples["Q"] = events(m, choices["Q"], "Q", min_days=121)
    samples["W1"] = events(m, choices["W1"], "W1")
    folder.mkdir(exist_ok=False)
    rows: list[Row] = []
    for key, name in LABELS.items():
        pools = choices[key]
        parent = PARENTS.get(key, {"H": "Q", "N": "U", "W2": "W1"}.get(key, "B"))
        main = simulate(m, pools, key=key)
        early = simulate(m, pools, stop=SPLIT, key=key)
        if main.equity[: len(early.equity)] != early.equity:
            raise ValueError("selective_prefix_mismatch")
        days = {str(m.days[i]): {**states[i], **details.get(key, {}).get(i, {})} for i in pools}
        digest = save(
            folder / f"{key}.json",
            {
                "version": VERSION,
                "rule": key,
                "capital": CAPITAL,
                **ledger(main),
                "signal_states": days,
                **(
                    {"considered": {str(m.days[i]): r for i, r in details[key].items()}}
                    if key == "N"
                    else {}
                ),
            },
        )
        last = main.last()
        rows.append(
            {
                "id": key,
                "name": name,
                "ledger_sha256": digest,
                "sessions": main.rule.sessions,
                "account": metrics(main),
                "early": metrics(early),
                "recent": metrics(simulate(m, pools, start=RECENT, key=key)),
                "double_cost": metrics(simulate(m, pools, cost=2, key=key)),
                "underwater": underwater(main),
                **(
                    {"subset_diagnostic": subset_diagnostic(controls["B"], main, days)}
                    if key == "B1"
                    else {}
                ),
                "signal_days": len(pools),
                "before_cooldown": before.get(key),
                "original_trades": original_audit(m, pools, controls["B"], key)
                if key != "H"
                else None,
                "overlap_reference": parent,
                "overlap": contrast(samples[parent], events(m, pools, key)),
                "last": last,
            }
        )
        result = rows[-1]["account"]
        print(
            key,
            result["completed"],
            result["profitable"],
            result["net_20"],
            result["max_drawdown"],
            flush=True,
        )
    print(
        save(
            folder / "selective_evidence.json",
            {
                "version": VERSION,
                "verified": False,
                "start": START,
                "end": END,
                "budget": CAPITAL,
                "target_pct": 20,
                "stop_pct": 8,
                "default_sessions": 60,
                "primary": "A",
                "reference": "B",
                "large_order_net_sha256": FLOWS,
                "last_state": states[len(m.days) - 1],
                "records": rows,
            },
        )
    )


def run(
    m: Market, boards: list[str], mapping: dict[str, int], legacy: Book, source: Path, output: Path
) -> None:
    data, coverage = load_flows(requests_for(m, legacy, CAPITAL), source)
    if coverage["net_sha256"] != FLOWS or coverage["requested"] != coverage["available"]:
        raise ValueError("selective_flow_mismatch")
    base, counts = filter_book(m, legacy, "V", data, CAPITAL)
    if counts["missing"]:
        raise ValueError("selective_flow_missing")
    choices, states = build(m, boards, mapping, legacy, base["V", False])
    v = choices["U"]
    choices["N"], neighbors = analogs(m, v, states, events(m, v))
    choices["Q"], choices["D"], pressure_states = value_turn(m, boards, min(states))
    choices["H"] = choices["Q"]
    for key in ("T", "P"):
        choices[key] = legacy[key, False]
    detail, before = leadership(m, boards, mapping, choices, states)
    extra, timing, counts_before = concentration(m, choices["B"], min(states), data)
    choices.update(extra)
    detail.update(timing)
    before.update(counts_before)
    choices["W1"], choices["W2"], n = washouts(m, boards, states)
    before.update({"W1": n, "W2": n})
    detail.update(
        {"N": neighbors, "Q": pressure_states, "D": pressure_states, "H": pressure_states}
    )
    study(
        m,
        choices,
        states,
        output,
        detail,
        before,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--root", type=Path, default=Path("data_releases"))
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--industry", required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    mapping = industry_map(args.industry)
    m, boards, _ = load_inputs(args.root)
    run(m, boards, mapping, screens(m, boards, mapping), args.source, args.output)


if __name__ == "__main__":
    main()
