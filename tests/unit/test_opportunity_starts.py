"""Window starts are independent accounts, never a splice of the historic ledger."""

from __future__ import annotations

from copy import deepcopy
from datetime import date
from unittest.mock import patch

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from scripts.opportunity_comparisons import INDICES, compare
from scripts.replay_opportunity_starts import market_through

from finboard_api.routes.opportunities import router
from finboard_app import opportunity_comparison as comparison
from finboard_app.opportunity_comparison import CAPITALS, flat_period
from finboard_app.opportunity_study import single_page, single_report
from finboard_backtest.single_market import Distribution, Market


def test_window_market_truncates_prices_and_ex_dates_but_keeps_the_signal_history() -> None:
    days = np.array(["2025-01-02", "2025-01-03", "2025-01-06"], dtype="datetime64[D]")
    action = Distribution(0, 1, 1, 0.2, 0)
    market = Market(
        days,
        ["600010.SH"],
        {"close": np.array([[10.0], [9.8], [11.0]])},
        {(1, 0): action, (2, 0): action},
    )
    subset = market_through(market, "2025-01-03")
    assert len(subset.days) == 2
    assert subset["close"].tolist() == [[10.0], [9.8]]
    assert subset.actions == {(1, 0): action}
    assert len(market.days) == 3
    with pytest.raises(ValueError, match="start_missing_close"):
        market_through(market, "2025-01-04")


@pytest.mark.parametrize("budget", CAPITALS)
def test_fresh_accounts_share_only_anchors_and_benchmarks(budget: int) -> None:
    report = single_report("carry", budget=budget)
    data = report["comparison"]
    flat = data["flat_start"]
    assert flat["budget"] == budget
    assert flat["windows"].keys() == data["windows"].keys()
    assert len(flat["windows"]) == 26
    assert len({(r["anchor"], r["end"]) for r in flat["windows"].values()}) == 24
    assert flat["windows"]["12m"] == flat["windows"]["rolling_2026-11"]
    assert flat["windows"]["2025"] == flat["windows"]["rolling_2025-12"]
    account = {q["day"]: q["value"] for q in report["equity"]}
    for interval, old in data["windows"].items():
        row = flat["windows"][interval]
        assert "trades" not in row
        assert (row["anchor"], row["end"]) == (old["anchor"], old["end"])
        assert row["continuous_opening"] == account[row["anchor"]]
        assert row["net"] == pytest.approx(row["ending_equity"] / budget - 1)
        equal = row["equal_opening"]
        assert equal["net"] == pytest.approx(equal["ending_equity"] / row["continuous_opening"] - 1)
        assert [a["budget"] for a in row["capital_options"]] == list(CAPITALS)
        own = row["capital_options"][CAPITALS.index(budget)]
        assert all(own[k] == row[k] for k in own if k != "budget")
        details = flat_period(budget, interval)
        assert details["flat"] == row
        assert details["continuous"] == old
        assert details["verified"] is False
        assert details["next_offset"] is None
        trades = details["trades"]
        assert len(trades) == details["total"] <= 100
        assert all(row["anchor"] <= r["day"] <= row["end"] for r in trades)
        assert all(not r["entry_day"] or r["day"] < r["entry_day"] <= row["end"] for r in trades)
        assert all(r["status"] == "closed" or r["net"] is r["profit"] is None for r in trades)
        assert sum(r["fees"] or 0 for r in trades) == pytest.approx(row["fees"])
        assert row["open"] == any(r["status"] == "open" for r in trades)
        closed = [r for r in trades if r["status"] == "closed"]
        assert row["closed"] == len(closed)
        assert row["met"] == sum(r["net"] >= 0.05 for r in closed)
        assert row["met_on_cash"] == sum(r["profit"] / r["cash_before"] >= 0.05 for r in closed)
        if interval == "all":
            assert row["continuous_opening"] == budget
            assert row["net"] == old["net"] == equal["net"]
            assert row["continuous_holding"] is None
            assert [t["day"] for t in trades] == [t["day"] for t in reversed(report["trades"])]


