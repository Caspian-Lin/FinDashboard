"""验证期货构包登记至 DataScope 的路径。"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import delete, update

from finboard_app.release_bundle import import_registered_bundle
from finboard_backtest.data_scope import DataScopeSpec, ScopeResolutionError, resolve_data_scope
from finboard_data.futures_bundle import build_futures_bundle
from finboard_persistence import session_factory
from finboard_persistence.models import TradeCalModel
from tests.futures_bundle_fixtures import (
    DAILY_SOURCE,
    END,
    SAMPLE_DAY,
    START,
    write_futures_fixture,
)

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession


@pytest.mark.asyncio
async def test_futures_bundle_registers_and_scopes_selected_venues(
    _engine: AsyncEngine,  # noqa: PT019
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    contracts, daily, calendar, _ = write_futures_fixture(tmp_path)
    archive = tmp_path / "futures.zip"
    prefix = "test-futures-scope"
    build_futures_bundle(
        archive, contracts_file=contracts, daily_file=daily, calendar_file=calendar,
        release_prefix=prefix, source=DAILY_SOURCE, start=START, end=END,
    )
    staging = tmp_path / "releases"
    await import_registered_bundle(session_factory(_engine), archive, root=staging)
    scope = DataScopeSpec.model_validate({
        "universe": {
            "markets": ["future"],
            "explicit_symbols": ["IF2506.CFFEX", "IF2507.CFFEX", "AU2506.SHFE", "AU2508.SHFE"],
            "filters": {"min_listing_days": 0},
        },
        "decision": {"start": "2025-06-16", "end": "2025-06-20"},
        "warmup_sessions": 2,
        "tail_sessions": 1,
        "bars_adjustment": "none",
        "datasets": {"required": ["bars", "futures_execution_daily"]},
        "release_selection": "locked",
        "locked_release_ids": [f"{prefix}-bars", f"{prefix}-execution"],
    })

    resolved = await resolve_data_scope(db_session, scope)
    assert not resolved.blockers
    assert resolved.window.calendar_markets == ("CFFEX", "SHFE")
    assert resolved.window.warmup_start == date(2025, 6, 12)
    assert resolved.window.valuation_end == date(2025, 6, 23)
    assert set(resolved.execution_symbols) == set(scope.universe.explicit_symbols)
    assert {item.artifact_id for item in resolved.releases} == set(scope.locked_release_ids)
    assert (await resolve_data_scope(db_session, scope)).resolution_id == resolved.resolution_id

    await db_session.execute(
        update(TradeCalModel).where(
            TradeCalModel.exchange == "SHFE", TradeCalModel.cal_date == SAMPLE_DAY,
        ).values(is_open=False)
    )
    drifted = await resolve_data_scope(db_session, scope)
    assert drifted.window == resolved.window
    assert drifted.resolution_id != resolved.resolution_id

    await db_session.execute(
        delete(TradeCalModel).where(TradeCalModel.exchange == "SHFE", TradeCalModel.cal_date == SAMPLE_DAY)
    )
    with pytest.raises(ScopeResolutionError, match="SHFE") as no_day:
        await resolve_data_scope(db_session, scope)
    assert no_day.value.code == "scope_calendar_incomplete"

    await db_session.execute(delete(TradeCalModel).where(TradeCalModel.exchange == "SHFE"))
    with pytest.raises(ScopeResolutionError, match="SHFE") as no_venue:
        await resolve_data_scope(db_session, scope)
    assert no_venue.value.code == "scope_calendar_unavailable"

    benchmark = scope.model_copy(
        update={"universe": scope.universe.model_copy(update={"explicit_symbols": ("IF0.CFFEX",)})}
    )
    with pytest.raises(ScopeResolutionError, match=r"IF0\.CFFEX") as continuous:
        await resolve_data_scope(db_session, benchmark)
    assert continuous.value.code == "scope_futures_monthly_contract_invalid"
