from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from scripts.opportunity_comparisons import (
    APP,
    INDICES,
    build,
    compare,
    minimum_charges,
    months_before,
    stock_weights,
    weighted_reference,
    windows,
)

from finboard_api.routes.opportunities import router
from finboard_app.cash_reference import cash_returns
from finboard_app.opportunity_carry import CarryScan
from finboard_app.opportunity_comparison import CAPITALS, _verified, comparison, prior_outcomes
from finboard_app.opportunity_study import selective_report, single_page, single_report
from finboard_backtest.single_account import fees, lots


@pytest.mark.parametrize("capital", CAPITALS)
def test_same_rules_recompute_all_lots_and_costs_at_each_balance(capital: int) -> None:
    report = single_report("carry", budget=capital)
    assert report["verified"] is False
    assert report["budget"] == report["watch"]["budget"] == capital
    original = single_report("carry")
    assert report["rules"] == original["rules"]
    assert report["anchors"] == original["anchors"]
    assert report["equity"][0]["value"] == capital
    assert report["equity"][-1]["value"] == report["selected"]["ending_equity"]
    assert report["selected"]["issues"] == report["selected"]["stress_issues"] == []
    assert report["watch"]["reference"]["qty"] == lots(
        capital, report["watch"]["reference"]["entry"], 1
    )
    assert [(t["day"], t["top"][0]["symbol"]) for t in report["trades"]] == [
        (t["day"], t["top"][0]["symbol"]) for t in original["trades"]
    ]
    comparison_data = report["comparison"]
    summary = next(v for v in comparison_data["capital_options"] if v["budget"] == capital)
    assert summary["net"] == pytest.approx(report["selected"]["total_return"])
    assert summary["recent"] == comparison_data["windows"]["12m"]["net"]
    assert (
        summary["met_on_cash"] == {5000: 13, 10000: 17, 50000: 19, 100000: 19, 200000: 20}[capital]
    )
    assert summary["fees"] == pytest.approx(sum(t["fees"] or 0 for t in report["trades"]))
    assert summary["stress"] == report["selected"]["stress_return"]
    assert summary["issues"] == 0
    buys, idle, minimum = 0, 0.0, 0
    for trade in report["trades"]:
        if trade["entry_day"] is None:
            continue
        buys += 1
        price = trade["entry"]
        gross = round(price * trade["qty"], 2)
        assert trade["qty"] == lots(trade["cash_before"], price, 1)
        assert trade["invested"] == round(gross + fees(gross, sell=False, pressure=1), 2)
        minimum += int(gross * 0.0003 < 5)
        idle += (trade["cash_before"] - trade["invested"]) / trade["cash_before"]
    execution = summary["execution"]
    assert buys == execution["bought"] == 80
    assert minimum == execution["below_min_commission"]
    assert execution["fills"] == buys + sum(len(t["sales"]) for t in report["trades"]) == 159
    assert execution["minimum_charged"] == {5000: 159, 10000: 87}.get(capital, 0)
    assert execution["minimum_premium"] == {5000: 440.16, 10000: 133.16}.get(capital, 0)
    for name, value in minimum_charges(report["trades"]).items():
        assert execution[name] == value
    assert idle / buys == pytest.approx(execution["mean_unspent"])
    assert execution["days_with_lot_exclusions"] == {5000: 18, 10000: 8}.get(capital, 0)
    assert execution["budget_skips"] == 0
    page = single_page(study="carry", budget=capital, limit=1)
    assert len(page["trades"]) == 1
    assert page["comparison"] == comparison_data
    assert ("capital=" + str(capital) in page["link"]) is (capital != 5000)
    assert CarryScan.model_validate({"budget": capital}).budget == capital


