"""标的复盘的有界发布投影。只读已冻结引用,不解析全市场 manifest。"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_persistence.catalog_repo import CatalogRepository

SHANGHAI = ZoneInfo("Asia/Shanghai")
_MAX_RELEASES = 128


class ReviewError(ValueError):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def instant(value: object) -> datetime:
    result = datetime.fromisoformat(str(value))
    if result.tzinfo is None:
        raise ValueError("missing time zone")
    return result


@dataclass(frozen=True, slots=True)
class Decision:
    at: datetime
    refs: dict[str, tuple[str, str]]


async def frozen_decision(session: AsyncSession, run: str, day: date | None) -> Decision:
    if not day or not run.strip() or len(run) > 96:
        raise ReviewError("decision_required", "请指定运行及决策日期。", 422)
    refs = (await session.execute(text("""
        SELECT manifest->'dataset_releases' FROM research_runs WHERE run_id = :run
    """), {"run": run})).scalar_one_or_none()
    if not isinstance(refs, list) or not refs or len(refs) > _MAX_RELEASES:
        raise ReviewError("run_inputs_missing", "找不到运行或冻结的发布引用。", 404)
    decisions = (await session.execute(text("""
        SELECT payload->>'decision_at' FROM research_run_artifacts
         WHERE run_id = :run AND stage = 'universe'
           AND payload->>'business_date' = :day LIMIT 2
    """), {"run": run, "day": day.isoformat()})).scalars().all()
    if len(decisions) != 1:
        raise ReviewError("decision_ambiguous", "该日期没有唯一的决策时点,请从运行复盘进入。")
    try:
        at = instant(decisions[0])
        frozen = {str(r["artifact_id"]): (str(r["version"]), str(r["checksum"])) for r in refs}
        if len(frozen) != len(refs):
            raise ValueError("repeated release")
    except (ValueError, KeyError, TypeError) as exc:
        raise ReviewError("run_inputs_invalid", "决策时点或冻结发布引用不完整。") from exc
    return Decision(at, frozen)


# 仅缓存不可变发布的类型和单标的文件引用。价格与指标逐次验签,磁盘更改不会命中缓存。
_KINDS: OrderedDict[tuple[str, str], str] = OrderedDict()
_FILES: OrderedDict[tuple[str, str, str], tuple[str, str, str]] = OrderedDict()


async def _headers(
    session: AsyncSession, *, ids: list[str] | None = None, symbol: str | None = None,
) -> list[dict[str, Any]]:
    rows = (await session.execute(text("""
        SELECT r.release_id, r.source, r.version, r.adjustment, r.start_date, r.end_date,
               r.release_checksum, r.quality_status, r.published_at
        FROM research_dataset_releases r
        WHERE r.period = '1d' AND r.quality_status IN ('passed', 'warnings')
          AND (:all_ids OR r.release_id = ANY(CAST(:ids AS varchar[])))
          AND (:all_codes OR EXISTS (
              SELECT 1 FROM research_dataset_release_instruments i
              WHERE i.release_id = r.release_id AND i.code = :symbol
                AND i.ready AND i.row_count > 0))
        ORDER BY r.end_date DESC, r.published_at DESC, r.release_id
        LIMIT :cap
    """), {"all_ids": ids is None, "ids": ids or [], "all_codes": symbol is None,
           "symbol": symbol or "", "cap": _MAX_RELEASES})).mappings().all()
    keys = [(row["release_id"], row["release_checksum"]) for row in rows]
    kinds = {key: _KINDS[key] for key in keys if key in _KINDS}
    missing = [key[0] for key in keys if key not in kinds]
    if missing:
        for release_id, digest, kind in await session.execute(text("""
            SELECT release_id, release_checksum, COALESCE(manifest->>'dataset_kind', 'bars')
            FROM research_dataset_releases WHERE release_id = ANY(CAST(:ids AS varchar[]))
        """), {"ids": missing}):
            kinds[release_id, digest] = _KINDS[release_id, digest] = kind
        while len(_KINDS) > 512:
            _KINDS.popitem(last=False)
    return [{**row, "kind": kinds[key]} for row, key in zip(rows, keys, strict=True) if key in kinds]


async def find_symbols(
    session: AsyncSession, q: str, release: str | None = None,
) -> list[dict[str, Any]]:
    if len(q) > 64 or (release is not None and not 1 <= len(release) <= 128):
        raise ReviewError("invalid_search", "搜索词或发布标识不合法。", 422)
    heads = await _headers(session, ids=[release] if release else None)
    ids = [h["release_id"] for h in heads if h["kind"] == "bars"]
    if not ids:
        return []
    if not await CatalogRepository(session).ensure_instruments(ids[0]):
        raise ReviewError("index_unavailable", "发布逐标的索引不可用。")
    # 避免每输入一个字符就反复解析整份发布,且同一代码只展示一行。
    needle = q.strip().upper()
    matches = await session.execute(text("""
        WITH choices AS (
           SELECT DISTINCT ON (i.code) i.code AS symbol, i.name, i.market, i.instrument_type,
                  i.release_id, i.end_date
           FROM research_dataset_release_instruments i
           WHERE i.release_id = ANY(CAST(:ids AS varchar[])) AND i.ready AND i.row_count > 0
             AND (strpos(upper(i.code), :q) > 0 OR strpos(upper(i.name), :q) > 0)
           ORDER BY i.code, i.end_date DESC, array_position(CAST(:ids AS varchar[]), i.release_id)
        )
        SELECT * FROM choices
        ORDER BY (symbol = :q OR name = :q) DESC, (instrument_type = 'stock') DESC,
                 (strpos(symbol, :q) = 1) DESC, symbol LIMIT 12
    """), {"ids": ids, "q": needle})
    return [dict(row) for row in matches.mappings()]


async def _instrument(
    session: AsyncSession, release_id: str, symbol: str | None,
) -> dict[str, Any] | None:
    row = (await session.execute(text("""
        SELECT code AS symbol, name, market, instrument_type, listing_board, row_count,
               start_date AS first_date, end_date AS last_date
        FROM research_dataset_release_instruments
        WHERE release_id = :rid AND (:any_symbol OR code = :symbol) AND ready AND row_count > 0
        ORDER BY code LIMIT 1
    """), {"rid": release_id, "any_symbol": symbol is None, "symbol": symbol or ""})).mappings().first()
    return dict(row) if row else None


async def sample_source(
    session: AsyncSession, release: str, symbol: str | None,
) -> dict[str, Any]:
    if not 1 <= len(release) <= 128 or (symbol is not None and not 1 <= len(symbol) <= 64):
        raise ReviewError("invalid_sample", "请指定有效发布和标的。", 422)
    headers = await _headers(session, ids=[release])
    if not headers:
        raise ReviewError("release_unavailable", "找不到可读的日频冻结发布。", 404)
    if not await CatalogRepository(session).ensure_instruments(release):
        raise ReviewError("index_unavailable", "发布逐标的索引不可用。")
    instrument = await _instrument(session, release, symbol.strip().upper() if symbol else None)
    if not instrument:
        raise ReviewError("symbol_missing", "该发布没有此标的的可读数据。", 404)
    return {**headers[0], **instrument}


async def review_sources(
    session: AsyncSession, symbol: str, release: str | None, decision: Decision | None, day: date,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    if not 1 <= len(symbol) <= 64 or (release is not None and not 1 <= len(release) <= 128):
        raise ReviewError("invalid_symbol", "请指定有效代码和发布。", 422)
    if decision:
        if release and release not in decision.refs:
            raise ReviewError("run_release_conflict", "指定的发布不属于该运行。")
        headers = await _headers(session, ids=list(decision.refs))
        facts = {h["release_id"]: (h["version"], h["release_checksum"]) for h in headers}
        if facts != decision.refs:
            raise ReviewError("run_release_drift", "运行冻结的发布缺失或校验和不一致。")
        for head in headers:
            if (head["kind"] in {"bars", "daily_metrics", "financial_indicators"}
                    and not await CatalogRepository(session).ensure_instruments(head["release_id"])):
                raise ReviewError("index_unavailable", "运行冻结发布的逐标的索引不可用。")
    else:
        if release and not await CatalogRepository(session).ensure_instruments(release):
            raise ReviewError("release_unavailable", "未找到日线发布或索引不可用。", 404)
        headers = await _headers(session, symbol=symbol)
        if not release and not any(h["kind"] == "bars" for h in headers):
            # 老版本首次从外部深链直达时可能还没有任何派生索引。最多检查三份最新发布。
            seen: set[str] = set()
            for head in await _headers(session):
                kind = head["kind"]
                if kind in {"bars", "daily_metrics", "financial_indicators"} and kind not in seen:
                    await CatalogRepository(session).ensure_instruments(head["release_id"])
                    seen.add(kind)
            headers = await _headers(session, symbol=symbol)
        if release and not any(h["release_id"] == release for h in headers):
            headers += await _headers(session, ids=[release], symbol=symbol)
    # 优先覆盖目标日期的发布,最近可用日其次。相同末日优先未复权。
    headers.sort(key=lambda h: (
        h["start_date"] > day, h["end_date"] < day, -h["end_date"].toordinal(),
        h["adjustment"] != "none",
    ))
    bars = [h for h in headers if h["kind"] == "bars"]
    eligible = [h for h in bars if not release or h["release_id"] == release]
    if not eligible or (decision and len(bars) != 1):
        raise ReviewError("bars_missing", "未找到唯一可用日线,请检查代码、发布或运行。", 404)
    main = eligible[0]
    instrument = await _instrument(session, main["release_id"], symbol)
    if not instrument:
        raise ReviewError("symbol_missing", "指定日线发布没有此标的。", 404)
    sources = {"bars": {**main, **instrument}}
    for kind in ("daily_metrics", "financial_indicators"):
        candidates = [h for h in headers if h["kind"] == kind and h["source"] == main["source"]]
        if decision and len(candidates) > 1:
            raise ReviewError("ambiguous_release", f"运行内有多份 {kind},无法确定口径。")
        if not candidates:
            continue
        header = candidates[0]
        item = await _instrument(session, header["release_id"], symbol)
        if item and (item["market"], item["instrument_type"]) == (
            instrument["market"], instrument["instrument_type"],
        ):
            sources[kind] = {**header, **item}
    return sources, bars[:20]


async def artifact(
    session: AsyncSession, source: dict[str, Any],
) -> tuple[str, str]:
    key = (source["release_id"], source["release_checksum"], source["symbol"])
    if key not in _FILES:
        rows = (await session.execute(text("""
            SELECT e->>'artifact_path', e->>'artifact_checksum', e->>'market'
            FROM research_dataset_releases r
            CROSS JOIN LATERAL json_array_elements(r.manifest->'instruments') e
            WHERE r.release_id = :rid AND r.release_checksum = :digest AND e->>'code' = :code
            LIMIT 2
        """), {"rid": key[0], "digest": key[1], "code": key[2]})).all()
        if len(rows) != 1 or not all(rows[0]):
            raise ReviewError("invalid_artifact", "发布没有唯一、完整的文件引用。")
        _FILES[key] = (rows[0][0], rows[0][1], rows[0][2])
        if len(_FILES) > 1024:
            _FILES.popitem(last=False)
    path, digest, market = _FILES[key]
    if source["market"] != market:
        raise ReviewError("market_mismatch", "标的市场与冻结清单不一致。")
    return path, digest
