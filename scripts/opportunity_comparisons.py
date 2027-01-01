"""Derive fixed-window read models from frozen ledgers, with no selection or replay."""

from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import math
from bisect import bisect_right
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from functools import lru_cache
from itertools import pairwise
from pathlib import Path

from finboard_app.cash_reference import CASH_SHA256, CASH_VERSION, cash_returns
from finboard_app.opportunity_comparison import CAPITALS
from finboard_app.research_diagnostics import interval_metrics
from finboard_backtest.opportunity_data import _dates, _instrument, _table
from finboard_backtest.single_account import Row
from finboard_backtest.single_market import ANCHORS, BARS
from finboard_backtest.strategy_spec.universe_precheck import is_benchmark_only_instrument
from finboard_data.releases import load_dataset_release

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "packages/finboard-app/src/finboard_app"
SELECTIVE = ROOT / "docs/research/rounds/2026-12-18-selective"
INDICES = ("000300.SH", "000905.SH", "000852.SH", "000001.SH")
type Prices = dict[str, dict[date, float]]
type Marks = Callable[[str], dict[date, float]]


def prices(root: Path) -> Prices:
    release = load_dataset_release(root / BARS)
    if release.release_checksum != ANCHORS[BARS] or release.release_id != BARS:
        raise ValueError("comparison_bars_identity")
    result = {}
    for symbol in INDICES:
        item = _instrument(release, symbol)
        if not is_benchmark_only_instrument(item) or item.instrument_type.value != "index":
            raise ValueError("comparison_not_index")
        table = _table(root / BARS, item, ["timestamp", "close"])
        days = _dates(table, "timestamp").tolist()
        values = table["close"].to_pylist()
        if not all(v is not None and math.isfinite(v) and v > 0 for v in values):
            raise ValueError("comparison_price_missing")
        result[symbol] = dict(zip(days, values, strict=True))
    return result


def months_before(end: date, months: int) -> date:
    year, month = divmod(end.year * 12 + end.month - 1 - months, 12)
    return date(year, month + 1, min(end.day, calendar.monthrange(year, month + 1)[1]))


def windows(days: list[date]) -> dict[str, tuple[date, date]]:
    first, last = days[0], days[-1]
    periods = {"all": (first, last)}
    for months, back, key in [(3, 0, "3m"), (6, 0, "6m"), (12, 0, "12m"), (24, 12, "prior_12m")]:
        left, right = months_before(last, months), months_before(last, back)
        if first <= left:
            periods[key] = (days[bisect_right(days, left)], days[bisect_right(days, right) - 1])
    for year in range(first.year, last.year + 1):
        periods[str(year)] = (max(first, date(year, 1, 1)), min(last, date(year, 12, 31)))
    last_by_month = {day.strftime("%Y-%m"): day for day in days}
    for back in reversed(range(12)):
        label = months_before(last, back).strftime("%Y-%m")
        month_end = last_by_month.get(label)
        if month_end is None:
            continue
        left = months_before(month_end, 12)
        if first <= left:
            periods["rolling_" + label] = (days[bisect_right(days, left)], month_end)
    return periods


def stock_closes(root: Path) -> Marks:
    release = load_dataset_release(root / BARS)
    if release.release_checksum != ANCHORS[BARS] or release.release_id != BARS:
        raise ValueError("comparison_bars_identity")

    @lru_cache(maxsize=64)
    def read(symbol: str) -> dict[date, float]:
        item = _instrument(release, symbol)
        if is_benchmark_only_instrument(item) or item.instrument_type.value != "stock":
            raise ValueError("comparison_only_stock")
        table = _table(root / BARS, item, ["timestamp", "close"])
        days = _dates(table, "timestamp").tolist()
        return {
            day: float(value)
            for day, value in zip(days, table["close"].to_pylist(), strict=True)
            if value is not None and math.isfinite(value) and value > 0
        }

    return read