@pytest.mark.parametrize(
    ("study", "budget"), [("original", 5000), *(("carry", b) for b in CAPITALS)]
)
def test_windows_match_frozen_account_and_reference_dates(study: str, budget: int) -> None:
    report = single_report(study, budget=budget)
    actual = report["comparison"]["windows"]
    assert actual["all"]["net"] == pytest.approx(report["selected"]["total_return"])
    assert actual["all"]["drawdown"] == pytest.approx(report["selected"]["max_drawdown"])
    assert actual["prior_12m"]["end"] == actual["12m"]["anchor"] == "2025-11-27"
    assert actual["12m"]["indices"]["000300.SH"] == pytest.approx(-0.1002, abs=0.00005)
    assert actual["12m"]["end"] == report["latest"]["day"]
    assert actual["rolling_2026-11"] == actual["12m"]
    assert actual["rolling_2025-12"] == actual["2025"]
    for w in actual.values():
        assert 0 <= w["exposure"]["mean_weight"] <= 1
        assert tuple(w["exposure"]["indices"]) == INDICES
    if budget == 50000:
        assert actual["12m"]["exposure"]["indices"]["000300.SH"] == pytest.approx(-0.1368, abs=5e-5)
    assert sum(k.startswith("rolling_") for k in actual) == 12
    for k, window in actual.items():
        assert window["cash"] == cash_returns(
            date.fromisoformat(window["anchor"]), date.fromisoformat(window["end"])
        )
        if k.startswith("rolling_"):
            assert window["end"].startswith(k[8:])
        cash_met = sum(
            t["profit"] / t["cash_before"] >= 0.05
            for t in report["trades"]
            if t["status"] == "closed" and window["anchor"] < t["exit_day"] <= window["end"]
        )
        assert cash_met == window["met_on_cash"] <= window["met"] <= window["closed"]
    for year, stats in report["selected"]["by_year"].items():
        w = actual[year]
        assert w["won"] == stats["wins"]
        assert w["closed"] == stats["closed"]
        assert w["net"] == pytest.approx(stats["return"])
        expected = sum(
            t["net"] >= 0.05
            for t in report["trades"]
            if t["status"] == "closed" and t["exit_day"].startswith(year)
        )
        assert w["met"] == expected
    assert actual["2024"]["anchor"] == ("2024-01-02" if study == "original" else "2023-12-29")


def test_price_gaps_and_tampered_sources_cannot_generate_comparisons() -> None:
    ledger = {
        "equity": [{"day": d, "value": 100} for d in ("2024-01-02", "2024-01-03", "2024-01-04")],
        "trades": [],
    }
    market = {k: {date(2024, 1, n): 100.0 for n in range(2, 5)} for k in INDICES}
    del market[INDICES[2]][date(2024, 1, 3)]
    with pytest.raises(ValueError, match="comparison_session_mismatch"):
        compare(ledger, market, budget=100, target=5)
    with pytest.raises(ValueError, match="comparison_checksum"):
        _verified("single_capital_v1.json", "invalid")
    with pytest.raises(ValueError, match="comparison_ledger"):
        comparison("5000", source=("single_carry_evidence.json", "{}"))
    assert months_before(date(2024, 2, 29), 12) == date(2023, 2, 28)
    short = windows([date(2024, 12, 31), date(2025, 1, 2)])
    assert "3m" not in short


def test_stock_weights_reconcile_distributions_and_partial_exits_before_index_returns() -> None:
    days = [date(2025, 1, n) for n in range(6, 11)]
    trades = [
        {
            "entry_day": str(days[1]),
            "qty": 100,
            "invested": 1005,
            "entry": 10,
            "top": [{"symbol": "600000.SH"}],
            "distributions": [{"day": str(days[2]), "cash": 5, "shares": 10}],
            "sales": [
                {"day": str(days[3]), "shares": 100, "price": 12, "charge": 5},
                {"day": str(days[4]), "shares": 10, "price": 13, "charge": 5},
            ],
        }
    ]
    points = list(zip(days, map(Decimal, [2000, 1995, 2210, 2315, 2320]), strict=True))
    closes = {days[1]: 10.0, days[2]: 11.0, days[3]: 12.0}
    calculated = stock_weights(points, trades, lambda _: closes)
    assert list(calculated.values()) == pytest.approx([0, 1000 / 1995, 1210 / 2210, 120 / 2315, 0])
    market = {"index": dict(zip(days, (100.0, 200.0, 220.0, 220.0, 110.0), strict=True))}
    reference = weighted_reference(days, market, calculated)
    assert reference["mean_weight"] == pytest.approx((1000 / 1995 + 1210 / 2210 + 120 / 2315) / 4)
    # The buy day doubled before the first held close, so it gets zero weight.
    assert reference["indices"]["index"] == pytest.approx(
        (1 + 0.1 * 1000 / 1995) * (1 - 0.5 * 120 / 2315) - 1
    )
    with pytest.raises(ValueError, match="comparison_stock_value_mismatch"):
        stock_weights(points, trades, lambda _: {**closes, days[1]: 10.01})
    with pytest.raises(ValueError, match="comparison_exposure_mismatch"):
        stock_weights([*points[:-1], (days[-1], Decimal("2320.01"))], trades)


