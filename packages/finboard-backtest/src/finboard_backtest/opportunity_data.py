"""Frozen, checksum-verified inputs for the manual-investor event study (#641)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from finboard_data.releases import (
    ReleasedInstrument,
    ResearchDatasetRelease,
    _safe_release_artifact,
)

from .strategy_spec.universe_precheck import is_benchmark_only_instrument, is_st_name

type Vector = np.ndarray[Any, Any]
KINDS = ("bars", "daily_metrics", "equity_execution_daily")
MAIN = frozenset(("sse_main", "szse_main"))
CLOCK = "000300.SH"


@dataclass(frozen=True, slots=True)
class Tape:
    symbol: str
    days: Vector
    opening: Vector
    high: Vector
    close: Vector
    pe: Vector
    pb: Vector
    turnover: Vector
    factor: Vector
    up: Vector
    down: Vector
    eligible: Vector
    tradable: Vector
    low: Vector


def _table(directory: Path, item: ReleasedInstrument, columns: list[str]) -> pa.Table:
    path = _safe_release_artifact(directory, item.artifact_path)
    if path.stat().st_size > 16_000_000 or not 0 < item.row_count <= 20_000:
        raise ValueError("opportunity_artifact_size")
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != item.artifact_checksum:
        raise ValueError("opportunity_checksum_mismatch")
    reader = pq.ParquetFile(pa.BufferReader(payload))
    if reader.metadata.num_rows != item.row_count:
        raise ValueError("opportunity_row_count")
    meta = reader.metadata
    if (
        meta.num_columns > 128
        or meta.num_row_groups > 1024
        or sum(meta.row_group(i).total_byte_size for i in range(meta.num_row_groups)) > 64_000_000
    ):
        raise ValueError("opportunity_artifact_size")
    names = reader.schema_arrow.names
    if any(k not in names for k in columns):
        raise ValueError("opportunity_missing_field")
    if "timestamp" in columns and "available_at" in names:
        columns = [*columns, "available_at"]
    result = reader.read(columns=columns, use_threads=False)
    if "timestamp" in columns and "available_at" in columns:
        visible = _visible(
            result, string=pa.types.is_string(result["available_at"].type), date_key="timestamp"
        )
        if not visible.all():
            raise ValueError("opportunity_bar_unavailable")
    return result


def _column(table: pa.Table, key: str) -> Vector:
    return np.asarray(table[key].to_numpy())


def _dates(table: pa.Table, key: str) -> Vector:
    days = _column(table, key).astype("datetime64[D]")
    if np.isnat(days).any() or not np.all(days[1:] > days[:-1]):
        raise ValueError("opportunity_invalid_session_order")
    return days


def _aligned(
    days: Vector, table: pa.Table, key: str, columns: list[str], allowed: Vector | None = None
) -> list[Vector]:
    source = _dates(table, key)
    index = np.searchsorted(source, days)
    present = (index < len(source)) & (source[index.clip(max=len(source) - 1)] == days)
    if allowed is not None:
        present[present] = allowed[index[present]]
    result = []
    for field in columns:
        out = np.full(len(days), np.nan)
        out[present] = _column(table, field)[index[present]]
        result.append(out)
    return result


def _visible(table: pa.Table, *, string: bool, date_key: str = "trade_date") -> Vector:
    # Frozen metrics store ISO-8601 with offset. Execution evidence uses UTC timestamps.
    stamp = table["available_at"]
    if string:
        stamp = pc.cast(stamp, pa.timestamp("us", tz="UTC"))
    available = np.asarray(stamp.to_numpy()).astype("datetime64[us]")
    if not pa.types.is_timestamp(stamp.type) or not stamp.type.tz:
        raise ValueError("opportunity_timestamp_zone")
    cutoff = _dates(table, date_key) + np.timedelta64(9, "h")
    return np.asarray(available <= cutoff)


def _halt_at_open(event: str) -> bool:
    if event.startswith("R:"):
        return False
    if event.startswith("S:") and len(event) >= 8:
        start = event[2:7]
        if start[:2].isdigit() and start[2] == ":" and start[3:].isdigit():
            return start <= "09:30"
    return True


def eligible_stock(item: ReleasedInstrument) -> bool:
    return (
        not is_benchmark_only_instrument(item)
        and item.market.value == "a_share"
        and item.instrument_type.value == "stock"
        and item.listing_board in MAIN
        and item.execution.lot_size == 100
        and item.ready
    )


def _instrument(release: ResearchDatasetRelease, code: str) -> ReleasedInstrument:
    item = release.instrument(code)
    if item is None or not item.ready:
        raise ValueError(f"opportunity_instrument_missing: {code}")
    return item


@dataclass(frozen=True, slots=True)
class Sample:
    root: Path
    bars: ResearchDatasetRelease
    metrics: ResearchDatasetRelease
    execution: ResearchDatasetRelease
    days: Vector

    @classmethod
    def prepare(cls, root: Path, releases: tuple[ResearchDatasetRelease, ...], end: date) -> Sample:
        if len(releases) != 3 or any(
            r.dataset_kind.value != kind
            or not r.is_usable
            or r.period.value != "1d"
            or r.source != "tushare"
            or r.adjustment != "none"
            or not r.start_date <= end <= r.end_date
            for r, kind in zip(releases, KINDS, strict=True)
        ):
            raise ValueError("opportunity_release_scope")
        bars, metrics, execution = releases
        anchor = _instrument(bars, CLOCK)
        if anchor.instrument_type.value != "index":
            raise ValueError("opportunity_reference_missing")
        calendar = _table(root / bars.release_id, anchor, ["timestamp"])
        days = _dates(calendar, "timestamp")
        days = days[
            (days >= np.datetime64(max(r.start_date for r in releases)))
            & (days <= np.datetime64(end))
        ]
        if len(days) < 21 or days[-1] != np.datetime64(end):
            raise ValueError("opportunity_session_unavailable")
        return cls(root, bars, metrics, execution, days)

    @staticmethod
    def _check_stock(item: ReleasedInstrument) -> None:
        if not eligible_stock(item):
            raise ValueError("opportunity_main_board_only")

    def read(self, code: str, *, auction: Vector | None = None) -> Tape:
        item = _instrument(self.bars, code)
        self._check_stock(item)
        bars = _table(
            self.root / self.bars.release_id,
            item,
            ["timestamp", "open", "close", "high", "volume", "low"],
        )
        metrics = _table(
            self.root / self.metrics.release_id,
            _instrument(self.metrics, code),
            ["trade_date", "available_at", "pe_ttm", "pb", "turnover_rate"],
        )
        execution = _table(
            self.root / self.execution.release_id,
            _instrument(self.execution, code),
            [
                "trade_date",
                "available_at",
                "adj_factor",
                "up_limit",
                "down_limit",
                "suspension_events",
                *(["limit_status"] if auction is not None else []),
            ],
        )
        days = self.days
        op, close, high, volume, low = _aligned(
            days, bars, "timestamp", ["open", "close", "high", "volume", "low"]
        )
        pe, pb, turnover = _aligned(
            days,
            metrics,
            "trade_date",
            ["pe_ttm", "pb", "turnover_rate"],
            _visible(metrics, string=True),
        )
        allowed = _visible(execution, string=False)
        factor, up, down = _aligned(
            days, execution, "trade_date", ["adj_factor", "up_limit", "down_limit"], allowed
        )
        # Suspension/conflict is not proof of a fill. Require a usable quote and both limits.
        suspended = _dates(execution, "trade_date")[
            np.asarray(
                pc.fill_null(pc.list_value_length(execution["suspension_events"]), 0).to_numpy()
            )
            > 0
        ]
        trade = (
            (volume > 0)
            & (op > 0)
            & (close > 0)
            & (high >= close)
            & (high >= op)
            & (up > down)
            & (down > 0)
            & np.isfinite(factor)
            & (factor > 0)
            & ~np.isin(days, suspended)
        )
        if auction is not None:
            # The single-position study distinguishes a resumption from a suspension.
            rows = execution["suspension_events"].to_pylist()
            blocked = np.array(
                [any(not str(e).startswith("R:") for e in (row or ())) for row in rows]
            )
            reported = _column(execution, "limit_status") == "reported"
            dates = _dates(execution, "trade_date")
            bad = dates[blocked | ~reported]
            halted = np.array([any(_halt_at_open(str(e)) for e in (row or ())) for row in rows])
            # Post-check an opening print without using the day's close, high, low or volume.
            auction[:] = (
                (up > down)
                & (down > 0)
                & (op >= down)
                & (op <= up)
                & ~np.isin(days, dates[halted | ~reported])
            )
            trade = (
                (volume > 0)
                & (op > 0)
                & (close > 0)
                & (high >= close)
                & (high >= op)
                & (low > 0)
                & (low <= op)
                & (low <= close)
                & (up > down)
                & (down > 0)
                & (op >= down)
                & (op <= up)
                & np.isfinite(factor)
                & (factor > 0)
                & ~np.isin(days, bad)
            )
        valid = np.zeros(len(days), dtype=bool)
        for name, start, stop in item.name_history:
            if name and not is_st_name(name) and "退" not in name:
                valid[
                    int(days.searchsorted(np.datetime64(start))) : int(
                        days.searchsorted(np.datetime64(stop))
                    )
                    if stop
                    else None
                ] = True
        valid &= days >= np.datetime64(item.list_date or item.start_date)
        valid &= days >= np.datetime64(item.available_at.date())
        if item.delist_date:
            valid &= days < np.datetime64(item.delist_date)
        return Tape(
            code, days, op, high, close, pe, pb, turnover, factor, up, down, valid, trade, low
        )
