"""SQL投影、单决策护栏及确定性区间报告。"""

from unittest.mock import patch

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker

from finboard_app.research_diagnostics import compare_runs, decision_projection, interval_report
from finboard_persistence.models import ResearchRunArtifactModel, ResearchRunModel
from tests.integration.test_research_workspace_500 import add_evidence


async def test_page_filters_large_payload_and_reports_total(db_session):
    await add_evidence(db_session)
    page = await decision_projection(db_session, run_id="RR-bounded-explain", stage="features",
                                     fields=["symbol", "value"], limit=2)
    assert page["total"] == 1001
    assert page["next_offset"] == 2
    selected = await decision_projection(db_session, run_id="RR-bounded-explain", stage="features", symbol="A")
    assert selected["total"] == 1
    assert "ignored_large" not in str(selected)
    assert selected["items"][0]["trace_id"] == "trace-features"


async def test_single_decision_guard_before_materializing_rows(db_session):
    await add_evidence(db_session)
    with patch("finboard_app.research_diagnostics.MAX_BYTES", 1):
        statements = []
        engine = db_session.bind.sync_engine
        def capture(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)
        event.listen(engine, "before_cursor_execute", capture)
        try:
            with pytest.raises(ValueError, match="payload_too_large"):
                await decision_projection(db_session, run_id="RR-bounded-explain", stage="features",
                    decision_id="RR-bounded-explain:D:00000001", fields=["value"], limit=1)
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        assert not any(s.lstrip().startswith("SELECT a.decision_id") for s in statements)


async def test_raw_open_order_evidence_is_available_in_bounded_projection(db_session):
    await add_evidence(db_session)
    page = await decision_projection(
        db_session, run_id="RR-bounded-explain", decision_id="RR-bounded-explain:D:00000001",
        stage="orders", symbol="A", fields=["instruction_id", "raw_open"], limit=1,
    )
    assert page["total"] == 1
    assert page["items"][0]["item"] == {
        "instruction_id": "instruction-A",
        "raw_open": {"cash_at_submission": "300000", "reference_price": "10",
                     "parent_order_id": "primary-A", "expired_quantity": "100"},
    }


async def test_comparison_reports_unknown_values_and_normalizes_capital_alias(db_session):
    run_ids = ["RR-compare-base", "RR-compare-other"]
    with pytest.raises(ValueError, match=r"unknown comparison dimension: 'cash'.*datasets.*capital"):
        await compare_runs(db_session, run_ids=run_ids, allowed_differences=["cash"])
    for run_id, capital in zip(run_ids, ("300000", "500000"), strict=True):
        db_session.add(ResearchRunModel(
            run_id=run_id, idempotency_key=run_id, strategy_id="compare",
            strategy_kind="multi_factor", status="completed", schema_version="v2",
            manifest_checksum="a" * 64, requested_by="test",
            manifest={"strategy_spec": {}, "initial_capital": capital},
        ))
    await db_session.commit()
    with patch("finboard_app.research_diagnostics.explain", return_value={
        "gaps": [], "effective_policies": {"portfolio_constraints": {}},
    }):
        result = await compare_runs(db_session, run_ids=run_ids, allowed_differences=["initial_capital", "capital"])
    assert result["allowed_differences"] == ["capital"]
    assert result["comparisons"][0]["changed_dimensions"] == ["capital"]
    assert result["comparisons"][0]["status"] == "controlled_difference"


