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
from finboard_app.opportunity_study import OpportunityRequest, _follow, _review
from finboard_app.opportunity_targets import (
    CostModel,
    budget_case,
    compare_target_budgets,
    observed_progress,
    target_quote,
    target_review,
)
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
    result = target_quote(entry_cents=1001, budget=1007, target=5, cost_model="screen")
    assert result["one_lot"] == 1007.001
    assert result["status"] == "budget_short"
    assert result["shares"] == 0
    assert {"nominal", "break_even", "net_target", "budget_target"}.isdisjoint(result)
    single = target_quote(entry_cents=1001, budget=1007, target=5, cost_model="single")
    assert single["one_lot"] == 1007.01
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
    review = target_review(t.days, events, 5, index, budget=5000)
    assert review["recent"]["start"] == str(t.days[95])
    assert review["earlier"]["end"] == str(t.days[94])
    assert review["earlier"]["met_rate"] == 1
    assert review["earlier"]["last_signal"] == str(t.days[94])
    assert review["earlier"]["last_exit"] == str(t.days[97])
    earlier = review["earlier"]["comparisons"]
    assert earlier["market"]["mean"] == pytest.approx(0.05)
    assert earlier["market"]["excess"] == pytest.approx(events["net"][0] - 0.05)
    assert earlier["market"]["beats"] == 1
    # ¥4,009 of the ¥5,000 budget bought 400 shares. +5% on the outlay,
    # but less than +5% on all cash. The index uses the entire alternative.
    assert review["budget"] == 5000
    whole = review["earlier"]["on_budget"]
    assert whole["mean_unspent"] == pytest.approx(991 / 5000)
    assert whole["mean_net"] == pytest.approx(events["net"][0] * 4009 / 5000)
    assert whole["mean_hold"] == pytest.approx(events["hold"][0] * 4009 / 5000)
    assert whole["mean_delta"] == pytest.approx(whole["mean_net"] - whole["mean_hold"])
    assert whole["met"] == whole["met_rate"] == whole["confirmed_met"] == 0
    assert whole["comparisons"]["market"]["mean"] == pytest.approx(0.05)
    assert whole["comparisons"]["market"]["excess"] == pytest.approx(whole["mean_net"] - 0.05)
    assert whole["comparisons"]["market"]["beats"] == 0
    rates = cash_returns(
        date(2024, 1, 1) + timedelta(days=94), date(2024, 1, 1) + timedelta(days=96)
    )
    for key, rate in rates.items():
        assert earlier[key]["mean"] == rate
        assert whole["comparisons"][key]["mean"] == rate
        assert rate is not None
        assert whole["comparisons"][key]["excess"] == pytest.approx(whole["mean_net"] - rate)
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
    assert recent["on_budget"]["comparisons"]["market"] == recent["comparisons"]["market"]
    assert review["all"]["comparisons"]["market"]["paired"] == 2
    assert review["all"]["comparisons"]["market"]["excess"] is None
    assert review["all"]["met_rate"] == pytest.approx(2 / 3)
    assert review["all"]["on_budget"]["met_rate"] == pytest.approx(1 / 3)


def test_budget_scales_paired_exits_before_averaging_and_preserves_original_lots() -> None:
    t = _tape(70)
    t.opening[11] = 10.6
    t.close[21] = t.opening[22] = 16
    t.up[22] = 17.6
    t.opening[32] = 15
    events = evaluate(t, np.array([0, 21, 69]), Plan())
    assert list(events["shares"]) == [400, 300, 0]
    original = {k: v.copy() for k, v in events.items()}
    market = np.full(len(t.days), 100.0)
    data = target_review(t.days, events, 5, market, budget=5000)["all"]
    whole = data["on_budget"]
    expected = events["net"][:2] * np.array([4009, 4809.8]) / 5000
    assert whole["mean_net"] == pytest.approx(expected.mean())
    assert whole["worst_net"] == pytest.approx(expected.min())
    assert whole["mean_unspent"] == pytest.approx(1 - (4009 + 4809.8) / 10000)
    assert whole["mean_net"] != pytest.approx(data["mean_net"] * (1 - whole["mean_unspent"]))
    assert whole["comparisons"]["market"]["paired"] == data["closed"] == 2
    assert whole["comparisons"]["market"]["beats"] == data["wins"] == 1
    for k, v in original.items():
        np.testing.assert_array_equal(events[k], v)
    with pytest.raises(ValueError, match="opportunity_budget_mismatch"):
        target_review(t.days, events, 5, market, budget=4500)


