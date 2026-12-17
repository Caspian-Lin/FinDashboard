"""Additional early-history evidence from point-in-time announced financials."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from finboard_data.releases import load_dataset_release

from .opportunity_data import Vector, _table
from .single_market import Market

FINANCIAL_ID = "desktop-full-financial-indicators-20150105-20261127-v3"
FINANCIAL_SHA = "c24fbe21008a5de5c3f703367c947b1d2c2bbf4b11497f0c20060b60ac43d49d"
COLUMNS = (
    "roe_q",
    "revenue_yoy",
    "net_profit_yoy",
    "operating_cash_flow_per_share",
    "eps",
    "debt_to_assets",
)
KEYS = ("roe", "growth", "profit_growth", "cash_ratio", "solvency", "age")


def align_reports(days: Vector, rows: list[dict[str, Any]]) -> Vector:
    """No later amendment may overrule a past rating at the earlier cutoff."""
    events: dict[tuple[int, date], set[tuple[float | None, ...]]] = {}
    for row in rows:
        if not row["announcement_date"] or not row["available_at"] or not row["report_period"]:
            continue
        ts = datetime.fromisoformat(str(row["available_at"]))
        if ts.tzinfo is None:
            raise ValueError("single_financial_missing_timezone")
        ann = date.fromisoformat(str(row["announcement_date"]))
        # 09:00 UTC = 17:00 Shanghai. No report before the day after the announcement.
        utc = ts.astimezone(UTC)
        cutoff = utc.replace(hour=9, minute=0, second=0, microsecond=0)
        ready = max(ann + timedelta(days=1), utc.date() + timedelta(days=int(utc > cutoff)))
        if row["report_period"] > ann:
            continue
        start = int(days.searchsorted(np.datetime64(ready)))
        if start < len(days):
            events.setdefault((start, row["report_period"]), set()).add(
                tuple(row[k] for k in COLUMNS)
            )
    result = np.full((len(days), len(KEYS)), np.nan)
    last = date.min
    for (start, period), versions in sorted(events.items()):
        if period < last:
            continue
        last = period
        stop = min(len(days), start + 120)
        result[start:stop] = np.nan
        if len(versions) != 1:
            continue
        roe, growth, profit, cash, eps, debt = next(iter(versions))
        coverage = cash / eps if cash is not None and eps is not None and eps > 0 else None
        result[start:stop, :5] = [
            roe,
            growth,
            profit,
            coverage,
            -debt if debt is not None else None,
        ]
        result[start:stop, 5] = np.arange(stop - start)
    return result


def with_financials(m: Market, root: Path) -> Market:
    if str(m.days[-1]) != "2023-12-29":
        raise ValueError("single_financial_window_locked")
    release = load_dataset_release(root / FINANCIAL_ID)
    if (
        not release.is_usable
        or release.release_checksum != FINANCIAL_SHA
        or release.release_id != FINANCIAL_ID
    ):
        raise ValueError("single_financial_anchor")
    items = {s.code: s for s in release.instruments if s.ready}
    columns = ["report_period", "available_at", "announcement_date", *COLUMNS]
    data = dict(m.data)
    for k in KEYS:
        data[k] = np.full(m["close"].shape, np.nan)

    def read(j: int) -> None:
        item = items.get(m.codes[j])
        if not item:
            return
        table = _table(root / FINANCIAL_ID, item, columns)
        series = align_reports(m.days, table.to_pylist())
        for f, key in enumerate(KEYS):
            data[key][:, j] = series[:, f]

    with ThreadPoolExecutor(max_workers=3) as pool:
        for j, _ in enumerate(pool.map(read, range(len(m.codes)))):
            if (j + 1) % 1000 == 0:
                print(j + 1, "financial files checked", flush=True)
    return Market(m.days, m.codes, data, m.actions)
