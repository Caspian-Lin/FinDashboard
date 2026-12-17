"""全局数据目录 REST(issue #509)。

只读:数据集列表 / 详情 / 覆盖 / 批次 / 发布头 / 逐标的 / 标的反查 /
引用 / 交易日历。目录不触发同步或发布,所有写操作仍走既有入口。
"""

from __future__ import annotations

import os
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_api.deps import get_db_session
from finboard_api.schemas import BaseSchema
from finboard_backtest.data_catalog import (
    CatalogError,
    CatalogQuery,
    DataCatalogService,
    TopicGap,
    TopicReleaseCoverage,
)
from finboard_backtest.data_catalog import contracts as catalog_contracts
from finboard_backtest.data_catalog.sample_fields import field_label
from finboard_backtest.data_catalog.symbol import dataset_sample, symbol_review
from finboard_backtest.data_catalog.symbol_sources import ReviewError, find_symbols
from finboard_data.datasets import CatalogDataset
from finboard_persistence.catalog_repo import (
    BatchHeader,
    PresenceRow,
    ReleaseHeader,
    ReleaseInstrumentRow,
    ReleaseReferenceRow,
)
from finboard_shared.types import AssetClass

router = APIRouter(prefix="/api/data/catalog", tags=["data-catalog"])


class SymbolChoiceOut(BaseSchema):
    symbol: str
    name: str
    market: str
    instrument_type: str
    release_id: str
    end_date: date


class ReviewReleaseOut(BaseSchema):
    release_id: str
    kind: str
    source: str
    version: str
    adjustment: str
    start_date: date
    end_date: date
    release_checksum: str
    quality_status: str
    published_at: datetime


class ObservationSourceOut(ReviewReleaseOut):
    symbol: str
    name: str
    market: str
    instrument_type: str
    listing_board: str
    first_date: date
    last_date: date
    row_count: int


class ReviewBarOut(BaseSchema):
    date: date
    available_at: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None
    amount: float | None
    change: float | None
    dif: float
    dea: float
    macd: float


class SymbolReviewOut(BaseSchema):
    symbol: str
    as_of: datetime
    run: str | None
    sources: dict[str, ObservationSourceOut]
    releases: list[ReviewReleaseOut]
    visible_rows: int
    bars: list[ReviewBarOut]
    daily_metrics: list[dict[str, Any]]
    financial_indicators: list[dict[str, Any]]
    warnings: list[dict[str, str]]
    url: str


class SampleFieldOut(BaseSchema):
    key: str
    label: str
    type: str
    unit: str


class DatasetSampleOut(BaseSchema):
    as_of: datetime
    source: ObservationSourceOut
    visible_rows: int
    fields: list[SampleFieldOut]
    rows: list[dict[str, Any]]
    url: str


@router.get("/symbols", response_model=list[SymbolChoiceOut])
async def symbols(
    q: str = Query(default="", max_length=64),
    release: str | None = Query(default=None, min_length=1, max_length=128),
    session: AsyncSession = Depends(get_db_session),
) -> list[dict[str, Any]]:
    try:
        return await find_symbols(session, q, release)
    except ReviewError as exc:
        raise HTTPException(exc.status, detail=f"{exc.code}: {exc}") from exc