def test_small_and_larger_flat_starts_trail_the_treasury_proxy_despite_beating_csi300() -> None:
    row = flat_period(50000, "12m")
    fresh = row["flat"]
    assert fresh["continuous_opening"] == 125472.67
    assert fresh["continuous_holding"] == fresh["first_symbol"] == "601857.SH"
    assert fresh["first_entry"] == "2025-11-28"
    assert fresh["ending_equity"] == 50373.40
    assert fresh["equal_opening"]["ending_equity"] == 126420.88
    assert fresh["net"] == pytest.approx(0.007468)
    assert row["continuous"]["net"] == pytest.approx(0.179912, abs=1e-6)
    assert fresh["met"] == 3
    assert fresh["met_on_cash"] == 2
    assert fresh["closed"] == 8
    assert row["trades"][0]["status"] == "open"
    assert row["trades"][-1]["exit_day"] == "2025-12-26"
    assert all(
        row["continuous"]["indices"]["000300.SH"] < o["net"] < row["continuous"]["cash"]["treasury"]
        for o in fresh["capital_options"]
    )
    assert flat_period(5000, "12m")["flat"]["ending_equity"] == 4903.53
    assert flat_period(50000, "3m")["flat"]["closed"] == 0
    assert row["flat"]["minimum_charged"] == 0
    assert flat_period(5000, "12m")["flat"]["minimum_charged"] == 17


def test_restart_queries_are_bounded_isolated_and_cannot_mix_the_old_scenario() -> None:
    old = single_report()
    assert "flat_start" not in old["comparison"]
    result = single_page(study="carry", flat_interval="12m", limit=2)
    assert result["budget"] == 5000
    assert result["next_offset"] == 2
    assert len(result["trades"]) == 2
    result["trades"][0]["entry"] = 0
    result["flat"]["exposure"]["indices"].clear()
    assert flat_period(5000, "12m")["trades"][0]["entry"] > 0
    assert flat_period(5000, "12m")["flat"]["exposure"]["indices"]
    for study, day, period in (
        ("carry", "2026-11-18", "12m"),
        ("original", None, "12m"),
        ("carry", None, "2030"),
        ("selective", None, "all"),
    ):
        with pytest.raises(ValueError, match="opportunity_start_interval"):
            single_page(study=study, day=day, flat_interval=period)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as api:
        path = "/api/research/opportunities/single/flat"
        for query in ("", "?budget=30000&interval=12m", "?budget=5000&interval=bad"):
            assert api.get(path + query).status_code == 422
        good = api.get(path + "?budget=50000&interval=12m")
        assert good.status_code == 200
        assert good.json() == flat_period(50000, "12m")
        assert "basis=flat" in good.json()["link"]


def test_date_drift_or_mismatched_evidence_blocks_attachment() -> None:
    fake = deepcopy(comparison._starts())
    fake["windows"]["5000"]["12m"]["anchor"] = "2025-11-28"
    with patch.object(comparison, "_verified", return_value=fake):
        with pytest.raises(ValueError, match="opportunity_start_dates"):
            comparison._starts.__wrapped__()
        fake["comparisons_sha256"] = "wrong"
        with pytest.raises(ValueError, match="opportunity_start_source"):
            comparison._starts.__wrapped__()


def test_short_restart_keeps_year_end_anchor_without_inventing_a_one_day_year() -> None:
    a, b = date(2025, 12, 31), date(2026, 1, 5)
    data = {
        "equity": [{"day": str(a), "value": 5000}, {"day": str(b), "value": 5000}],
        "trades": [],
    }
    market = {i: {a: 100.0, b: 105.0} for i in INDICES}
    row = compare(data, market, budget=5000, target=5, whole_only=True)
    assert list(row) == ["all"]
    assert row["all"]["net"] == 0
    assert row["all"]["indices"][INDICES[0]] == pytest.approx(0.05)
    assert row["all"]["exposure"]["indices"][INDICES[0]] == 0
    with pytest.raises(ValueError, match="comparison_session_mismatch"):
        compare(data, {**market, INDICES[1]: {a: 100.0}}, budget=5000, target=5, whole_only=True)
