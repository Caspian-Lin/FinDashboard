"""D scan binds the mixed corporate publication independently of the three tapes."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_app.opportunity_carry import CarryScan, resolve_carry
from finboard_persistence.models import (
    ResearchDatasetReleaseInstrumentModel,
    ResearchDatasetReleaseModel,
)


@pytest.mark.asyncio
async def test_carry_release_resolution_requires_four_exact_identities(
    db_session: AsyncSession,
) -> None:
    start = date(2015, 1, 5)
    stop = date(2026, 11, 27)
    kinds = ("bars", "daily_metrics", "equity_execution_daily", "corporate_actions")
    ids = ["carry-" + k for k in kinds]
    for i, kind in enumerate(kinds):
        db_session.add(
            ResearchDatasetReleaseModel(
                release_id=ids[i],
                dataset_name=kind,
                version="v1",
                schema_version="v1",
                source="mixed" if i == 3 else "tushare",
                period="1d",
                adjustment="none",
                start_date=start,
                end_date=stop,
                metadata_version="1",
                code_version="test",
                symbol_count=10,
                row_count=10000,
                coverage_pct=1,
                quality_status="warnings",
                capabilities=[],
                quality_report={},
                known_limitations=[],
                storage_uri="test",
                release_checksum=str(i) * 64,
                manifest={"dataset_kind": kind},
                published_at=datetime(2026, 11, 28, tzinfo=UTC),
            )
        )
        await db_session.flush()
        if not i:
            db_session.add(
                ResearchDatasetReleaseInstrumentModel(
                    release_id=ids[0],
                    code="000300.SH",
                    market="stock",
                    instrument_type="index",
                    asset_class="index",
                    start_date=start,
                    end_date=stop,
                    coverage_pct=1,
                    ready=True,
                )
            )
            await db_session.flush()
        if i == 2:
            with pytest.raises(LookupError, match="corporate_release_missing"):
                await resolve_carry(db_session, CarryScan.model_validate({}))
    first = await resolve_carry(db_session, CarryScan.model_validate({}))
    assert first == tuple((key, str(i) * 64) for i, key in enumerate(ids))
    accepted = {"offset": 80, "as_of": stop, "releases": ids}
    assert await resolve_carry(db_session, CarryScan.model_validate(accepted)) == first
    swapped = [ids[0], ids[2], ids[1], ids[3]]
    with pytest.raises(ValueError, match="order"):
        await resolve_carry(db_session, CarryScan.model_validate({**accepted, "releases": swapped}))
    with pytest.raises(LookupError, match="corporate_release_missing"):
        await resolve_carry(
            db_session, CarryScan.model_validate({**accepted, "releases": [*ids[:3], "bad"]})
        )
