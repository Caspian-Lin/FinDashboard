"""#653. Offline follow-up for large orders. No vendor keys, network or account access."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

import numpy as np
from scripts.large_move_study import account, path_60, save, summary, watch

from finboard_backtest.large_move import END, RECENT, START, Book, Pool, quantity, screens
from finboard_backtest.large_move_market import industry_map, load_inputs
from finboard_backtest.single_account import INITIAL, Row
from finboard_backtest.single_market import Market
from finboard_data.releases import ReleasedInstrument

KEYS = ("S", "T", "V")
type Flows = dict[str, dict[str, Decimal]]
FIELDS = (
    "ts_code",
    "trade_date",
    "buy_lg_amount",
    "sell_lg_amount",
    "buy_elg_amount",
    "sell_elg_amount",
)


def requests_for(m: Market, book: Book, capital: float = INITIAL) -> dict[str, list[str]]:
    requested: dict[str, set[str]] = {}
    for key in KEYS:
        for i, pool in book[key, False].items():
            for j in pool.ids:
                if quantity(capital, float(m["close"][i, j]), 1, star=key == "S"):
                    requested.setdefault(m.codes[j], set()).update(
                        str(dt).replace("-", "") for dt in m.days[i - 10 : i]
                    )
    return {k: sorted(requested[k]) for k in sorted(requested)}


def load_flows(plan: dict[str, list[str]], root: Path) -> tuple[Flows, Row]:
    """Only ten-day prefixes. Each file is one symbol's requested rows, in FIELDS order."""
    data: Flows = {}
    digest = hashlib.sha256()
    for code, dates in plan.items():
        entries: dict[str, Decimal] = {}
        data[code] = entries
        # Counts distinguish missing data from a true zero. Missing files fail the run.
        rows = json.loads((root / f"{code}.json").read_text(encoding="utf8"), parse_float=Decimal)
        seen: set[str] = set()
        for symbol, day, *amounts in rows:
            if symbol != code or day not in dates or day in seen or len(amounts) != 4:
                raise ValueError("large_flow_key")
            seen.add(day)
            if None in amounts:
                continue
            if not all(
                type(x) in (int, Decimal) and Decimal(x).is_finite() and x >= 0 for x in amounts
            ):
                raise ValueError("large_flow_amount")
            buy, sell, extra_buy, extra_sell = map(Decimal, amounts)
            entries[day] = buy + extra_buy - sell - extra_sell
        for day in dates:
            digest.update(f"{code} {day} {entries.get(day)}\n".encode("ascii"))
    return data, {
        "symbols": len(plan),
        "requested": sum(map(len, plan.values())),
        "available": sum(map(len, data.values())),
        "net_sha256": digest.hexdigest(),
    }


def accumulation(m: Market, i: int, j: int, data: Flows) -> bool | None:
    """Use only days before the signal. A partial ten-day series is unknown."""
    days = [str(dt).replace("-", "") for dt in m.days[i - 10 : i]]
    by_day = data[m.codes[j]]
    if len(days) != 10 or i < 11 or not all(x in by_day for x in days):
        return None
    close = m["close"][i - 11 : i, j] * m["factor"][i - 11 : i, j]
    if not np.isfinite(close).all() or not (close > 0).all():
        return None
    down = [by_day[dt] for dt, fall in zip(days, np.diff(close) < 0, strict=True) if fall]
    return (
        len(down) >= 3
        and sum(by_day[d] for d in days) > 0
        and sum(down) > 0
        and 2 * sum(x > 0 for x in down) > len(down)
    )


def filter_book(
    m: Market, book: Book, key: str, data: Flows, capital: float = INITIAL
) -> tuple[Book, Row]:
    counts: Counter[str] = Counter(eligible=0, missing=0, passed=0)
    pools: dict[int, Pool] = {}
    for i, group in book[key, False].items():
        kept = []
        for n, j in enumerate(group.ids):
            if not quantity(capital, float(m["close"][i, j]), 1, star=key == "S"):
                continue
            counts["eligible"] += 1
            decision = accumulation(m, i, int(j), data)
            if decision is None:
                counts["missing"] += 1
            if decision:
                counts["passed"] += 1
                kept.append(n)
        if kept:
            pools[i] = Pool(group.ids[kept], group.fields[kept])
    return {(key, False): pools}, dict(counts)


