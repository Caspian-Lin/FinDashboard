"""股指和贵金属期货链路测试使用的人工样本。"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path


START = date(2025, 6, 11)
END = date(2025, 6, 24)
SAMPLE_DAY = date(2025, 6, 16)
DAILY_SOURCE = "fixture_daily"
INTRADAY_SOURCE = "fixture_l1"


def write_jsonl(path: Path, rows: Iterable[dict[str, object]]) -> None:
    path.write_text(
        "".join(json.dumps(row, default=str, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


def read_jsonl(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def write_futures_fixture(root: Path) -> tuple[Path, Path, Path, Path]:
    contracts, daily, calendar, intraday = (
        root / f"{name}.jsonl" for name in ("contracts", "daily", "calendar", "intraday")
    )
    days = [START + timedelta(days=i) for i in range((END - START).days + 1)]
    open_days = [day for day in days if day.weekday() < 5]
    open_previous = dict(zip(open_days, [START - timedelta(days=1), *open_days[:-1]], strict=True))
    instruments = (
        ("if2506.cfx", "2025-06-20", "2025-06-20", 3800, 1, 300, "0.2"),
        ("IF2507.CFFEX", "2025-07-18", "2025-07-18", 3810, 1, 300, "0.2"),
        ("au2506.shf", "2025-06-18", "2025-06-16", 560, -1, 1000, "0.02"),
        ("AU2508.SHFE", "2025-08-15", "2025-08-14", 565, -1, 1000, "0.02"),
    )
    write_jsonl(
        contracts,
        [
            {
                "symbol": symbol,
                "name": f"人工样本 {symbol}",
                "list_date": "2025-05-19",
                "last_trade_date": last,
                "delivery_start_date": delivery,
                "available_at": "2025-05-16T18:30:00+08:00",
            }
            for symbol, last, delivery, *_ in instruments
        ],
    )
    write_jsonl(
        calendar,
        [
            {
                "exchange": exchange,
                "cal_date": day,
                "is_open": day in open_days,
                "source": "fixture_cal",
            }
            for exchange in ("CFFEX", "SHFE")
            for day in days
        ],
    )
    daily_rows: list[dict[str, object]] = []
    for symbol, last, _delivery, base, trend, multiplier, tick_size in instruments:
        previous_settlement = base
        for offset, trade_day in enumerate(open_days):
            if trade_day > date.fromisoformat(last):
                break
            is_after_roll = trade_day >= SAMPLE_DAY
            is_gold = symbol.upper().startswith("AU")
            listing_case = symbol == "au2506.shf" and trade_day == date(2025, 6, 13)
            reported = "no_trade" if listing_case else "trading"
            row_open_at = (
                f"{open_previous[trade_day]}T21:00:00+08:00"
                if is_gold
                else f"{trade_day}T09:30:00+08:00"
            )
            rules_at = (
                f"{open_previous[trade_day]}T20:30:00+08:00"
                if is_gold
                else f"{trade_day}T08:00:00+08:00"
            )
            settlement = previous_settlement if listing_case else previous_settlement + 2 * trend
            volume = 0 if listing_case else 100 + offset
            daily_rows.append(
                {
                    "symbol": symbol,
                    "source": DAILY_SOURCE,
                    "rules_source": "fixture_rules",
                    "trade_date": trade_day,
                    "session_open_at": row_open_at,
                    "session_close_at": f"{trade_day}T15:00:00+08:00",
                    "available_at": f"{trade_day}T15:50:00+08:00",
                    "rules_available_at": rules_at,
                    "open": None if listing_case else settlement,
                    "high": None if listing_case else settlement + 4,
                    "low": None if listing_case else settlement - 4,
                    "close": None if listing_case else settlement + trend,
                    "previous_settlement_price": previous_settlement,
                    "settlement_price": settlement,
                    "volume": volume,
                    "amount": volume * multiplier * settlement,
                    "open_interest": 5_000
                    if is_after_roll == symbol.upper().startswith(("IF2507", "AU2508"))
                    else 1_000,
                    "upper_limit": previous_settlement + 50,
                    "lower_limit": previous_settlement - 50,
                    "multiplier": multiplier,
                    "tick_size": tick_size,
                    "margin_rate": "0.15" if is_after_roll else "0.12",
                    "open_fee_rate": "0.000023",
                    "open_fee_per_lot": "0",
                    "close_fee_rate": "0.000023",
                    "close_fee_per_lot": "0",
                    "close_today_fee_rate": "0.00023",
                    "close_today_fee_per_lot": "0",
                    "trading_status": reported,
                }
            )
            previous_settlement = settlement
    write_jsonl(daily, daily_rows)
    intraday_rows: list[dict[str, object]] = [
        {
            "symbol": "AU2508.SHFE",
            "source": INTRADAY_SOURCE,
            "trade_date": SAMPLE_DAY,
            "kind": "minute_bar",
            "event_at": "2025-06-13T21:01:00+08:00",
            "available_at": "2025-06-13T21:01:05+08:00",
            "sequence": 0,
            "open": "558.04",
            "high": "558.14",
            "low": "557.44",
            "close": "558.04",
            "volume": 1,
            "amount": "558040",
        },
    ]
    for sequence in (35, 36):
        intraday_rows.append(
            {
                "symbol": "IF2507.CFFEX",
                "source": INTRADAY_SOURCE,
                "trade_date": SAMPLE_DAY,
                "kind": "l1_snapshot",
                "event_at": "2025-06-16T09:31:05.100+08:00",
                "available_at": f"2025-06-16T09:31:05.{150 + sequence}+08:00",
                "sequence": sequence,
                "last_price": "3817",
                "cumulative_volume": sequence + 12,
                "bid_price": "3817",
                "bid_size": 4,
                "ask_price": "3817.2",
                "ask_size": 6,
            }
        )
    write_jsonl(intraday, intraday_rows)
    return contracts, daily, calendar, intraday


def write_futures_research_fixture(root: Path) -> tuple[Path, Path, Path, list[date]]:
    """拓展多空和换月测试的人工行情,覆盖动量与波动率预热窗口。"""
    contracts, daily, calendar, _ = write_futures_fixture(root)
    start = date(2025, 1, 6)
    dates = [start + timedelta(days=index) for index in range(131)]
    trading = [day for day in dates if day.weekday() < 5]
    trade_set = set(trading)

    templates = {str(item["symbol"]): item for item in reversed(read_jsonl(daily))}
    entries = (
        ("IF2507.CFFEX", "IF2504.CFFEX", trading[80], 300, 1, 30),
        ("IF2507.CFFEX", "IF2507.CFFEX", date(2025, 7, 18), 350, 1, 30),
        ("AU2508.SHFE", "AU2508.SHFE", date(2025, 8, 15), 520, -1, 50),
    )
    metadata = []
    rows = []
    for template, code, expiry, initial, move, multiplier in entries:
        night = code.startswith("AU")
        metadata.append(
            {
                "symbol": code,
                "name": code,
                "list_date": "2024-09-02",
                "last_trade_date": expiry,
                "delivery_start_date": expiry,
                "available_at": "2024-08-30T16:00:00+08:00",
            }
        )
        previous = start - timedelta(days=3)
        for index, day in enumerate(trading):
            if day > expiry:
                break
            settled = initial + move * (index + 1)
            opened = settled - move * 2
            rows.append(
                {
                    **templates[template],
                    "symbol": code,
                    "trade_date": day,
                    "last_trade_date": expiry,
                    "delivery_start_date": expiry,
                    "session_open_at": (
                        f"{previous}T21:00:00+08:00" if night else f"{day}T09:30:00+08:00"
                    ),
                    "session_close_at": f"{day}T15:00:00+08:00",
                    "available_at": f"{day}T15:50:00+08:00",
                    "rules_available_at": (
                        f"{previous}T20:30:00+08:00" if night else f"{day}T08:00:00+08:00"
                    ),
                    "open": opened,
                    "close": settled + move,
                    "high": settled + 3,
                    "low": settled - 3,
                    "previous_settlement_price": settled - move,
                    "settlement_price": settled,
                    "amount": 1000 * multiplier * settled,
                    "volume": 1000,
                    "multiplier": multiplier,
                    "upper_limit": settled + 15,
                    "lower_limit": settled - 15,
                    "close_fee_per_lot": "2",
                }
            )
            previous = day
    write_jsonl(contracts, metadata)
    write_jsonl(daily, rows)
    write_jsonl(
        calendar,
        [
            {
                "exchange": exchange,
                "cal_date": day,
                "is_open": day in trade_set,
                "source": "fixture_cal",
            }
            for exchange in ("CFFEX", "SHFE")
            for day in dates
        ],
    )
    return contracts, daily, calendar, trading