def stock_weights(
    points: list[tuple[date, Decimal]], trades: list[Row], marks: Marks | None = None
) -> dict[date, float]:
    """Reconcile each close to cash including receivables and outstanding shares."""
    flows = {str(day): (Decimal(0), 0) for day, _ in points}
    entries: dict[str, Row] = {}

    def book(day: str, amount: Decimal, shares: int) -> None:
        if day not in flows or not amount.is_finite() or amount != round(amount, 2):
            raise ValueError("comparison_cash_flow")
        cash, units = flows[day]
        flows[day] = (cash + amount, units + shares)

    for trade in trades:
        if trade["entry_day"] is None:
            if trade["sales"] or trade["distributions"] or trade["qty"]:
                raise ValueError("comparison_unfilled_flow")
            continue
        if trade["entry_day"] in entries or trade["qty"] <= 0:
            raise ValueError("comparison_duplicate_entry")
        entries[trade["entry_day"]] = trade
        book(trade["entry_day"], -Decimal(str(trade["invested"])), trade["qty"])
        for dividend in trade["distributions"]:
            # The ledger includes dividends receivable from the ex-date.
            # Settlement moves cash between accounts but does not add to NAV.
            book(dividend["day"], Decimal(str(dividend["cash"])), dividend["shares"])
        for sale in trade["sales"]:
            gross = round(Decimal(str(sale["price"])) * sale["shares"], 2)
            book(sale["day"], gross - Decimal(str(sale["charge"])), -sale["shares"])

    nonstock = points[0][1]
    shares = 0
    last_price = 0.0
    closes: dict[date, float] = {}
    weights: dict[date, float] = {}
    for day, total in points:
        if entry := entries.get(str(day)):
            if shares:
                raise ValueError("comparison_overlapping_trades")
            if marks:
                closes = marks(entry["top"][0]["symbol"])
                last_price = entry["entry"]
        delta, units = flows[str(day)]
        shares += units
        nonstock += delta
        if (
            not total.is_finite()
            or total <= 0
            or shares < 0
            or not 0 <= nonstock <= total
            or (shares == 0) != (total == nonstock)
        ):
            raise ValueError(f"comparison_exposure_mismatch:{day}")
        if marks and shares:
            # Independently price all outstanding units, including shares
            # awaiting listing. The ledger carries its last valid close on a halt.
            last_price = closes.get(day, last_price)
            if total - nonstock != Decimal(str(round(shares * last_price, 2))):
                raise ValueError(f"comparison_stock_value_mismatch:{day}")
        weights[day] = float((total - nonstock) / total)
    return weights


def weighted_reference(dates: list[date], market: Prices, weights: dict[date, float]) -> Row:
    """Apply the previous close's stock weight to each subsequent index return."""
    if len(dates) < 2:
        raise ValueError("comparison_empty_exposure")
    return {
        "mean_weight": math.fsum(weights[d] for d in dates[:-1]) / (len(dates) - 1),
        "indices": {
            code: math.prod(
                1 + weights[d] * (prices[nxt] / prices[d] - 1) for d, nxt in pairwise(dates)
            )
            - 1
            for code, prices in market.items()
        },
    }


def compare(
    account: Row,
    market: Prices,
    *,
    budget: float,
    target: int,
    marks: Marks | None = None,
    whole_only: bool = False,
) -> dict[str, Row]:
    points = [(date.fromisoformat(p["day"]), Decimal(str(p["value"]))) for p in account["equity"]]
    days = [p[0] for p in points]
    if not days or points[0][1] != Decimal(str(budget)) or sorted(set(days)) != days:
        raise ValueError("comparison_ledger_anchor")
    for symbol in INDICES:
        if days != [d for d in market[symbol] if days[0] <= d <= days[-1]]:
            raise ValueError(f"comparison_session_mismatch:{symbol}")
    trades = [r for r in account["trades"] if r["status"] == "closed"]
    sessions = {d.isoformat() for d in days}
    if any(r["exit_day"] not in sessions for r in trades):
        raise ValueError("comparison_exit_day")
    if any(
        not 0 < r["invested"] <= r["cash_before"]
        or not math.isclose(r["net"], r["profit"] / r["invested"], abs_tol=1e-12)
        for r in trades
    ):
        raise ValueError("comparison_trade_denominator")
    weights = stock_weights(points, account["trades"], marks)
    result = {}
    periods = {"all": (days[0], days[-1])} if whole_only else windows(days)
    for key, (first, last) in periods.items():
        metrics = interval_metrics(points, first, last, Decimal(str(budget)))
        start = date.fromisoformat(metrics["anchor_date"])
        end = date.fromisoformat(metrics["observed_end"])
        if end <= start:
            raise ValueError("comparison_missing_interval")
        sample = [
            r
            for r in trades
            if metrics["observed_start"] <= r["exit_day"] <= metrics["observed_end"]
        ]
        benchmark = {symbol: series[end] / series[start] - 1 for symbol, series in market.items()}
        result[key] = {
            "anchor": str(start),
            "end": str(end),
            "net": metrics["net_return"],
            "drawdown": metrics["max_drawdown"],
            "indices": benchmark,
            "exposure": weighted_reference(
                days[bisect_right(days, start) - 1 : bisect_right(days, end)], market, weights
            ),
            "cash": cash_returns(start, end),
            "closed": len(sample),
            "won": sum(r["profit"] > 0 for r in sample),
            "confirmed": sum(bool(r["confirmed"]) for r in sample),
            "met": sum(r["net"] >= target / 100 for r in sample),
            "met_on_cash": sum(
                Decimal(str(r["profit"])) * 100 >= Decimal(str(r["cash_before"])) * target
                for r in sample
            ),
        }
        if key.isdigit():
            yearly = account.get("selected", account)["by_year"][key]
            if (
                yearly["closed"] != len(sample)
                or yearly["wins"] != result[key]["won"]
                or not math.isclose(yearly["return"], metrics["net_return"], abs_tol=1e-12)
            ):
                raise ValueError("comparison_annual_drift")
    return result