def estimate(m: Market, key: str, book: Book, capital: float = INITIAL) -> Row:
    """One historical conditional mean per day with a first choice, before seeing tomorrow."""
    ids = {code: j for j, code in enumerate(m.codes)}
    entries: dict[int, Row] = {}
    history: list[float] = []
    months: set[str] = set()
    predictions: dict[int, float] = {}
    signals = 0
    last: Row | None = None
    resolved: list[float] = []
    for i in range(len(m.days)):
        # At day i only labels ending by day i-1 are knowable.
        past = i - 61
        if past in entries:
            p = path_60(m, past, entries[past], ids)
            if p is not None:
                history.append(p[0])
                months.add(str(m.days[past])[:7])
                if predictions.get(past, 0) >= 0.2:
                    resolved.append(p[0])
        if i not in book[key, False]:
            continue
        a = account(m, key, book, one=True, capital=capital)
        a.step(i)
        if not a.trades:
            continue
        signals += 1
        if len(history) >= 50 and len(months) >= 12:
            predictions[i] = sum(history) / len(history)
        if i + 1 == len(m.days):
            last = {
                "symbol": a.trades[0]["top"][0]["symbol"],
                "mature": len(history),
                "estimate": predictions.get(i),
            }
            continue
        a.step(i + 1)
        if a.trades[0]["status"] == "open":
            entries[i] = a.trades[0]
    return {
        "signals": signals,
        "estimates": len(predictions),
        "minimum": min(predictions.values(), default=None),
        "maximum": max(predictions.values(), default=None),
        "estimated_20": sum(v >= 0.2 for v in predictions.values()),
        "resolved_20": len(resolved),
        "achieved_20": sum(v >= 0.2 - 1e-12 for v in resolved),
        "last": last,
    }


def compare(
    m: Market,
    items: list[ReleasedInstrument],
    book: Book,
    data: Flows,
    key: str,
    folder: Path,
    capital: float = INITIAL,
) -> Row:
    restricted, counts = filter_book(m, book, key, data, capital)
    filtered = account(m, key, restricted, capital=capital)
    filtered.spend_cap = capital
    filtered.run(START, END)
    digest = save(
        folder / f"{key}-flow.json",
        {
            "rule": key,
            "version": "large_move_flow_653_v1",
            "trades": filtered.trades,
            "equity": filtered.equity,
            "by_year": filtered.stats()["by_year"],
        },
    )
    result: Row = {
        "id": key,
        "counts": counts,
        "ledger_sha256": digest,
        "account": summary(filtered),
        "watch": watch(account(m, key, restricted, capital=capital), items),
        "last": filtered.last(),
        "estimates": estimate(m, key, restricted, capital),
        "base_estimates": estimate(m, key, book, capital),
    }
    for label, start, cost in (
        ("double_cost", START, 2),
        ("recent", RECENT, 1),
        ("base_recent", RECENT, 1),
        ("base_double_cost", START, 2),
        ("base", START, 1),
    ):
        trial = account(
            m, key, book if label.startswith("base") else restricted, cost=cost, capital=capital
        )
        trial.spend_cap = capital
        trial.run(start, END)
        result[label] = summary(trial)
    return result


def export(
    m: Market, items: list[ReleasedInstrument], book: Book, source: Path, folder: Path
) -> None:
    data, coverage = load_flows(requests_for(m, book), source)
    folder.mkdir(exist_ok=False)
    details = [compare(m, items, book, data, key, folder) for key in KEYS]
    digest = save(
        folder / "large_move_flow.json",
        {
            "version": "large_move_flow_653_v1",
            "verified": False,
            "source": "tushare.moneyflow",
            "fields": FIELDS,
            "lookback": 10,
            "coverage": coverage,
            "records": details,
        },
    )
    print(digest)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--industry", type=Path, required=True)
    parser.add_argument("--root", type=Path, default=Path("data_releases"))
    parser.add_argument(
        "--source", type=Path, help="Without this directory, write only a request plan."
    )
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    mapping = industry_map(args.industry)
    m, boards, items = load_inputs(args.root)
    book = screens(m, boards, mapping)
    if args.source is None:
        print(save(args.output, requests_for(m, book)))
        return
    export(m, items, book, args.source, args.output)


if __name__ == "__main__":
    main()