@pytest.mark.parametrize(
    ("budget", "quantity", "paid", "profit", "met"),
    [(5000, 300, 4815.806, 245.042, False), (50000, 3100, 49726.5606, 2604.7998, True)],
)
def test_same_openings_have_distinct_follow_and_example_budget_returns(
    budget: int, quantity: int, paid: float, profit: float, met: bool
) -> None:
    # 000001.SZ on 2022-01-28: preserve the entry and exit references.
    before = _tape(27)
    after = _tape(38)
    for t in (before, after):
        t.close[:] = 17.5
        t.close[22:27] = [17.2, 16.9, 16.6, 16.3, 16]
        t.up[:] = 19
        t.down[:] = 14
        t.opening[:] = 16.02
        t.high[:] = t.close
    after.close[28] = after.high[28] = 16.9
    after.opening[29] = 16.92
    after.opening[37] = 16.66
    p = Plan(budget=budget)
    follow = _follow(before, after, p)
    report = _review(after, p, "C", scan=False)
    assert report is not None
    example = next(r for r in report["examples"] if r["day"] == str(before.days[-1]))
    for case in (example, follow):
        assert case["status"] == "closed"
        assert case["shares"] == quantity
        assert case["invested"] == pytest.approx(paid)
        assert case["net"] == pytest.approx(profit / paid)
        assert case["net"] >= 0.05
        assert case["budget_return"] == pytest.approx(profit / budget)
        assert case["budget_met"] is met
        assert case["budget_hold"] == pytest.approx(case["hold"] * paid / budget)
    assert report["target_review"]["budget"] == budget
    assert report["target_review"]["all"]["on_budget"]["met"] == int(met)


def test_exact_budget_boundary_reuses_realized_not_requoted_quantity() -> None:
    events = evaluate(_tape(), np.array([0]), Plan())
    # Deliberately use one original lot and a tiny float error at the threshold.
    events["shares"][0] = 100
    events["net"][0] = 250 / 1006 - 1e-15
    result = budget_case(events, 0, Plan())
    assert result["invested"] == 1006
    assert result["budget_return"] == pytest.approx(0.05)
    assert result["budget_met"] is True
    assert target_review(_tape().days, events, 5, budget=5000)["all"]["on_budget"]["met"] == 1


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
    assert "on_budget" not in target_review(t.days, evaluate(t, np.array([26]), Plan()), 5)["all"]
    assert review["earlier"] is None
    assert review["recent"] == review["all"]
    assert review["recent"]["met_rate"] is review["recent"]["worst_net"] is None
    assert review["recent"]["last_exit"] is review["recent"]["mean_delta"] is None
    empty = review["recent"]["on_budget"]
    assert empty["met_rate"] is empty["mean_net"] is empty["mean_unspent"] is None
    assert empty["comparisons"]["market"]["excess"] is None
    assert row["examples"][0]["budget_return"] is None
    assert row["examples"][0]["budget_met"] is None
    assert row["flat_open"]["entry_cents"] == 910
    assert row["flat_open"]["filled"] is False
    assert row["examples"][0]["entry"] is None
    assert row["examples"][0]["observed"]["state"] == "awaiting_open"
    assert row["examples"][0]["observed"]["as_of"] == str(t.days[-1])
    scan = _review(t, Plan(), "C", scan=True)
    assert scan
    assert "target_review" not in scan
    assert "flat_open" not in scan


