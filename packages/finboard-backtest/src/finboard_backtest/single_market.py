"""Verified day-by-stock arrays for the isolated, single-slot historical study."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

from finboard_data.releases import ResearchDatasetRelease, load_dataset_release

from .opportunities import Plan, features
from .opportunity_data import (
    Sample,
    Vector,
    _aligned,
    _instrument,
    _table,
    _visible,
    eligible_stock,
)

ANCHORS = {
    "desktop-full-bars-none-20150105-20261127-v11": "d05231837e8c673f0a09eaaeba3cd3c97dfbf1371fd7db27f1170bfafe478490",
    "desktop-full-daily-metrics-20150105-20261127-v4": "429c2e98e6cca91774560118b00283892b3c16fb446ee5b5c66b560df9678c92",
    "desktop-full-equity-execution-daily-20150105-20261127-v13": "e5fc6b5b241c2fe80df8d5972e3a3538ef736f44694641a2e4f2154950bc8dc3",
    "desktop-full-corporate-actions-20150105-20261127-v3": "d53e0fa95d59e65d881526a6fd331d2770ca8256e322e6b6aa8db41682c02079",
}
BARS = next(iter(ANCHORS))
_PRICE = ("opening", "high", "low", "close", "up", "down", "factor", "pe", "pb", "turnover")
_DERIVED = ("cap", "yield_ttm", "risk", "ret5", "ret20", "turn_ratio", "day_move", "recovery")
_BOOL = ("tradable", "eligible")


@dataclass(frozen=True)
class Distribution:
    record: int
    pay: int
    listed: int
    cash: float
    shares: float


@dataclass(frozen=True)
class Market:
    days: Vector
    codes: list[str]
    data: dict[str, Vector]
    actions: dict[tuple[int, int], Distribution]

    def __getitem__(self, name: str) -> Vector:
        return self.data[name]


def _actions(sample: Sample, release: ResearchDatasetRelease, code: str) -> dict[int, Distribution]:
    item = release.instrument(code)
    if not item or not item.ready:
        return {}
    table = _table(
        sample.root / release.release_id,
        item,
        [
            "action_type",
            "available_at",
            "ex_date",
            "record_date",
            "pay_date",
            "listing_date",
            "cash_per_share_pre_tax",
            "bonus_per_share",
            "capitalization_per_share",
        ],
    )
    result: dict[int, Distribution] = {}
    days = sample.days

    def index(value: date | None) -> int:
        return int(days.searchsorted(np.datetime64(value))) if value is not None else -1

    for row in table.to_pylist():
        ex = row["ex_date"]
        if not ex or not row["record_date"] or row["action_type"] != "cash_or_stock_distribution":
            continue
        d = int(days.searchsorted(np.datetime64(ex)))
        if d >= len(days) or days[d] != np.datetime64(ex):
            continue
        stamp = row["available_at"]
        if (
            not stamp
            or stamp.tzinfo is None
            or stamp.timestamp() > int(days[d].astype(int)) * 86400 + 9 * 3600
        ):
            continue

        cash = float(row["cash_per_share_pre_tax"] or 0)
        shares = float(row["bonus_per_share"] or 0) + float(row["capitalization_per_share"] or 0)
        if (shares > 0 or cash > 0) and index(row["record_date"]) < d:
            event = Distribution(
                index(row["record_date"]),
                index(row["pay_date"]),
                index(row["listing_date"]),
                cash,
                shares,
            )
            if (
                not np.isfinite(cash + shares)
                or shares < 0
                or cash < 0
                or (cash and event.pay < d)
                or (shares and event.listed < d)
            ):
                event = Distribution(-1, -1, -1, 0, 0)
            # Identical rights with a nullable zero are duplicated in this release.
            # Keep conflicts explicitly unresolved; do not cherry-pick a positive amount.
            if d in result and event != result[d]:
                event = Distribution(-1, -1, -1, 0, 0)
            result[d] = event
    return result


def load_market(root: Path, end: date, workers: int = 4) -> Market:
    releases = tuple(load_dataset_release(root / key) for key in ANCHORS)
    if {r.release_id: r.release_checksum for r in releases} != ANCHORS:
        raise ValueError("single_unexpected_release")
    sample = Sample.prepare(root, releases[:3], end)
    codes = sorted(s.code for s in sample.bars.instruments if eligible_stock(s))
    return assemble_market(sample, releases[3], codes, workers)


def assemble_market(
    sample: Sample, corporate: ResearchDatasetRelease, codes: list[str], workers: int = 3
) -> Market:
    """Load a bounded page with the same pricing and eligibility as the frozen ledger."""
    covered = {s.code for s in corporate.instruments if s.ready}
    shape = (len(sample.days), len(codes))
    data = {
        k: np.empty(shape, dtype=bool if k in _BOOL else float)
        for k in (*_PRICE, *_DERIVED, *_BOOL)
    }
    data["auction"] = np.empty(shape, dtype=bool)
    actions: dict[tuple[int, int], Distribution] = {}

    def ingest(j: int) -> dict[int, Distribution]:
        code = codes[j]
        tape = sample.read(code, auction=data["auction"][:, j])
        for k in (*_PRICE, *_BOOL):
            data[k][:, j] = getattr(tape, k)
        table = _table(
            sample.root / sample.metrics.release_id,
            _instrument(sample.metrics, code),
            ["trade_date", "available_at", "total_market_cap", "dividend_yield_ttm"],
        )
        cap, div = _aligned(
            sample.days,
            table,
            "trade_date",
            ["total_market_cap", "dividend_yield_ttm"],
            _visible(table, string=True),
        )
        data["cap"][:, j] = cap
        data["yield_ttm"][:, j] = np.where(np.isfinite(div), div, 0.0)
        f = features(tape, Plan())
        data["risk"][:, j] = f.risk
        data["ret5"][:, j] = f.ret5
        adj = tape.close * tape.factor
        with np.errstate(divide="ignore", invalid="ignore"):
            data["ret20"][:, j] = np.r_[np.full(20, np.nan), adj[20:] / adj[:-20] - 1]
            data["day_move"][:, j] = tape.close / tape.opening - 1
            data["recovery"][:, j] = np.where(
                tape.high > tape.low, (tape.close - tape.low) / (tape.high - tape.low), 0.5
            )
            prev = np.lib.stride_tricks.sliding_window_view(tape.turnover, 5).mean(1)
            data["turn_ratio"][:, j] = np.r_[np.full(5, np.nan), tape.turnover[5:] / prev[:-1]]
        return _actions(sample, corporate, code) if code in covered else {}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for j, events in enumerate(pool.map(ingest, range(len(codes)))):
            actions.update({(day, j): a for day, a in events.items()})
            if (j + 1) % 500 == 0:
                print(f"{j + 1}/{len(codes)} verified", flush=True)
    return Market(sample.days, codes, data, actions)
