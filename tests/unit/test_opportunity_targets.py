"""Check the hypothetical cash flows against both existing research engines."""

from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp import Client
from pydantic import ValidationError

from finboard_api.deps import get_db_session
from finboard_api.routes.opportunities import router
from finboard_app.cash_reference import cash_returns
from finboard_app.opportunity_study import OpportunityRequest, _review
from finboard_app.opportunity_targets import CostModel, target_quote, target_review
from finboard_backtest.opportunities import Plan, evaluate
from finboard_backtest.opportunity_data import Tape, Vector
from finboard_backtest.single_account import fees, lots, target_price
from finboard_mcp import build_mcp_server
from finboard_mcp.audit import AuditRecorder
from finboard_mcp.context import McpAppContext
from finboard_mcp.identity import McpClientIdentity
from finboard_mcp.scopes import set_default_identity
from finboard_mcp.tools.opportunities import call


def _tape(length: int = 460) -> Tape:
    def col(value: float) -> Vector:
        return np.full(length, value, dtype=float)

    return Tape(
        symbol="000001.SZ",
        days=np.datetime64("2024-01-01") + np.arange(length),
        opening=col(10),
        high=col(10),
        close=col(10),
        pe=col(15),
        pb=col(2),
        turnover=col(0.03),
        factor=col(1),
        up=col(11),
        down=col(9),
        eligible=np.ones(length, dtype=bool),
        tradable=np.ones(length, dtype=bool),
        low=col(9.5),
    )


@pytest.mark.parametrize("model", ["screen", "single"])
@pytest.mark.parametrize(
    ("entry", "budget", "target"),
    [
        (995, 5000, 5),
        (1001, 5000, 5),
        (301, 307, 1),  # One lot. A nominal 1% gain does not cover charges.
        (16666, 17000, 10),  # Cross the minimum commission on sale.
        (16667, 50000, 20),
        (499000, 500000, 30),
    ],
)
def test_exit_boundaries_are_minimal_after_costs(
    model: CostModel, entry: int, budget: int, target: int
) -> None:
    result = target_quote(entry_cents=entry, budget=budget, target=target, cost_model=model)
    quantity = int(result["shares"])
    assert quantity > 0
    assert quantity % 100 == 0
    assert result["nominal"]["price"] == target_price(entry / 100, target)
    assert result["cash_left"] + result["invested"] == pytest.approx(budget)
    assert not result["filled"]
    assert not result["verified"]
    t = _tape()
    t.opening[:] = t.high[:] = t.close[:] = entry / 100
    t.down[:] = 0
    t.up[:] = entry

    def realized(sale: float) -> float:
        if model == "single":
            assert quantity == lots(budget, entry / 100, pressure=1)
            paid = round(
                quantity * entry / 100 + fees(quantity * entry / 100, sell=False, pressure=1), 2
            )
            gross = round(quantity * sale, 2)
            return round(gross - fees(gross, sell=True, pressure=1) - paid, 2) / paid
        t.opening[11] = sale
        event = evaluate(t, np.array([0]), Plan(budget=budget, target=target))
        assert event["shares"][0] == quantity
        return float(event["net"][0])

    for key, threshold in (("break_even", 0), ("net_target", target / 100)):
        row = result[key]
        assert realized(row["price"]) == pytest.approx(row["net"])
        assert realized(row["price"]) >= threshold - 1e-12
        assert realized(round(row["price"] - 0.01, 2)) < threshold
        assert row["profit"] / budget == pytest.approx(row["budget_return"])
    full = result["budget_target"]
    assert full["price"] >= result["net_target"]["price"]
    assert full["budget_return"] >= target / 100
    assert realized(full["price"]) * result["invested"] / budget == pytest.approx(
        full["budget_return"]
    )
    below = realized(round(full["price"] - 0.01, 2))
    assert below * result["invested"] / budget < target / 100
    assert realized(result["nominal"]["price"]) == pytest.approx(result["nominal"]["net"])