@pytest.mark.parametrize(
    ("cut", "state", "checked", "touch", "confirmation", "reference"),
    [
        (0, "awaiting_open", 0, None, None, None),
        (1, "watching", 1, None, None, None),
        (2, "watching", 2, 2, None, None),
        (3, "awaiting_exit", 3, 2, 3, None),
        (4, "exit_reference", 3, 2, 3, 4),
        (5, "exit_reference", 3, 2, 3, 4),
        (6, "exit_reference", 3, 2, 3, 4),
    ],
)
def test_visible_prefix_includes_only_known_daily_events(
    cut: int,
    state: str,
    checked: int,
    touch: int | None,
    confirmation: int | None,
    reference: int | None,
) -> None:
    t = _tape(cut + 1)
    t.high[1:3] = 10.6  # Day-one high is not yet eligible.
    t.high[3:4] = t.close[3:4] = 10.55
    t.opening[4:5] = 10.25
    plan = Plan(sessions=5)
    events = evaluate(t, np.array([0]), plan)
    visible = observed_progress(t, events, 0, plan)
    assert visible["state"] == state
    assert visible["as_of"] == str(t.days[cut])
    assert visible["checked_sessions"] == checked
    assert visible["touch"] == (str(t.days[touch]) if touch is not None else None)
    assert visible["confirmation"] == (
        str(t.days[confirmation]) if confirmation is not None else None
    )
    assert visible["reference_day"] == (str(t.days[reference]) if reference is not None else None)
    assert visible["reference_open"] == (10.25 if reference is not None else None)
    assert visible["filled"] is False
    assert {"net", "hold"}.isdisjoint(visible)
    if cut < 6:
        assert events["confirm"][0] == -1
        assert events["exit"][0] == -1
        assert np.isnan(events["net"][0])
    else:
        assert events["exit"][0] == 4
        assert events["confirm"][0] == 3


@pytest.mark.parametrize(
    ("field", "index", "value", "state", "reason"),
    [
        ("opening", 1, 10.5, "no_entry", "entry_gap"),
        ("factor", 1, 1.1, "no_entry", "factor_changed"),
        ("factor", 3, 1.1, "path_blocked", "factor_changed"),
        ("factor", 3, np.nan, "path_blocked", "missing_factor"),
        ("tradable", 3, False, "path_blocked", "halt_or_missing"),
        ("factor", 4, 1.1, "exit_blocked", "factor_changed"),
        ("tradable", 4, False, "exit_blocked", "halt_or_missing"),
        ("opening", 4, 9, "exit_blocked", "limit_down"),
    ],
)
def test_visible_prefix_reports_the_first_obstruction_and_keeps_prior_facts(
    field: str,
    index: int,
    value: float,
    state: str,
    reason: str,
) -> None:
    t = _tape(7)
    t.high[2:4] = 10.6
    t.close[3] = 10.5
    getattr(t, field)[index] = value
    plan = Plan(sessions=5)
    event = evaluate(t, np.array([0]), plan)
    visible = observed_progress(t, event, 0, plan)
    assert visible["state"] == state
    assert visible["blocked_at"] == str(t.days[index])
    assert visible["blocked_by"] == reason
    assert visible["touch"] == (str(t.days[2]) if index > 2 else None)
    assert visible["confirmation"] == (str(t.days[3]) if index > 3 else None)
    assert visible["reference_open"] is None


def test_early_exit_reference_survives_a_later_corporate_action_or_failed_control() -> None:
    before = _tape(21)
    plan = Plan(sessions=5)
    for field, day, value in (("factor", 25, 1.1), ("opening", 26, 9)):
        later = _tape(27)
        later.high[22] = later.close[22] = 10.5
        later.opening[23] = 10.25
        getattr(later, field)[day] = value
        result = _follow(before, later, plan)
        assert result["status"] in {"incomplete_path", "exit_unavailable"}
        assert result["exit_day"] is result["net"] is result["hold"] is None
        assert result["budget_return"] is result["budget_hold"] is result["budget_met"] is None
        visible = result["observed"]
        assert visible["state"] == "exit_reference"
        assert visible["trigger"] == "confirmation"
        assert visible["entry_day"] == str(later.days[21])
        assert visible["confirmation"] == str(later.days[22])
        assert visible["reference_day"] == str(later.days[23])
        assert visible["reference_open"] == 10.25
        assert visible["as_of"] == str(later.days[26])