async def test_year_and_fill_boundary_report(db_session):
    run = ResearchRunModel(run_id="RR-period", idempotency_key="period", strategy_id="fixture",
        strategy_kind="multi_factor", status="completed", schema_version="v2", manifest_checksum="a"*64,
        manifest={"initial_capital": "100000"}, requested_by="test",
        result={"equity_curve": [{"trade_date": "2024-12-31", "equity": "100000"},
                                 {"trade_date": "2025-01-02", "equity": "110000"}]})
    db_session.add(run)
    await db_session.flush()
    db_session.add(ResearchRunArtifactModel(artifact_id="RR-period-fill", run_id=run.run_id,
        decision_id="RR-period-D1", sequence=1, stage="fills", trace_id="fill-trace", parent_trace_ids=[],
        checksum="b"*64, payload={"business_date": "2024-12-31", "fills": [
            {"quantity": "100", "price": "10", "commission": "3", "tax": "0", "slippage": "1",
             "filled_at": "2025-01-02T09:30:00+08:00"}]}))
    await db_session.commit()
    report = await interval_report(db_session, run_id=run.run_id, start="2024-12-31", end="2025-01-02")
    assert report["years"][0]["fills"]["fill_count"] == 0
    assert report["years"][1]["fills"]["fill_count"] == 1
    assert report["years"][1]["net_return"] == pytest.approx(0.1)
    assert report["period"]["shortfall"]["ratio"] is None
    assert "10.00%" in report["markdown"]
    from finboard_api.routes.research_diagnostics import call as rest_call
    from finboard_mcp.tools.diagnostics import call as mcp_call
    from tests.unit.test_mcp_tools_reports import _make_app

    args = {"run_id": run.run_id, "start": "2024-12-31", "end": "2025-01-02"}
    rest = await rest_call(db_session, "interval", args)
    mcp = await mcp_call(_make_app(async_sessionmaker(db_session.bind, expire_on_commit=False)), "interval", args)
    assert mcp.status == "ok"
    assert mcp.data == rest


async def test_mcp_daily_ledger_pages_non_decision_corporate_actions(db_session):
    from finboard_mcp.tools.diagnostics import call as mcp_call
    from tests.unit.test_mcp_tools_reports import _make_app

    registration = "002014.SZ record_qty=1800 shares_due=360"
    distribution = [
        "002014.SZ cash_or_stock_distribution ex=2022-04-14 cash=900 shares=360",
        "002014.SZ shares_listed=360",
        "002014.SZ gross_cash_paid=900",
    ]
    run = ResearchRunModel(
        run_id="RR-alpha9-daily-ledger", idempotency_key="alpha9-daily-ledger", strategy_id="fixture",
        strategy_kind="multi_factor", status="completed", schema_version="v2", manifest_checksum="a" * 64,
        result_checksum="b" * 64, manifest={}, requested_by="test", result={"equity_curve": [
            {"trade_date": "2022-04-12", "equity": "200000"},
            {"trade_date": "2022-04-13", "equity": "201000", "cash": "70000",
             "corporate_action_receivable": "0", "corporate_action_events": [registration]},
            {"trade_date": "2022-04-14", "equity": "201400", "cash": "70900",
             "corporate_action_receivable": "0", "corporate_action_events": distribution},
            {"trade_date": "2022-04-15", "equity": "202000", "corporate_action_events": ["x" * 270000]},
        ]},
    )
    db_session.add(run)
    await db_session.commit()
    app = _make_app(async_sessionmaker(db_session.bind, expire_on_commit=False))
    args = {"run_id": run.run_id, "start": "2022-04-13", "end": "2022-04-14", "limit": 1}
    first = await mcp_call(app, "daily_ledger", args)
    assert first.status == "ok", first.error
    assert first.data["ledger_available"] is True
    assert first.data["result_checksum"] == run.result_checksum
    assert first.data["total"] == 2
    assert first.data["next_offset"] == 1
    assert first.data["items"] == [{
        "trade_date": "2022-04-13", "equity": "201000", "cash": "70000",
        "corporate_action_receivable": "0", "corporate_action_events": [registration],
    }]
    second = await mcp_call(app, "daily_ledger", {**args, "offset": 1})
    assert second.status == "ok", second.error
    assert second.data["next_offset"] is None
    assert second.data["items"] == [{
        "trade_date": "2022-04-14", "equity": "201400", "cash": "70900",
        "corporate_action_receivable": "0", "corporate_action_events": distribution,
    }]
    legacy = await mcp_call(app, "daily_ledger", {**args, "start": "2022-04-12", "end": "2022-04-12"})
    assert legacy.status == "ok", legacy.error
    assert legacy.data["items"][0]["cash"] is None
    assert legacy.data["items"][0]["corporate_action_events"] == []
    oversized = await mcp_call(app, "daily_ledger", {**args, "start": "2022-04-15", "end": "2022-04-15"})
    assert oversized.error is not None
    assert oversized.error.kind == "payload_too_large"
