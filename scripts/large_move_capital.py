"""#653. Re-rank on a 50,000 yuan balance with a 50,000 yuan spending cap."""

from __future__ import annotations

import argparse
from pathlib import Path

from scripts.large_move_flow import FIELDS, KEYS, compare, load_flows, requests_for
from scripts.large_move_study import account, save, summary, watch

from finboard_backtest.large_move import END, LABELS, RECENT, START, Book, quantity, screens
from finboard_backtest.large_move_market import industry_map, load_inputs
from finboard_backtest.single_account import INITIAL, Row
from finboard_backtest.single_market import Market
from finboard_data.releases import ReleasedInstrument

CAPITAL = 50_000.0


def accessibility(m: Market, book: Book, key: str) -> Row:
    small = account(m, key, book)
    large = account(m, key, book, capital=CAPITAL)
    extra = added_days = common = different = 0
    for i in book[key, False]:
        first = small._pick(i)
        second = large._pick(i)
        if not second:
            if first:
                raise ValueError("large_move_budget_order")
            continue
        extra += second[1] - (first[1] if first else 0)
        if not first:
            added_days += 1
            continue
        common += 1
        different += int(first[0] != second[0])
    return {
        "extra_symbol_days": extra,
        "additional_days": added_days,
        "common_days": common,
        "changed_top": different,
    }


def larger_study(
    m: Market, items: list[ReleasedInstrument], book: Book, key: str, folder: Path
) -> Row:
    main = account(m, key, book, capital=CAPITAL)
    main.spend_cap = CAPITAL
    main.run(START, END)
    record: Row = {
        "id": key,
        "budget": CAPITAL,
        "access": accessibility(m, book, key),
        "min_lot_above_5000": sum(
            1
            for t in main.trades
            if t["qty"] and not quantity(INITIAL, t["entry"], 1, star=key == "S")
        ),
        "capped": summary(main),
        "watch": watch(account(m, key, book, capital=CAPITAL), items),
        "last": main.last(),
        "ledger_sha256": save(
            folder / f"{key}.json",
            {
                "rule": key,
                "version": "large_move_50k_653_v1",
                "budget": CAPITAL,
                "trades": main.trades,
                "equity": main.equity,
                "by_year": main.stats()["by_year"],
            },
        ),
    }
    for kind in ("control", "double_cost", "recent", "rolling"):
        alt = account(
            m,
            key,
            book,
            control=kind == "control",
            cost=2 if kind == "double_cost" else 1,
            capital=CAPITAL,
        )
        if kind != "rolling":
            alt.spend_cap = CAPITAL
        alt.run(RECENT if kind == "recent" else START, END)
        record[kind] = summary(alt)
    return record


def export_larger(
    m: Market, items: list[ReleasedInstrument], book: Book, source: Path, folder: Path
) -> None:
    data, coverage = load_flows(requests_for(m, book, CAPITAL), source)
    folder.mkdir(exist_ok=False)
    records = []
    for key in LABELS:
        r = larger_study(m, items, book, key, folder)
        if key in KEYS:
            flow = compare(m, items, book, data, key, folder, CAPITAL)
            for name in ("base", "base_recent", "base_double_cost"):
                if flow.pop(name) != r["capped" if name == "base" else name.removeprefix("base_")]:
                    raise ValueError("large_move_budget_baseline")
            r["large_orders"] = flow
        records.append(r)
    print(
        save(
            folder / "large_move_50k.json",
            {
                "version": "large_move_50k_653_v1",
                "verified": False,
                "budget": CAPITAL,
                "large_order_source": {
                    "source": "tushare.moneyflow",
                    "fields": FIELDS,
                    "lookback": 10,
                    "coverage": coverage,
                },
                "records": records,
            },
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--industry", type=Path, required=True)
    parser.add_argument("--root", type=Path, default=Path("data_releases"))
    parser.add_argument(
        "--source", type=Path, help="Omit this directory to write only the request plan."
    )
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    mapping = industry_map(args.industry)
    m, boards, items = load_inputs(args.root)
    book = screens(m, boards, mapping)
    if args.source is None:
        print(save(args.output, requests_for(m, book, CAPITAL)))
        return
    export_larger(m, items, book, args.source, args.output)


if __name__ == "__main__":
    main()