def test_touch_without_confirmation_uses_only_the_open_after_expiry() -> None:
    before = _tape(21)
    for length in (26, 27):
        later = _tape(length)
        later.high[22] = 10.6
        result = _follow(before, later, Plan(sessions=5))
        visible = result["observed"]
        assert visible["trigger"] == "expiry"
        assert visible["touch"] == str(later.days[22])
        assert visible["confirmation"] is None
        assert visible["state"] == ("awaiting_exit" if length == 26 else "exit_reference")
        assert visible["reference_day"] == (None if length == 26 else str(later.days[26]))


@pytest.mark.parametrize("model", ["single", "screen"])
@pytest.mark.parametrize("exit_cents", [950, 1056, 1069])
def test_hypothetical_sale_uses_the_same_lots_and_strict_price_boundaries(
    model: CostModel,
    exit_cents: int,
) -> None:
    data = compare_target_budgets(
        entry_cents=1000,
        exit_cents=exit_cents,
        budget=12345,
        target=5,
        cost_model=model,
    )
    assert [o["budget"] for o in data["capital_options"]] == [5000, 10000, 50000, 100000, 200000]
    for r in [data, *data["capital_options"]]:
        original = target_quote(entry_cents=1000, budget=r["budget"], target=5, cost_model=model)
        assert all(r[k] == v for k, v in original.items())
        sale = r["hypothetical"]
        assert sale["profit"] == pytest.approx(
            r["shares"] * exit_cents / 100 - sale["sell_fees"] - r["invested"]
        )
        assert sale["met"] == (sale["vs_net_cents"] >= 0)
        assert sale["budget_met"] == (sale["vs_budget_cents"] >= 0)
        assert sale["net"] == pytest.approx(sale["profit"] / r["invested"])
        assert sale["budget_return"] == pytest.approx(sale["profit"] / r["budget"])
        assert (sale["profit"] < 0) == (exit_cents == 950)
    if exit_cents == 1056:
        small, _, medium, *_ = data["capital_options"]
        assert small["hypothetical"]["met"] is True
        assert small["hypothetical"]["budget_met"] is False
        assert small["hypothetical"]["vs_net_cents"] == 0
        assert small["hypothetical"]["vs_budget_cents"] == -13
        assert medium["hypothetical"]["budget_met"] is True


@pytest.mark.parametrize("model", ["screen", "single"])
@pytest.mark.parametrize(
    ("entry", "cash", "exit_price"),
    [
        (1000, 5000, 1056),
        (1000, 5000, 950),
        (1001, 10000, None),
        (1, 500000, 1),
        (500, 18200, 1),
        (9875, 20000, 11555),
        (270350, 300000, 1),
        (1, 22000, 100000000),
    ],
)
def test_lot_window_matches_independent_quotes_at_both_sides_of_each_boundary(
    model: CostModel, entry: int, cash: int, exit_price: int | None
) -> None:
    def quote(amount: int) -> dict[str, Any]:
        return target_quote(
            entry_cents=entry, budget=amount, target=5, cost_model=model, exit_cents=exit_price
        )

    result = compare_target_budgets(
        entry_cents=entry, budget=cash, target=5, cost_model=model, exit_cents=exit_price
    )
    for case in [result, *result["capital_options"]]:
        assert "lot_window" not in quote(case["budget"])
        if case["status"] == "budget_short":
            assert "lot_window" not in case
            continue
        band = case["lot_window"]
        low, high = band["lower_budget"], band["upper_budget"]
        assert 1 <= low <= case["budget"] <= high <= 500000
        assert quote(low - 1)["shares"] == case["shares"] - 100
        assert quote(low)["shares"] == quote(high)["shares"] == case["shares"]
        kind = "hypothetical" if exit_price is not None else "nominal"
        assert band["exit_cents"] == round(case[kind]["price"] * 100)
        assert band["lower_budget_return"] == quote(low)[kind]["budget_return"]
        assert quote(low)[kind]["profit"] == case[kind]["profit"]
        if high == 500000:
            assert band["next"] is None
            assert band["next_cost"] > high
            continue
        step = quote(high + 1)
        assert step["shares"] == case["shares"] + 100
        assert step["invested"] == band["next_cost"]
        assert band["next"]["shares"] == step["shares"]
        assert band["next"]["budget"] == high + 1
        for metric in ("price", "sell_fees", "profit", "net", "budget_return"):
            assert band["next"][metric] == step[kind][metric]