@router.get("/symbol", response_model=SymbolReviewOut)
async def review_symbol(
    symbol: str = Query(min_length=1, max_length=64),
    day: date | None = Query(default=None, alias="date"),
    release: str | None = Query(default=None, min_length=1, max_length=128),
    run: str | None = Query(default=None, min_length=1, max_length=96),
    limit: int = Query(default=60, ge=1, le=250),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    try:
        return await symbol_review(session, symbol, day=day, release=release, run=run, limit=limit)
    except ReviewError as exc:
        raise HTTPException(exc.status, detail=f"{exc.code}: {exc}") from exc


@router.get("/sample", response_model=DatasetSampleOut)
async def preview_sample(
    release: str = Query(min_length=1, max_length=128),
    symbol: str | None = Query(default=None, min_length=1, max_length=64),
    as_of: datetime | None = Query(default=None),
    limit: int = Query(default=3, ge=1, le=10),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    try:
        return await dataset_sample(session, release, symbol=symbol, as_of=as_of, limit=limit)
    except ReviewError as exc:
        raise HTTPException(exc.status, detail=f"{exc.code}: {exc}") from exc


# ------------------------------------------------------------------ 响应模型
class CatalogReleaseOut(BaseSchema):
    release_id: str
    dataset_name: str
    source: str
    version: str
    dataset_kind: str
    schema_version: str
    start_date: date
    end_date: date
    adjustment: str
    symbol_count: int
    row_count: int
    coverage_pct: float
    quality_status: str
    published_at: datetime
    release_checksum: str
    storage_uri: str
    capabilities: list[dict[str, Any]]


class CatalogBatchOut(BaseSchema):
    id: int
    dataset: str
    source: str
    dataset_version: str
    status: str
    quality_status: str | None
    expected_rows: int | None
    received_rows: int
    accepted_rows: int
    rejected_rows: int
    parameters: dict[str, Any]
    error_summary: str | None
    started_at: datetime
    completed_at: datetime | None
    published_at: datetime | None


class CatalogEntryOut(BaseSchema):
    key: str
    title: str
    title_en: str
    storage: str
    publishable: bool
    source: str | None
    status: str
    release: CatalogReleaseOut | None
    batch: CatalogBatchOut | None
    coverage_pct: float | None
    symbol_count: int | None
    row_count: int | None
    denominator: str
    local_start: date | None
    local_end: date | None
    updated_at: datetime | None
    cache_files: int
    cache_bytes: int
    warnings: list[str]


class CatalogPageOut(BaseSchema):
    items: list[CatalogEntryOut]
    total: int
    limit: int
    offset: int
    generated_at: datetime


class DatasetDetailOut(BaseSchema):
    entry: CatalogEntryOut
    fields: list[str]
    field_labels: dict[str, str]
    unit_notes: list[str]
    pit_rule: str
    calendar_market: str
    adjustment: str | None
    publishable: bool
    releases: list[CatalogReleaseOut]
    batches: list[CatalogBatchOut]
    failures: list[CatalogBatchOut]


class InstrumentCoverageOut(BaseSchema):
    code: str
    name: str
    market: str
    instrument_type: str
    asset_class: str
    exchange: str | None
    listing_board: str
    start_date: date
    end_date: date
    row_count: int
    expected_sessions: int
    missing_sessions: int
    suspended_sessions: int
    anomaly_count: int
    duplicate_count: int
    coverage_pct: float
    ready: bool
    issues: list[str]
    list_date: date | None
    delist_date: date | None
    status: str


class CoverageOut(BaseSchema):
    dataset: str
    denominator: str
    release: CatalogReleaseOut | None
    batch: CatalogBatchOut | None
    coverage_pct: float | None
    expected_sessions: int
    missing_sessions: int
    symbols_with_gaps: int
    missing_preview: list[InstrumentCoverageOut]
    warnings: list[str]
    report_period_coverage: catalog_contracts.ReportPeriodCoverage | None = None


class InstrumentPageOut(BaseSchema):
    release_id: str
    items: list[InstrumentCoverageOut]
    total: int
    limit: int
    offset: int


class PresenceItemOut(BaseSchema):
    release_id: str
    dataset_kind: str
    version: str
    quality_status: str
    published_at: datetime
    start_date: date
    end_date: date
    coverage_pct: float
    ready: bool


class PresencePageOut(BaseSchema):
    code: str
    items: list[PresenceItemOut]
    total: int
    limit: int
    offset: int
    warnings: list[str]


class ReferenceOut(BaseSchema):
    kind: str
    ref_id: str
    status: str
    created_at: datetime | None
    deep_link: str | None


class ReferencePageOut(BaseSchema):
    release_id: str
    items: list[ReferenceOut]


class TopicReleaseOut(BaseSchema):
    """课题引用的一份发布 + 该发布的目录覆盖口径(#512)。"""

    release_id: str
    dataset: str
    dataset_name: str
    source: str
    version: str
    start_date: date
    end_date: date
    published_at: datetime
    quality_status: str
    coverage_pct: float | None
    expected_sessions: int
    missing_sessions: int
    symbols_with_gaps: int
    denominator: str
    warnings: list[str]


class TopicCoverageSummaryOut(BaseSchema):
    release_count: int
    dataset_count: int
    min_coverage_pct: float | None
    missing_sessions: int
    symbols_with_gaps: int
    denominators: list[str]
    resolved_by: str
    warnings: list[str]


class TopicGapOut(BaseSchema):
    release_id: str
    dataset: str
    reason: str
    message: str
    coverage_pct: float | None
    missing_sessions: int
    symbols_with_gaps: int


class TopicCoverageOut(BaseSchema):
    """课题数据视图:显式 data_scope 优先、refs 推导回退(#512/#514)。"""

    topic_id: str
    releases: list[TopicReleaseOut]
    coverage: TopicCoverageSummaryOut
    gaps: list[TopicGapOut]
    last_sync: datetime | None
    next_step: str


class CalendarOut(BaseSchema):
    market: str
    start: date
    end: date
    days: list[date]
    source: str


# ------------------------------------------------------------------ 服务
def _service(session: AsyncSession) -> DataCatalogService:
    return DataCatalogService(
        session,
        cache_dir=Path(os.getenv("FINBOARD_DATA_CACHE_DIR", "data_cache")),
        release_root=Path(
            os.getenv("FINBOARD_DATA_RELEASE_ROOT", "data_releases")
        ),
    )


def _release_out(header: ReleaseHeader) -> CatalogReleaseOut:
    return CatalogReleaseOut(
        release_id=header.release_id,
        dataset_name=header.dataset_name,
        source=header.source,
        version=header.version,
        dataset_kind=header.dataset_kind.value,
        schema_version=header.schema_version,
        start_date=header.start_date,
        end_date=header.end_date,
        adjustment=header.adjustment,
        symbol_count=header.symbol_count,
        row_count=header.row_count,
        coverage_pct=float(header.coverage_pct),
        quality_status=header.quality_status,
        published_at=header.published_at,
        release_checksum=header.release_checksum,
        storage_uri=header.storage_uri,
        capabilities=[dict(item) for item in header.capabilities],
    )


def _batch_out(batch: BatchHeader) -> CatalogBatchOut:
    return CatalogBatchOut(
        id=batch.id,
        dataset=batch.dataset,
        source=batch.source,
        dataset_version=batch.dataset_version,
        status=batch.status,
        quality_status=batch.quality_status,
        expected_rows=batch.expected_rows,
        received_rows=batch.received_rows,
        accepted_rows=batch.accepted_rows,
        rejected_rows=batch.rejected_rows,
        parameters=dict(batch.parameters),
        error_summary=batch.error_summary,
        started_at=batch.started_at,
        completed_at=batch.completed_at,
        published_at=batch.published_at,
    )


def _entry_out(entry: catalog_contracts.CatalogEntry) -> CatalogEntryOut:
    return CatalogEntryOut(
        key=entry.key.value,
        title=entry.title,
        title_en=entry.title_en,
        storage=entry.storage.value,
        publishable=entry.publishable,
        source=entry.source,
        status=entry.status,
        release=_release_out(entry.release) if entry.release else None,
        batch=_batch_out(entry.batch) if entry.batch else None,
        coverage_pct=(
            float(entry.coverage_pct) if entry.coverage_pct is not None else None
        ),
        symbol_count=entry.symbol_count,
        row_count=entry.row_count,
        denominator=entry.denominator,
        local_start=entry.local_start,
        local_end=entry.local_end,
        updated_at=entry.updated_at,
        cache_files=entry.cache_files,
        cache_bytes=entry.cache_bytes,
        warnings=list(entry.warnings),
    )


def _instrument_out(row: ReleaseInstrumentRow) -> InstrumentCoverageOut:
    return InstrumentCoverageOut(
        code=row.code,
        name=row.name,
        market=row.market,
        instrument_type=row.instrument_type,
        asset_class=row.asset_class,
        exchange=row.exchange,
        listing_board=row.listing_board,
        start_date=row.start_date,
        end_date=row.end_date,
        row_count=row.row_count,
        expected_sessions=row.expected_sessions,
        missing_sessions=row.missing_sessions,
        suspended_sessions=row.suspended_sessions,
        anomaly_count=row.anomaly_count,
        duplicate_count=row.duplicate_count,
        coverage_pct=float(row.coverage_pct),
        ready=row.ready,
        issues=list(row.issues),
        list_date=row.list_date,
        delist_date=row.delist_date,
        status=row.status,
    )


def _presence_out(row: PresenceRow) -> PresenceItemOut:
    return PresenceItemOut(
        release_id=row.release_id,
        dataset_kind=row.dataset_kind.value,
        version=row.version,
        quality_status=row.quality_status,
        published_at=row.published_at,
        start_date=row.start_date,
        end_date=row.end_date,
        coverage_pct=float(row.coverage_pct),
        ready=row.ready,
    )


def _raise_catalog(exc: CatalogError) -> None:
    status_code = 404 if exc.code in ("release_not_found", "topic_not_found") else 409
    raise HTTPException(status_code=status_code, detail=f"{exc.code}: {exc.message}")


# ------------------------------------------------------------------ 路由
@router.get("", response_model=CatalogPageOut)
async def list_catalog(
    dataset: CatalogDataset | None = Query(default=None),
    status: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=128),
    source: str | None = Query(default=None, max_length=32),
    asset_class: AssetClass | None = Query(default=None),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db_session),
) -> CatalogPageOut:
    service = _service(session)
    items, total = await service.list_entries(
        CatalogQuery(
            dataset=dataset,
            status=status,
            q=q,
            source=source,
            asset_class=asset_class,
            start=start,
            end=end,
            limit=limit,
            offset=offset,
        )
    )
    return CatalogPageOut(
        items=[_entry_out(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
        generated_at=datetime.now(UTC),
    )


@router.get("/datasets/{dataset}", response_model=DatasetDetailOut)
async def get_dataset(
    dataset: CatalogDataset,
    session: AsyncSession = Depends(get_db_session),
) -> DatasetDetailOut:
    detail = await _service(session).get_dataset(dataset)
    return DatasetDetailOut(
        entry=_entry_out(detail.entry),
        fields=list(detail.spec.fields),
        field_labels={key: field_label(key) for key in detail.spec.fields},
        unit_notes=list(detail.spec.unit_notes),
        pit_rule=detail.spec.pit_rule,
        calendar_market=detail.spec.calendar_market,
        adjustment=detail.adjustment,
        publishable=detail.spec.publishable,
        releases=[_release_out(item) for item in detail.releases],
        batches=[_batch_out(item) for item in detail.batches],
        failures=[_batch_out(item) for item in detail.failures],
    )


@router.get("/datasets/{dataset}/coverage", response_model=CoverageOut)
async def get_coverage(
    dataset: CatalogDataset,
    release_id: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    session: AsyncSession = Depends(get_db_session),
) -> CoverageOut:
    try:
        report = await _service(session).get_coverage(dataset, release_id=release_id, limit=limit)
    except CatalogError as exc:
        raise HTTPException(422, detail=f"{exc.code}: {exc.message}") from exc
    return CoverageOut(
        dataset=report.dataset.value,
        denominator=report.denominator,
        release=_release_out(report.release) if report.release else None,
        batch=_batch_out(report.batch) if report.batch else None,
        coverage_pct=(
            float(report.coverage_pct) if report.coverage_pct is not None else None
        ),
        expected_sessions=report.expected_sessions,
        missing_sessions=report.missing_sessions,
        symbols_with_gaps=report.symbols_with_gaps,
        missing_preview=[
            _instrument_out(item) for item in report.missing_preview
        ],
        warnings=list(report.warnings),
        report_period_coverage=report.report_period_coverage,
    )


@router.get("/datasets/{dataset}/batches", response_model=list[CatalogBatchOut])
async def list_batches(
    dataset: CatalogDataset,
    status: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db_session),
) -> list[CatalogBatchOut]:
    rows, _ = await _service(session).list_batches(
        dataset, status=status, limit=limit, offset=offset
    )
    return [_batch_out(item) for item in rows]


@router.get("/releases/{release_id}", response_model=CatalogReleaseOut)
async def get_release(
    release_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> CatalogReleaseOut:
    header = await _service(session).release_header(release_id)
    if header is None:
        raise HTTPException(status_code=404, detail=f"未找到研究数据发布: {release_id}")
    return _release_out(header)


@router.get(
    "/releases/{release_id}/instruments",
    response_model=InstrumentPageOut,
)
async def list_release_instruments(
    release_id: str,
    ready: bool | None = Query(default=None),
    missing_only: bool = Query(default=False),
    market: str | None = Query(default=None),
    instrument_type: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db_session),
) -> InstrumentPageOut:
    try:
        page = await _service(session).list_release_instruments(
            release_id,
            ready=ready,
            missing_only=missing_only,
            market=market,
            instrument_type=instrument_type,
            q=q,
            limit=limit,
            offset=offset,
        )
    except CatalogError as exc:
        _raise_catalog(exc)
    return InstrumentPageOut(
        release_id=page.release_id,
        items=[_instrument_out(item) for item in page.items],
        total=page.total,
        limit=limit,
        offset=offset,
    )


@router.get("/releases/{release_id}/references", response_model=ReferencePageOut)
async def list_release_references(
    release_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_db_session),
) -> ReferencePageOut:
    try:
        page = await _service(session).list_release_references(
            release_id, limit=limit
        )
    except CatalogError as exc:
        _raise_catalog(exc)
    items = [
        _reference_out(item, page.deep_links.get(f"{item.kind}:{item.ref_id}"))
        for item in page.items
    ]
    return ReferencePageOut(release_id=release_id, items=items)