def minimum_charges(trades: list[Row]) -> Row:
    """Additional nominal commissions on the same fills, before fee rounding."""
    notionals = [Decimal(str(row["entry"])) * row["qty"] for row in trades if row["entry_day"]]
    notionals.extend(
        Decimal(str(sale["price"])) * sale["shares"] for row in trades for sale in row["sales"]
    )
    premiums = [max(Decimal(0), Decimal(5) - size * Decimal("0.0003")) for size in notionals]
    return {
        "fills": len(notionals),
        "minimum_charged": sum(p > 0 for p in premiums),
        "minimum_premium": float(round(sum(premiums, Decimal(0)), 2)),
    }


def build(market: Prices, capital: Path, *, marks: Marks | None = None) -> Row:
    digests: dict[str, str] = {}

    def read(path: Path, *, name: str | None = None) -> Row:
        raw = path.read_text(encoding="utf-8")
        digests[name or path.name] = hashlib.sha256(raw.encode()).hexdigest()
        result: Row = json.loads(raw)
        return result

    larger = read(capital, name="single_capital_v1.json")
    if set(larger) != {str(b) for b in CAPITALS}:
        raise ValueError("comparison_capital_set")
    original = read(APP / "single_rank_evidence.json")
    carry = read(APP / "single_carry_evidence.json")
    accounts = {
        "original": original,
        "5000": carry,
        **{str(b): larger[str(b)] for b in CAPITALS[1:]},
    }
    for key, account in accounts.items():
        if account["anchors"] != ANCHORS or account["verified"] is not False:
            raise ValueError("comparison_anchors")
        budget = account["budget"]
        if key != "original" and (
            budget != int(key)
            or account["selected"]["id"] != "D"
            or account["rules"] != carry["rules"]
            or account["target_pct"] != carry["target_pct"]
        ):
            raise ValueError("comparison_capital_identity")
    reports = {}
    options = []
    for key, account in accounts.items():
        budget = account["budget"]
        review = compare(account, market, budget=budget, target=account["target_pct"], marks=marks)
        reports[key] = review
        if key != "original":
            selected = account["selected"]
            options.append(
                {
                    "budget": budget,
                    "execution": {**larger[key]["execution"], **minimum_charges(account["trades"])},
                    "net": review["all"]["net"],
                    "recent": review["12m"]["net"],
                    "drawdown": review["all"]["drawdown"],
                    "signals": selected["signals"],
                    "fees": selected["fees"],
                    "stress": selected["stress_return"],
                    "closed": review["all"]["closed"],
                    "met": review["all"]["met"],
                    "met_on_cash": review["all"]["met_on_cash"],
                    "issues": len(selected["issues"]) + len(selected["stress_issues"]),
                }
            )
    selective = read(APP / "selective_evidence.json")
    for row in selective["records"]:
        path = SELECTIVE / (row["id"] + ".json")
        ledger = read(path)
        if digests.pop(path.name) != row["ledger_sha256"] or ledger["rule"] != row["id"]:
            raise ValueError("comparison_selective_source")
        reports["selective_" + row["id"]] = compare(
            ledger, market, budget=selective["budget"], target=selective["target_pct"], marks=marks
        )
    return {
        "version": "opportunity_comparison_v1",
        "sources": digests,
        "release": BARS,
        "checksum": ANCHORS[BARS],
        "cash_version": CASH_VERSION,
        "cash_sha256": CASH_SHA256,
        "capital_options": options,
        "windows": reports,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--capital", type=Path, default=APP / "single_capital_v1.json")
    parser.add_argument("--root", type=Path, default=Path("data_releases"))
    args = parser.parse_args()
    model = build(prices(args.root), args.capital, marks=stock_closes(args.root))
    text = json.dumps(model, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
    with args.output.open("x", encoding="utf-8", newline="\n") as target:
        target.write(text)
    print(hashlib.sha256(text.encode()).hexdigest())


if __name__ == "__main__":
    main()
