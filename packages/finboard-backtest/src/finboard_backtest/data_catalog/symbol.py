"""只读标的复盘、样例与字典,供 REST 和外部 Harness 共用。"""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_backtest.factors.predefined.operators import ts_ema
from finboard_data.datasets import catalog_spec_by_release_kind
from finboard_data.releases import d1_available_at
from finboard_shared.types import Market

from .sample_fields import field_label, field_unit
from .symbol_sources import (
    SHANGHAI,
    ReviewError,
    artifact,
    frozen_decision,
    instant,
    review_sources,
    sample_source,
)

_MAX_BYTES = 16 * 1024 * 1024
_ANNOUNCED = {
    "financial_indicators", "income_statements", "balance_sheets", "cashflow_statements", "dividends",
}
_META = {"source", "available_at", "observed_at"}
type Row = dict[str, Any]


def _cutoff(day: date | None) -> datetime:
    now = datetime.now(SHANGHAI)
    return min(datetime.combine(day, time.max, SHANGHAI), now) if day else now


def _table(source: Row, path: str, digest: str) -> pa.Table:
    root = Path(os.getenv("FINBOARD_DATA_RELEASE_ROOT", "data_releases")).resolve()
    directory = (root / source["release_id"]).resolve()
    file = (directory / path).resolve()
    if (directory.parent != root or directory.name != source["release_id"]
            or not file.is_relative_to(directory) or not file.is_file()):
        raise ReviewError("artifact_missing", "本机缺少发布文件,或路径超出发布目录。", 404)
    with file.open("rb") as stream:
        blob = stream.read(_MAX_BYTES + 1)
    if len(blob) > _MAX_BYTES:
        raise ReviewError("artifact_too_large", "单标的文件超过 16 MiB,无法在线预览。")
    if hashlib.sha256(blob).hexdigest() != digest:
        raise ReviewError("checksum_mismatch", "文件与冻结清单校验和不符,已停止读取。")
    # 从已验证的同一份字节读取,无二次打开窗口。
    reader = pq.ParquetFile(pa.BufferReader(blob))
    meta = reader.metadata
    if (meta.num_rows > 32_768 or meta.num_columns > 128 or meta.num_row_groups > 1024
            or sum(meta.row_group(i).total_byte_size for i in range(meta.num_row_groups)) > 4 * _MAX_BYTES):
        raise ReviewError("artifact_too_large", "解压后超出单标的预览上限。")
    if meta.num_rows != source["row_count"]:
        raise ReviewError("row_count_mismatch", "标的行数与冻结清单不符。")
    spec = catalog_spec_by_release_kind(source["kind"])
    columns = [name for name in reader.schema_arrow.names if name in spec.fields or name in _META]
    return reader.read(columns=columns, use_threads=False)


def _day(value: object) -> date:
    return value.date() if isinstance(value, datetime) else date.fromisoformat(str(value))


def _visible(table: pa.Table, source: Row, at: datetime, *, sample: bool) -> list[Row]:
    kind = source["kind"]
    market = Market(source["market"])
    visible: list[tuple[datetime, Row]] = []
    # 先仅校验逐行时间键。日频估值常有数千行和约 20 列,复盘只应解码最后一个可见截面。
    projection = table
    if kind == "daily_metrics" and not sample:
        projection = table.select(["trade_date", "available_at"])
    for index, row in enumerate(projection.to_pylist()):
        if kind == "bars":
            day = _day(row["timestamp"])
            available = d1_available_at(market, day)
            if "available_at" in row:
                available = max(available, instant(row["available_at"]))
            row["available_at"] = available.astimezone(SHANGHAI)
            row["date"] = day
        else:
            available = instant(row["available_at"])
        if available > at:
            continue
        if kind in _ANNOUNCED and (
            _day(row["announcement_date"]) >= available.astimezone(SHANGHAI).date()
            or _day(row["report_period"]) > at.astimezone(SHANGHAI).date()
        ):
            raise ReviewError("announcement_invalid", "财报可见日必须晚于公告日且报告期不能在未来。")
        if "trade_date" in row and _day(row["trade_date"]) > available.astimezone(SHANGHAI).date():
            raise ReviewError("trade_date_invalid", "指标交易日不能晚于可见日。")
        if kind == "daily_metrics" and not sample:
            row["_index"] = index
        if kind == "industry_memberships":
            day = at.astimezone(SHANGHAI).date()
            if _day(row["effective_from"]) > day:
                continue
            if row.get("effective_to") and _day(row["effective_to"]) > day:
                row["effective_to"] = None
            # 发布时的现行标记不能用于推断过去是否已退出。
            row["is_current"] = None
        visible.append((available, row))
    visible.sort(key=lambda pair: pair[0])
    if kind == "daily_metrics" and not sample and visible:
        latest = max(visible, key=lambda pair: (_day(pair[1]["trade_date"]), pair[0]))
        return list(table.slice(latest[1]["_index"], 1).to_pylist())
    return [r for _, r in visible]


def _scalar(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, str) and len(value) > 256:
        return value[:255] + "…"
    if isinstance(value, (list, dict, bytes)):
        return str(value)[:256]
    return value


