"""#653. Reproduce an offline study, never open a trading account or overwrite a report."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from finboard_app.research_diagnostics import interval_metrics
from finboard_backtest.large_move import (
    END,
    LABELS,
    RECENT,
    SPLIT,
    START,
    Account,
    Book,
    rule_for,
    screens,
)
from finboard_backtest.large_move_market import MAP_SHA, PDF_SHA, industry_map, load_inputs
from finboard_backtest.single_account import INITIAL, Row, fees, target_price
from finboard_backtest.single_market import ANCHORS, Market
from finboard_backtest.strategy_spec.universe_precheck import name_at_decision
from finboard_data.releases import ReleasedInstrument


def outcomes(trades: list[Row]) -> Row:
    return {
        "completed": len(trades),
        "profitable": sum(t["profit"] > 0 for t in trades),
        "touched": sum(bool(t.get("touch")) for t in trades),
        "confirmed": sum(bool(t["confirmed"]) for t in trades),
        "confirmed_in_20": sum(t.get("confirmed_day", 61) <= 20 for t in trades),
        "net_20": sum(5 * round(t["profit"] * 100) >= round(t["invested"] * 100) for t in trades),
        "stopped": sum(bool(t.get("stop")) for t in trades),
        "mean_net": sum(t["net"] for t in trades) / len(trades) if trades else None,
    }


def summary(a: Account) -> Row:
    stats = a.stats()
    pts = [(date.fromisoformat(t["day"]), Decimal(str(t["value"]))) for t in a.equity]
    measures = interval_metrics(pts, pts[0][0], pts[-1][0], Decimal(str(a.opening_balance)))
    keep = (
        "start",
        "end",
        "signals",
        "win_ci",
        "skipped",
        "win_rate",
        "total_return",
        "max_drawdown",
        "ending_equity",
        "fees",
        "issues",
        "open",
    )
    closed = [t for t in a.trades if t["status"] == "closed"]
    return {
        **{k: stats[k] for k in keep},
        **outcomes(closed),
        **{
            k: measures[k]
            for k in ("annualized_return", "annualized_return_calendar", "sharpe_rf0_ddof1")
        },
    }


def account(
    m: Market,
    key: str,
    book: Book,
    *,
    control: bool = False,
    cost: int = 1,
    one: bool = False,
    capital: float = INITIAL,
) -> Account:
    return Account(
        m,
        rule_for(key),
        pressure=cost,
        baseline=control,
        pools=book[key, control],
        one=one,
        cash=capital,
    )


def event(a: Account, i: int) -> Row | None:
    """One single-position path from a signal day. All valid exits remain in the denominator."""
    for j in range(i, len(a.market.days)):
        a.step(j)
        if a.slot is None:
            break
    if not a.trades:
        return None
    t = a.trades[0]
    return {**t, "issues": a.issues}


def path_60(m: Market, i: int, trade: Row, ids: dict[str, int]) -> tuple[float, bool] | None:
    """Diagnostic label only, recorded after both decisions. Never used to rank."""
    j = ids[trade["top"][0]["symbol"]]
    days = slice(i + 1, i + 61)
    if not m["tradable"][days, j].all():
        return None
    closes = m["close"][days, j] * m["factor"][days, j]
    gross = closes / (trade["entry"] * m["factor"][i + 1, j]) - 1
    return float(gross[-1]), bool(gross[1:].max() >= 0.2 - 1e-12)


def path_stats(paths: list[tuple[float, bool]]) -> Row:
    return {
        "count": len(paths),
        "ever_20": sum(hit for _, hit in paths),
        "end_20": sum(x >= 0.2 - 1e-12 for x, _ in paths),
        "mean_60": sum(x for x, _ in paths) / len(paths) if paths else None,
    }


def paired(m: Market, key: str, book: Book) -> Row:
    pairs: list[tuple[Row, Row]] = []
    candidates = incomplete = missing = 0
    ids = {code: j for j, code in enumerate(m.codes)}
    with_flow = []
    no_flow = []
    for i in book[key, False]:
        if str(m.days[i]) < START or i + 61 >= len(m.days):
            continue
        t = event(account(m, key, book, one=True), i)
        if not t:
            continue
        candidates += 1
        alt = event(account(m, key, book, control=True, one=True), i)
        if not alt or t["status"] != "closed" or alt["status"] != "closed":
            incomplete += 1
            continue
        if t["issues"] or alt["issues"]:
            missing += 1
        path = path_60(m, i, t, ids)
        other = path_60(m, i, alt, ids)
        if path and other:
            with_flow.append(path)
            no_flow.append(other)
        pairs.append((t, alt))
    return {
        "path_without_exits": {"full": path_stats(with_flow), "control": path_stats(no_flow)},
        "eligible": candidates,
        "incomplete": incomplete,
        "with_issues": missing,
        "different": sum(a["top"][0]["symbol"] != b["top"][0]["symbol"] for a, b in pairs),
        "full": outcomes([a for a, _ in pairs]),
        "control": outcomes([b for _, b in pairs]),
    }


def watch(a: Account, items: list[ReleasedInstrument]) -> Row | None:
    i = len(a.market.days) - 1
    result = a._pick(i)
    if result is None:
        return None
    sid, n, rows = result
    top = rows[0]
    name, exact = name_at_decision(items[sid], date.fromisoformat(END))
    price = top["close"]
    shares = a._buy_quantity(sid, price)
    return {
        **top,
        "pool": n,
        "name": name if exact else None,
        "flat_open_only": {
            "qty": shares,
            "fees": fees(round(shares * price, 2), sell=False, pressure=1),
            "target": target_price(price, 20),
            "filled": False,
        },
    }


def study(m: Market, book: Book, items: list[ReleasedInstrument], key: str) -> tuple[Row, Row]:
    main = account(m, key, book)
    main.run(START, END)
    capped = account(m, key, book)
    capped.spend_cap = INITIAL
    capped.run(START, END)
    control = account(m, key, book, control=True)
    control.run(START, END)
    stress = account(m, key, book, cost=2)
    stress.run(START, END)
    early = account(m, key, book)
    early.run(START, SPLIT)
    if main.equity[: len(early.equity)] != early.equity:
        raise ValueError("large_move_prefix")
    late = account(m, key, book)
    late.run(RECENT, END)
    record = {
        "version": "large_move_653_v1",
        "rule": key,
        "trades": main.trades,
        "equity": main.equity,
        "by_year": main.stats()["by_year"],
    }
    return {
        "id": key,
        "name": LABELS[key],
        "account": summary(main),
        "over_budget": sum(t.get("invested", 0) > INITIAL for t in main.trades),
        "min_lot_above_budget": sum(
            (gross := round(t["entry"] * (200 if key == "S" else 100), 2))
            + fees(gross, sell=False, pressure=1)
            > INITIAL
            for t in main.trades
            if t["qty"]
        ),
        "capped": summary(capped),
        "control": summary(control),
        "double_cost": summary(stress),
        "early": summary(early),
        "recent": summary(late),
        "overlapping_pairs": paired(m, key, book),
        "watch": watch(account(m, key, book), items),
        "last": main.last(),
    }, record


def save(path: Path, value: Row) -> str:
    text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
    with path.open("x", encoding="utf8", newline="\n") as target:
        target.write(text)
    return hashlib.sha256(text.encode()).hexdigest()


def publish(
    m: Market, boards: list[str], items: list[ReleasedInstrument], book: Book, folder: Path
) -> None:
    folder.mkdir(exist_ok=False)
    records = []
    for key in LABELS:
        result, evidence = study(m, book, items, key)
        result["ledger_sha256"] = save(folder / f"{key}.json", evidence)
        records.append(result)
        print(key, result["account"]["completed"], result["account"]["net_20"], flush=True)
    digest = save(
        folder / "large_move_evidence.json",
        {
            "version": "large_move_653_v1",
            "verified": False,
            "start": START,
            "end": END,
            "budget": INITIAL,
            "target_pct": 20,
            "stop_pct": 8,
            "sessions": 60,
            "board_counts": {name: boards.count(name) for name in sorted(set(boards))},
            "anchors": ANCHORS,
            "csrc_pdf_sha256": PDF_SHA,
            "industry_map_sha256": MAP_SHA,
            "records": records,
        },
    )
    print(digest)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--industry", type=Path, required=True)
    parser.add_argument("--root", type=Path, default=Path("data_releases"))
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    mapping = industry_map(args.industry)
    m, boards, items = load_inputs(args.root)
    publish(m, boards, items, screens(m, boards, mapping), args.output)


if __name__ == "__main__":
    main()
