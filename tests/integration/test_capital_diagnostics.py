"""Only matched archived targets enter the read-only three-tier comparison."""

from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finboard_api.routes.research_diagnostics import call as rest_call
from finboard_app.period_performance import diagnostics_view
from finboard_mcp.tools.diagnostics import call as mcp_call
from finboard_persistence.models import ResearchRunArtifactModel, ResearchRunModel
from tests.unit.test_mcp_tools_reports import _make_app

RUN = "RR-capital-read"
START = "2024-01-02"
END = "2024-01-11"
ARGS = {"run_id": RUN, "start": START, "end": END, "view": "capital"}


def tier(amount: int, feasible: bool = True, *, lot: bool = False) -> dict[str, Any]:
    return {
        "tier": f"{amount}k",
        "capital": str(1000 * amount),
        "feasible": feasible,
        "cash_utilization": 0.87 if feasible else 0,
        "estimated_costs": "90.00" if feasible else "0",
        "unfillable_symbols": [] if feasible else ["600010.SH", "600000.SH"],
        "reasons": [
            "600010.SH 最小交易单位超过目标资金"
            if lot
            else "volume_limit"
            if not feasible
            else "ok"
        ],
        "input_checksum": "d" * 64,
        "ignored": "x" * 100000,
    }


async def add_archive(session: AsyncSession) -> None:
    session.add(
        ResearchRunModel(
            run_id=RUN,
            idempotency_key="capital-read",
            strategy_id="fixture",
            strategy_kind="multi_factor",
            status="completed",
            schema_version="v1",
            manifest_checksum="a" * 64,
            manifest={"large": "m" * 100000},
            requested_by="test",
            result_checksum="b" * 64,
            result={"unneeded": "r" * 100000},
        )
    )
    await session.flush()
    seq = 0

    def add(d: int, day: str | None, stage: str, **payload: Any) -> None:
        nonlocal seq
        seq += 1
        session.add(
            ResearchRunArtifactModel(
                run_id=RUN,
                decision_id=f"D-{d}",
                artifact_id=f"artifact-{seq}",
                stage=stage,
                trace_id=f"t{seq}",
                sequence=seq,
                payload={"business_date": day, **payload},
                checksum=f"{seq:064x}",
            )
        )

    for d in range(1, 13):
        day: str | None = f"2024-01-{d:02d}"
        if d == 11:
            day = None
        add(d, day, "orders", orders=[])
        rows = [tier(100), tier(200), tier(500)]
        if d == 2:
            rows[0] = tier(100, False, lot=True)
        elif d == 3:
            rows[-1] = tier(500, False)
        elif d == 4:
            continue
        elif d == 5:
            rows[1]["input_checksum"] = "different"
        elif d == 6:
            rows[0] = tier(200)
        elif d == 7:
            rows.pop()
        elif d == 8:
            rows[0]["feasible"] = "true"
        elif d == 9:
            rows[1]["cash_utilization"] = "NaN"
        elif d == 10:
            day = "2024-01-11"
        add(d, day, "capital_feasibility", tiers=rows)
    await session.commit()


async def test_capital_window_filters_in_sql_and_excludes_malformed_or_missing_batches(
    db_session: AsyncSession,
) -> None:
    await add_archive(db_session)
    rest = await rest_call(db_session, "interval", ARGS)
    assert db_session.bind is not None
    app = _make_app(async_sessionmaker(db_session.bind, expire_on_commit=False))
    mcp = await mcp_call(app, "interval", ARGS)
    assert mcp.status == "ok", mcp.error
    assert rest == mcp.data
    assert rest["schema_version"] == "capital_review_v1"
    assert rest["provenance"]["result_checksum"] == "b" * 64
    assert rest["decisions"] == 9
    assert rest["assessed"] == 2
    assert rest["missing"] == 1
    assert rest["inconsistent"] == 6
    assert rest["undated_in_run"] == 1
    small, medium, large = rest["tiers"]
    assert [small["feasible"], medium["feasible"], large["feasible"]] == [1, 2, 1]
    assert small["mean_cash_utilization"] == pytest.approx(0.87)
    assert small["mean_estimated_costs"] == 90
    assert small["minimum_lot"] == 1
    assert small["first_blocked"]["day"] == START
    assert small["first_blocked"]["example"] == "600010.SH"
    assert medium["resolved_vs_lowest"] == 1
    assert medium["additional_vs_lowest"] == 0
    assert large["resolved_vs_lowest"] == 1
    assert large["additional_vs_lowest"] == 1
    assert large["minimum_lot"] == 0
    assert large["first_blocked"]["day"] == "2024-01-03"
    assert len(json.dumps(rest)) < 4096
    one_day = await rest_call(db_session, "interval", {**ARGS, "end": START})
    assert one_day["assessed"] == 1
    assert one_day["tiers"][0]["mean_estimated_costs"] is None
    assert one_day["tiers"][0]["mean_cash_utilization"] is None
    unknown = await rest_call(db_session, "interval", {**ARGS, "start": "2024-01-04"})
    assert unknown["assessed"] == 0
    assert unknown["tiers"] == []


async def test_capital_window_requires_completed_identity_and_refuses_wrong_dates(
    db_session: AsyncSession,
) -> None:
    with pytest.raises(LookupError, match="research_run_not_found"):
        await diagnostics_view(db_session, run_id=RUN, start=START, end=END, view="capital")
    await add_archive(db_session)
    await db_session.execute(
        update(ResearchRunModel).where(ResearchRunModel.run_id == RUN).values(status="failed")
    )
    with pytest.raises(ValueError, match="capital_requires_completed_run"):
        await diagnostics_view(db_session, run_id=RUN, start=START, end=END, view="capital")
    with pytest.raises(ValueError, match="invalid_performance_window"):
        await diagnostics_view(db_session, run_id=RUN, start=END, end=START, view="capital")