def _bars(rows: list[Row], limit: int) -> list[Row]:
    if not rows:
        return []
    if len({row["date"] for row in rows}) != len(rows):
        raise ReviewError("duplicate_bar", "同一交易日有重复日线。")
    prices = np.array([[r[k] for k in ("open", "high", "low", "close")] for r in rows], dtype=float)
    if not np.isfinite(prices).all():
        raise ReviewError("missing_prices", "日线开高低收存在缺失,无法计算 MACD。")
    close = prices[:, 3]
    dif = ts_ema(close, 12) - ts_ema(close, 26)
    dea = ts_ema(dif, 9)
    result: list[Row] = []
    for i in range(max(0, len(rows) - limit), len(rows)):
        point = {k: _scalar(rows[i].get(k)) for k in (
            "date", "available_at", "open", "high", "low", "close", "volume", "amount",
        )}
        point.update(
            dif=round(float(dif[i]), 6), dea=round(float(dea[i]), 6),
            macd=round(float(2 * (dif[i] - dea[i])), 6),
            change=float(close[i] / close[i-1] - 1) if i and close[i-1] else None,
        )
        result.append(point)
    return result


def _read(
    source: Row, reference: tuple[str, str], at: datetime, limit: int, *, sample: bool,
) -> Row:
    try:
        table = _table(source, *reference)
        rows = _visible(table, source, at, sample=sample)
        kind = source["kind"]
        if sample:
            fields = [{
                "key": f.name, "label": field_label(f.name), "type": str(f.type),
                "unit": field_unit(f.name, kind, source["market"], source["instrument_type"]),
            } for f in table.schema]
            if kind == "bars" and "available_at" not in table.column_names:
                fields.append({"key": "available_at", "label": "可见时间(按市场推算)",
                               "type": "datetime", "unit": ""})
            return {
                "fields": fields, "visible_rows": len(rows),
                "rows": [{f["key"]: _scalar(row.get(f["key"])) for f in fields}
                         for row in reversed(rows[-limit:])],
            }
        if kind == "bars":
            return {"bars": _bars(rows, limit), "visible_rows": len(rows)}
        if kind == "financial_indicators":
            # 独立观察按报告期展示最近四期,各期只取当时已可见的最新修订。
            latest: dict[date, Row] = {}
            for row in sorted(rows, key=lambda r: (instant(r["available_at"]), str(r.get("update_flag")) == "1")):
                latest[_day(row["report_period"])] = row
            rows = [latest[period] for period in sorted(latest, reverse=True)[:4]]
        return {kind: [{k: _scalar(v) for k, v in r.items() if k not in {"observed_at", "source"}} for r in rows]}
    except ReviewError:
        raise
    except (OSError, ValueError, TypeError, KeyError, OverflowError, pa.ArrowException) as exc:
        raise ReviewError("artifact_invalid", "无法验证发布字段或可见时间,已停止读取。") from exc


async def dataset_sample(
    session: AsyncSession, release: str, *, symbol: str | None = None, as_of: datetime | None = None,
    limit: int = 3,
) -> Row:
    if not 1 <= limit <= 10 or (as_of and as_of.tzinfo is None):
        raise ReviewError("invalid_sample", "样例行数须为 1-10,截止时刻须含时区。", 422)
    if as_of and as_of > _cutoff(None):
        raise ReviewError("future_cutoff", "样例截止时刻不能晚于当前时间。", 422)
    source = await sample_source(session, release, symbol)
    at = as_of or _cutoff(None)
    reference = await artifact(session, source)
    sample = await asyncio.to_thread(_read, source, reference, at, limit, sample=True)
    params = {"release": release, "symbol": source["symbol"], "as_of": at.isoformat()}
    return {**sample, "source": source, "as_of": at, "url": "/data?" + urlencode(params)}


async def symbol_review(
    session: AsyncSession, symbol: str, *, day: date | None = None, release: str | None = None,
    run: str | None = None, limit: int = 60,
) -> Row:
    if not 1 <= limit <= 250:
        raise ReviewError("invalid_limit", "日线数量须为 1-250。", 422)
    if day and day > _cutoff(None).date():
        raise ReviewError("future_cutoff", "复盘日期不能晚于今天。", 422)
    symbol = symbol.strip().upper()
    decision = await frozen_decision(session, run, day) if run is not None else None
    at = decision.at if decision else _cutoff(day)
    sources, choices = await review_sources(session, symbol, release, decision, day or at.date())
    bars = sources["bars"]
    if not decision and day is None:
        # 旧发布的最后一根 K 线之后披露的财报不能放在这根 K 线旁边。
        at = _cutoff(bars["last_date"])
    params = {"symbol": symbol, "date": (day or at.date()).isoformat(), "release": bars["release_id"]}
    if run:
        params["run"] = run
    result: Row = {
        "symbol": symbol, "as_of": at, "run": run, "sources": sources, "releases": choices,
        "daily_metrics": [], "financial_indicators": [], "warnings": [],
        "url": "/research/symbol?" + urlencode(params),
    }
    for kind, source in sources.items():
        try:
            ref = await artifact(session, source)
            result.update(await asyncio.to_thread(_read, source, ref, at, limit, sample=False))
        except ReviewError as exc:
            if kind == "bars":
                raise
            result["warnings"].append({"kind": kind, "code": exc.code, "message": str(exc)})
    for kind in ("bars", "daily_metrics", "financial_indicators"):
        if kind not in sources:
            result["warnings"].append({"kind": kind, "code": "no_release",
                                       "message": "没有匹配的冻结发布或未覆盖此标的。"})
        elif not result[kind] and not any(w["kind"] == kind for w in result["warnings"]):
            result["warnings"].append({"kind": kind, "code": "not_visible",
                                       "message": "截至此时没有可见记录。"})
    return result