def test_minimum_compares_only_filled_buys_and_individual_sales() -> None:
    assert minimum_charges(
        [
            {"entry_day": None, "sales": []},
            {
                "entry_day": "2024-05-06",
                "entry": 10,
                "qty": 2000,
                "sales": [{"shares": 100, "price": 11.23}, {"shares": 1900, "price": 20}],
            },
            {"entry_day": "2024-06-07", "entry": 10, "qty": 500, "sales": []},
        ]
    ) == {"fills": 4, "minimum_charged": 2, "minimum_premium": 8.16}


def test_reject_incomplete_or_mislabeled_capital_ledgers(tmp_path: Path) -> None:
    candidate = tmp_path / "example.json"
    candidate.write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="comparison_capital_set"):
        build({}, candidate)
    ledgers = json.loads((APP / "single_capital_v1.json").read_text(encoding="utf8"))
    ledgers["200000"]["budget"] = 50000
    candidate.write_text(json.dumps(ledgers), encoding="utf8")
    with pytest.raises(ValueError, match="comparison_capital_identity"):
        build({}, candidate)


def test_capital_is_bounded_and_cache_cannot_leak_between_requests() -> None:
    app = FastAPI()
    app.include_router(router)
    route = "/api/research/opportunities/single"
    with TestClient(app) as client:
        invalid: tuple[dict[str, str | int], ...] = (
            {"budget": 10000},
            {"study": "carry", "budget": 6000},
            {"study": "carry", "budget": 0},
        )
        for params in invalid:
            assert client.get(route, params=params).status_code == 422
        response = client.get(route, params={"study": "carry", "budget": 50000})
        assert response.status_code == 200
        assert len(response.content) < 500_000
        assert response.json() == single_report("carry", budget=50000)
        assert client.get("/api/research/opportunities/selective").json() == selective_report()
    with pytest.raises(ValueError, match="unsupported_capital"):
        single_page(study="selective", budget=50000)
    x = single_report("carry", budget=50000)
    x["trades"].clear()
    x["comparison"]["windows"].clear()
    assert single_report("carry", budget=50000) == response.json()


def test_prior_counts_never_include_the_current_pick_or_unfinished_outcomes() -> None:
    report = single_report("carry", budget=50000)
    assert report["trades"][0]["prior"]["recent"]["closed"] == 0
    assert report["trades"][0]["prior"]["same_symbol"]["last_exit"] is None
    for current in [*report["trades"], report["watch"]]:
        prior = current["prior"]
        completed = [
            r for r in report["trades"] if r["exit_day"] and r["exit_day"] <= current["day"]
        ]
        recent = [r for r in completed if r["exit_day"] >= prior["recent_start"]]
        same = [r for r in completed if r["top"][0]["symbol"] == current["top"][0]["symbol"]]
        assert prior["recent"]["closed"] == len(recent)
        assert prior["same_symbol"]["closed"] == len(same)
        assert prior["recent"]["met"] == sum(r["net"] >= 0.05 for r in recent)
        assert prior["same_symbol"]["last_exit"] == (same[-1]["exit_day"] if same else None)
    assert prior_outcomes(report, date(2026, 12, 1), "000001.SZ") == {"status": "outside_ledger"}


def test_low_frequency_uses_continuous_history_not_restart() -> None:
    report = selective_report()
    assert report["verified"] is False
    assert len(report["records"]) == report["total"] == 25
    for r in report["records"]:
        data = json.loads(
            (Path("docs/research/rounds/2026-12-18-selective") / (r["id"] + ".json")).read_text(
                encoding="utf8"
            )
        )
        review = r["comparison"]["windows"]
        assert review["rolling_2026-11"] == review["12m"]
        assert review["all"]["met_on_cash"] == sum(
            t["profit"] / t["cash_before"] >= 0.2 for t in data["trades"] if t["status"] == "closed"
        )
        assert review["all"]["closed"] == r["account"]["completed"]
        assert review["all"]["met"] == r["account"]["net_20"]
        assert review["all"]["net"] == pytest.approx(r["account"]["total_return"])
        for year, stats in data["by_year"].items():
            assert review[year]["net"] == pytest.approx(stats["return"])
    low = next(r for r in report["records"] if r["id"] == "B1")
    assert low["account"]["net_20"] == 4
    assert low["recent"]["net_20"] == 0
    assert low["recent"]["completed"] == 2
    assert low["recent"]["total_return"] == pytest.approx(-0.1916062)
    assert (
        low["comparison"]
        == single_page(study="selective", offset=20, limit=1)["records"][0]["comparison"]
    )
