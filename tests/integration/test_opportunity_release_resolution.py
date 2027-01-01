"""An unrelated backfill cannot hide a required opportunity release."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from hashlib import sha256

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_app.opportunity_carry import CarryScan, resolve_carry
from finboard_app.opportunity_study import OpportunityRequest, resolve
from finboard_persistence.models import ResearchDatasetReleaseInstrumentModel as Instrument
from finboard_persistence.models import ResearchDatasetReleaseModel as Release

START = date(2015, 1, 5)
END = date(2026, 11, 27)


def header(
    session: AsyncSession,
    key: str,
    kind: str,
    size: int,
    *,
    age: int = 0,
    end: date = END,
    start: date = START,
) -> None:
    session.add(
        Release(
            release_id=key,
            dataset_name=kind,
            version=key,
            schema_version="v1",
            source="tushare",
            period="1d",
            adjustment="none",
            start_date=start,
            end_date=end,
            metadata_version="1",
            code_version="test",
            symbol_count=size,
            row_count=50000,
            coverage_pct=1,
            quality_status="passed",
            capabilities=[],
            quality_report={},
            known_limitations=[],
            storage_uri="test",
            release_checksum=sha256(key.encode()).hexdigest(),
            manifest={"dataset_kind": kind},
            published_at=datetime(2026, 12, 1, tzinfo=UTC) - timedelta(seconds=age),
        )
    )


def include(session: AsyncSession, key: str, code: str, *, ready: bool = True) -> None:
    clock = code == "000300.SH"
    session.add(
        Instrument(
            release_id=key,
            code=code,
            market="a_share",
            instrument_type="index" if clock else "stock",
            asset_class="index" if clock else "stock",
            start_date=START,
            end_date=END,
            coverage_pct=1,
            ready=ready,
        )
    )


@pytest.mark.asyncio
async def test_release_fetch_size_is_not_a_limit_and_pinned_pages_stay_pinned(
    db_session: AsyncSession,
) -> None:
    for i in range(70):
        header(db_session, "recent-" + str(i), "income_statements", 1000, age=i)
    header(db_session, "bars", "bars", 10, age=200)
    header(db_session, "limits", "equity_execution_daily", 10, age=200)
    header(db_session, "broad", "daily_metrics", 10, age=200)
    header(db_session, "actions", "corporate_actions", 10, age=200)
    header(db_session, "small", "daily_metrics", 1)
    header(db_session, "one-action", "corporate_actions", 1)
    header(db_session, "no-clock", "bars", 200)
    await db_session.flush()
    include(db_session, "bars", "000300.SH")
    include(db_session, "no-clock", "000300.SH", ready=False)
    await db_session.flush()
    result = await resolve_carry(db_session, CarryScan.model_validate({}))
    assert [i[0] for i in result] == ["bars", "broad", "limits", "actions"]
    chosen = ("bars", "small", "limits", "one-action")
    explicit = await resolve_carry(db_session, CarryScan(releases=chosen, as_of=END, offset=80))
    assert tuple(i[0] for i in explicit) == chosen
    assert await resolve_carry(db_session, CarryScan.model_validate({})) == result


@pytest.mark.asyncio
async def test_study_prefers_ready_stock_on_the_same_day_without_changing_frozen_ids(
    db_session: AsyncSession,
) -> None:
    header(db_session, "bars", "bars", 150)
    header(db_session, "limits", "equity_execution_daily", 100)
    header(db_session, "other-symbol", "daily_metrics", 50)
    header(db_session, "one-day", "daily_metrics", 500, start=END)
    header(db_session, "ready", "daily_metrics", 2, age=120)
    header(db_session, "older", "daily_metrics", 200, end=END - timedelta(days=1))
    await db_session.flush()
    include(db_session, "bars", "000300.SH")
    include(db_session, "other-symbol", "600000.SH")
    include(db_session, "one-day", "000001.SZ")
    include(db_session, "one-day", "600000.SH")
    include(db_session, "other-symbol", "000001.SZ", ready=False)
    include(db_session, "ready", "000001.SZ")
    include(db_session, "older", "000001.SZ")
    include(db_session, "older", "600000.SH")
    await db_session.flush()
    request = OpportunityRequest.model_validate({"mode": "study", "symbols": ["000001.SZ"]})
    assert (await resolve(db_session, request))[1][0] == "ready"
    assert (await resolve(db_session, request.model_copy(update={"as_of": END})))[1][0] == "ready"
    both = request.model_copy(update={"symbols": ("000001.SZ", "600000.SH")})
    assert (await resolve(db_session, both))[1][0] == "other-symbol"
    frozen = ("bars", "other-symbol", "limits")
    assert (
        tuple(
            r[0] for r in await resolve(db_session, request.model_copy(update={"releases": frozen}))
        )
        == frozen
    )
    with pytest.raises(LookupError, match="opportunity_release_missing"):
        await resolve(
            db_session, request.model_copy(update={"releases": ("bars", "absent", "limits")})
        )