def test_screen_keeps_subcent_costs_and_short_budget_never_quotes_a_sale() -> None:
    query = {"entry_cents": 1001, "budget": 1007, "target": 5}
    result = target_quote(**query, cost_model="screen")
    assert result["one_lot"] == 1007.001
    assert result["status"] == "budget_short"
    assert result["shares"] == 0
    assert {"nominal", "break_even", "net_target", "budget_target"}.isdisjoint(result)
    assert target_quote(**query, cost_model="single")["one_lot"] == 1007.01
    assert (
        target_quote(entry_cents=1000, budget=1006, target=5, cost_model="screen")["shares"] == 100
    )
    assert target_quote(entry_cents=1000, budget=1006, target=5, cost_model="single")["shares"] == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"cost_model": None},
        {"cost_model": "live"},
        {"entry_cents": None},
        {"entry_cents": 0},
        {"entry_cents": True},
        {"entry_cents": 123.45},
        {"entry_cents": 100000001},
        {"budget": 0},
        {"target": 31},
        {"sessions": 5},
        {"as_of": "2025-01-03"},
        {"releases": ["a", "b", "c"]},
        {"symbols": ["000001.SZ"]},
        {"offset": 80},
        {"follow_until": "latest"},
        {"mode": "evidence"},
        {"mode": "scan"},
        {"mode": "study", "symbols": ["000001.SZ"]},
    ],
)
def test_target_arguments_cannot_leak_into_a_screen(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        OpportunityRequest.model_validate(
            {"mode": "target", "entry_cents": 1000, "cost_model": "screen", **changes}
        )


def test_recent_window_uses_signal_day_and_keeps_incomplete_observations() -> None:
    t = _tape()
    # First signal is just outside the last 365 calendar days but sells inside.
    t.high[96] = t.close[96] = t.opening[97] = 10.6
    # The next confirmed event loses money at the following open.
    t.high[119] = t.close[119] = 10.6
    t.opening[120] = 9.5
    # A touch alone is not a confirmation. This event exits above target at maturity.
    t.high[159] = 10.6
    t.opening[168] = 10.7
    # A confirmed event with no executable exit is not a failure or a success.
    t.high[222] = t.close[222] = 10.6
    t.opening[223] = t.down[223]
    events = evaluate(t, np.array([94, 117, 157, 220, 459]), Plan())
    index = np.full(len(t.days), 2000.0)
    index[94:98] = [5000, 4000, 6000, 4200]  # Only the two execution opens count.
    index[118] = 0  # One dropped price invalidates this period, not the prior period.
    review = target_review(t.days, events, 5, index)
    assert review["recent"]["start"] == str(t.days[95])
    assert review["earlier"]["end"] == str(t.days[94])
    assert review["earlier"]["met_rate"] == 1
    assert review["earlier"]["last_signal"] == str(t.days[94])
    assert review["earlier"]["last_exit"] == str(t.days[97])
    earlier = review["earlier"]["comparisons"]
    assert earlier["market"]["mean"] == pytest.approx(0.05)
    assert earlier["market"]["excess"] == pytest.approx(events["net"][0] - 0.05)
    assert earlier["market"]["beats"] == 1
    rates = cash_returns(
        date(2024, 1, 1) + timedelta(days=94), date(2024, 1, 1) + timedelta(days=96)
    )
    for key, rate in rates.items():
        assert earlier[key]["mean"] == rate
    recent = review["recent"]
    assert (recent["total"], recent["paths"], recent["closed"]) == (4, 3, 2)
    assert (recent["touched"], recent["confirmed"], recent["confirmed_closed"]) == (3, 2, 1)
    assert (recent["wins"], recent["met"], recent["confirmed_met"]) == (1, 1, 0)
    assert recent["met_rate"] == 0.5
    assert recent["worst_net"] < -0.05
    assert recent["mean_delta"] == pytest.approx(recent["mean_net"] - recent["mean_hold"])
    assert recent["mean_delta"] < 0
    assert recent["comparisons"]["market"] == {
        "paired": 1,
        "mean": None,
        "excess": None,
        "beats": None,
    }
    assert recent["comparisons"]["treasury"]["paired"] == 2
    assert review["all"]["comparisons"]["market"]["paired"] == 2
    assert review["all"]["comparisons"]["market"]["excess"] is None
    assert review["all"]["met_rate"] == pytest.approx(2 / 3)


def test_cash_reference_stops_at_coverage_and_uses_the_entry_date() -> None:
    t = _tape(50)
    t.days[:] = np.datetime64("2026-12-26") + np.arange(len(t.days))
    # 2026-12-27 open through 2027-01-01 open earns Dec 27 to Dec 31.
    events = evaluate(t, np.array([0, 15]), Plan(sessions=5))
    first = evaluate(t, np.array([0]), Plan(sessions=5))
    partial = target_review(t.days, first, 5)["all"]["comparisons"]
    expected = cash_returns(date(2026, 12, 26), date(2026, 12, 31))
    assert partial["demand"]["mean"] == expected["demand"]
    assert partial["treasury"]["mean"] == expected["treasury"]
    report = target_review(t.days, events, 5)["all"]["comparisons"]
    assert report["demand"]["paired"] == 1
    assert report["demand"]["mean"] is None
    assert report["treasury"]["excess"] is None
    assert report["market"]["paired"] == 0


def test_empty_slice_is_not_zero_and_signal_day_gets_only_a_hypothetical_quote() -> None:
    t = _tape(27)
    t.close[22:] = [9.8, 9.6, 9.4, 9.3, 9.1]
    row = _review(t, Plan(), "C", scan=False)
    assert row
    assert row["matched"]
    review = row["target_review"]
    assert review["earlier"] is None
    assert review["recent"] == review["all"]
    assert review["recent"]["met_rate"] is review["recent"]["worst_net"] is None
    assert review["recent"]["last_exit"] is review["recent"]["mean_delta"] is None
    assert row["flat_open"]["entry_cents"] == 910
    assert row["flat_open"]["filled"] is False
    assert row["examples"][0]["entry"] is None
    scan = _review(t, Plan(), "C", scan=True)
    assert scan
    assert "target_review" not in scan
    assert "flat_open" not in scan


def test_read_only_http_quote_requires_no_data() -> None:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db_session] = object
    with TestClient(app) as client:
        params = {"mode": "target", "cost_model": "screen", "entry_cents": 1000}
        response = client.post("/api/research/opportunities", json=params)
        assert response.status_code == 200
        result = response.json()
        assert result["nominal"]["net"] < 0.05 <= result["net_target"]["net"]
        assert result["net_target"]["price"] == 10.56
        assert result["net_target"]["budget_return"] < 0.05
        assert result["budget_target"]["price"] == 10.69


async def test_target_tool_uses_read_scope_and_redacts_budget_and_price() -> None:
    params = {"mode": "target", "cost_model": "single", "entry_cents": 995, "budget": 5000}
    audit = AuditRecorder()
    app = cast(McpAppContext, SimpleNamespace(audit=audit, session_maker=MagicMock()))
    await call(app, params)
    assert "budget" not in audit.records[0].arguments_summary
    assert "entry_cents" not in audit.records[0].arguments_summary
    async with Client(build_mcp_server()) as client:
        set_default_identity(
            McpClientIdentity(
                client_id="MC-target", name="target", scopes=frozenset({"research.read"})
            )
        )
        result = await client.call_tool("finboard_opportunities", params)
        content = result.structured_content
        assert content
        assert content["status"] == "ok"
        assert content["data"]["nominal"]["price"] == 10.45
        assert content["data"]["net_target"]["price"] == 10.5