@router.get("/instruments/{code}", response_model=PresencePageOut)
async def find_instrument(
    code: str,
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db_session),
) -> PresencePageOut:
    page = await _service(session).find_instrument_presence(
        code, start=start, end=end, limit=limit, offset=offset
    )
    return PresencePageOut(
        code=page.code,
        items=[_presence_out(item) for item in page.items],
        total=page.total,
        limit=limit,
        offset=offset,
        warnings=list(page.warnings),
    )


@router.get("/topics/{topic_id}/coverage", response_model=TopicCoverageOut)
async def get_topic_coverage(
    topic_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> TopicCoverageOut:
    """课题数据视图(issue #512):引用解析 → 复用 #509 覆盖口径。

    只读;显式 ``data_scope`` 优先,轮次 ``source_refs`` 推导回退
    (#514 落地前后端契约不变)。课题不存在 → 404。
    """
    try:
        report = await _service(session).topic_coverage(topic_id)
    except CatalogError as exc:
        _raise_catalog(exc)
    return TopicCoverageOut(
        topic_id=report.topic_id,
        releases=[_topic_release_out(item) for item in report.releases],
        coverage=TopicCoverageSummaryOut(
            release_count=report.coverage.release_count,
            dataset_count=report.coverage.dataset_count,
            min_coverage_pct=(
                float(report.coverage.min_coverage_pct)
                if report.coverage.min_coverage_pct is not None
                else None
            ),
            missing_sessions=report.coverage.missing_sessions,
            symbols_with_gaps=report.coverage.symbols_with_gaps,
            denominators=list(report.coverage.denominators),
            resolved_by=report.coverage.resolved_by,
            warnings=list(report.coverage.warnings),
        ),
        gaps=[_topic_gap_out(item) for item in report.gaps],
        last_sync=report.last_sync,
        next_step=report.next_step,
    )


@router.get("/calendar", response_model=CalendarOut)
async def get_calendar(
    market: str = Query(default="SSE"),
    start: date = Query(...),
    end: date = Query(...),
    session: AsyncSession = Depends(get_db_session),
) -> CalendarOut:
    view = await _service(session).get_calendar(market, start, end)
    return CalendarOut(
        market=view.market,
        start=view.start,
        end=view.end,
        days=list(view.days),
        source=view.source,
    )


def _reference_out(
    item: ReleaseReferenceRow, deep_link: str | None
) -> ReferenceOut:
    return ReferenceOut(
        kind=item.kind,
        ref_id=item.ref_id,
        status=item.status,
        created_at=item.created_at,
        deep_link=deep_link,
    )


def _topic_release_out(item: TopicReleaseCoverage) -> TopicReleaseOut:
    return TopicReleaseOut(
        release_id=item.release.release_id,
        dataset=item.dataset.value,
        dataset_name=item.release.dataset_name,
        source=item.release.source,
        version=item.release.version,
        start_date=item.release.start_date,
        end_date=item.release.end_date,
        published_at=item.release.published_at,
        quality_status=item.release.quality_status,
        coverage_pct=(
            float(item.coverage.coverage_pct)
            if item.coverage.coverage_pct is not None
            else None
        ),
        expected_sessions=item.coverage.expected_sessions,
        missing_sessions=item.coverage.missing_sessions,
        symbols_with_gaps=item.coverage.symbols_with_gaps,
        denominator=item.coverage.denominator,
        warnings=list(item.coverage.warnings),
    )


def _topic_gap_out(item: TopicGap) -> TopicGapOut:
    return TopicGapOut(
        release_id=item.release_id,
        dataset=item.dataset,
        reason=item.reason,
        message=item.message,
        coverage_pct=(
            float(item.coverage_pct) if item.coverage_pct is not None else None
        ),
        missing_sessions=item.missing_sessions,
        symbols_with_gaps=item.symbols_with_gaps,
    )


__all__ = ["router"]