def test_budget_rounding_and_two_sided_minimum_premium() -> None:
    def window(model: CostModel, exit_cents: int) -> dict[str, Any]:
        data = compare_target_budgets(
            entry_cents=1000, budget=5000, target=5, cost_model=model, exit_cents=exit_cents
        )
        return cast(dict[str, Any], data["lot_window"])

    band = window("screen", 1056)
    assert (band["lower_budget"], band["upper_budget"]) == (4009, 5009)
    assert (band["minimum_sides"], band["minimum_premium"]) == (2, 7.5328)
    assert band["next"]["profit"] == 254.44
    assert window("screen", 950)["next"]["profit"] == -274.5
    assert window("screen", 4200)["minimum_sides"] == 1
    single = window("single", 1056)
    assert (single["lower_budget"], single["upper_budget"]) == (4010, 5010)
    assert single["next_cost"] == 5010.05
    assert single["next"]["budget"] == 5011


def test_short_lot_may_compare_other_budgets_but_cannot_quote_a_sale() -> None:
    data = compare_target_budgets(
        entry_cents=10000,
        exit_cents=10500,
        budget=5000,
        target=5,
        cost_model="screen",
    )
    assert data["status"] == "budget_short"
    assert "lot_window" not in data
    assert "hypothetical" not in data
    assert data["exit_cents"] == 10500
    assert "hypothetical" not in data["capital_options"][1]
    assert data["capital_options"][2]["hypothetical"]["profit"] > 0
    with pytest.raises(ValidationError, match="opportunity_target_scope"):
        OpportunityRequest.model_validate(
            {"mode": "study", "symbols": ["000001.SZ"], "exit_cents": 990}
        )
    for invalid in (0, -1, 100000001, True, 1000.1):
        with pytest.raises(ValidationError, match="exit_cents"):
            OpportunityRequest.model_validate(
                {
                    "mode": "target",
                    "entry_cents": 1000,
                    "exit_cents": invalid,
                    "cost_model": "screen",
                }
            )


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
        assert len(result["capital_options"]) == 5
        assert "hypothetical" not in result
        sold = client.post("/api/research/opportunities", json={**params, "exit_cents": 1056})
        assert sold.json()["hypothetical"]["profit"] == 201.552
        assert sold.json()["lot_window"]["next"]["budget"] == 5010
        assert sold.json()["capital_options"][2]["hypothetical"]["profit"] == 2561.2888


async def test_target_tool_uses_read_scope_and_redacts_budget_and_price() -> None:
    params = {
        "mode": "target",
        "cost_model": "single",
        "entry_cents": 995,
        "budget": 5000,
        "exit_cents": 1050,
    }
    audit = AuditRecorder()
    app = cast(McpAppContext, SimpleNamespace(audit=audit, session_maker=MagicMock()))
    await call(app, params)
    assert "budget" not in audit.records[0].arguments_summary
    assert "entry_cents" not in audit.records[0].arguments_summary
    assert "exit_cents" not in audit.records[0].arguments_summary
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
        assert content["data"]["hypothetical"]["vs_net_cents"] == 0
        assert content["data"]["lot_window"]["next"]["shares"] == content["data"]["shares"] + 100
        assert len(content["data"]["capital_options"]) == 5
