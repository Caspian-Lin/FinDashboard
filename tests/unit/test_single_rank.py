"""#647. A rank precedes the next bar. A slot cannot be recycled early."""

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from finboard_api.routes.opportunities import router
from finboard_app.opportunity_study import single_page, single_report
from finboard_backtest.opportunity_data import _halt_at_open
from finboard_backtest.single_account import Ledger, fees, lots, target_price
from finboard_backtest.single_market import Distribution, Market
from finboard_backtest.single_rank import RULES, Rule, choose, percentile


def market() -> Market:
    n = 14
    days = np.arange("2021-01-01", "2021-01-15", dtype="datetime64[D]")
    fields = {
        name: np.full((n, 3), v, dtype=float)
        for name, v in {
            "opening": 10,
            "close": 10,
            "high": 11,
            "low": 9,
            "up": 11,
            "down": 9,
            "factor": 1,
            "pe": 12,
            "pb": 2,
            "cap": 2e10,
            "turnover": 0.01,
            "yield_ttm": 0.03,
            "ret5": -0.09,
            "ret20": 0.01,
            "risk": 0.02,
            "turn_ratio": 1,
            "day_move": 0,
            "recovery": 0.5,
        }.items()
    }
    for name in ("auction", "eligible", "tradable"):
        fields[name] = np.ones((n, 3), dtype=bool)
    fields["pe"][:, 2] = 5
    fields["risk"][:, 2] = 0.01
    return Market(days, ["000001.SZ", "000002.SZ", "600001.SH"], fields, {})


def short_rule() -> Rule:
    return Rule("F", "回测", "Test", RULES[0].weights, 2, 5)


def test_first_place_is_not_the_first_code_and_not_future_dependent() -> None:
    m = market()
    result = choose(m, 0, 5000, short_rule(), 1)
    assert result
    j, pool, top = result
    assert j == 2
    assert pool == 3
    assert top[0]["symbol"] == "600001.SH"
    assert sum(top[0]["parts"]) == pytest.approx(top[0]["score"])
    assert [r["symbol"] for r in top[1:]] == m.codes[:2]
    assert top[2]["score"] == top[1]["score"]
    for values in m.data.values():
        values[1:] = 0
    assert choose(m, 0, 5000, short_rule(), 1) == result
    assert choose(m, 0, 990, short_rule(), 1) is None


def test_identical_values_get_equal_points() -> None:
    assert percentile(np.array([3, 1, 1])).tolist() == [1, 0.25, 0.25]
    assert percentile(np.ones(1)).tolist() == [0.5]
    with pytest.raises(ValueError, match="weights"):
        Rule("F", "", "", {"quiet": 1})


@pytest.mark.parametrize(
    ("reason", "key", "bad"),
    [
        ("gap", "opening", 10.5),
        ("limit", "opening", 11),
        ("unavailable", "auction", False),
        ("unavailable", "eligible", False),
        ("budget", "opening", 10.2),
    ],
)
def test_no_replacement_on_failed_open(reason, key, bad) -> None:
    m = market()
    m[key][1, 2] = bad
    ledger = Ledger(m, short_rule(), cash=1010 if reason == "budget" else 5000)
    cash = ledger.cash
    ledger.step(0)
    ledger.step(1)
    assert ledger.trades[0]["status"] == reason
    assert ledger.trades[0]["qty"] == 0
    assert ledger.cash == cash
    assert ledger.exposure == 0


def test_morning_does_not_depend_on_the_close_and_entry_day_cannot_confirm() -> None:
    m = market()
    m["close"][1, 2] = 10.6
    m["tradable"][1, 2] = False
    m["opening"][3, 2] = 10.2
    ledger = Ledger(m, short_rule()).run("2021-01-01", "2021-01-04")
    t = ledger.trades[0]
    assert t["entry"] == 10
    assert t["confirmed"] is None
    assert t["exit_day"] == "2021-01-04"
    assert t["qty"] == 400
    assert t["fees"] == pytest.approx(22.24, abs=0.01)
    assert ledger.cash == pytest.approx(5000 + 80 - t["fees"])
    assert ledger.trades[1]["cash_before"] == ledger.cash
    assert lots(5000, 10, 2) == 400
    assert target_price(9.15, 5) == 9.61


def test_failed_exit_retries_with_capital_locked() -> None:
    m = market()
    m["opening"][3, 2] = 9
    m["auction"][4, 2] = False
    m["opening"][5, 2] = 9.6
    ledger = Ledger(m, short_rule()).run("2021-01-01", "2021-01-06")
    first, second = ledger.trades
    assert first["delay"] == 2
    assert first["exit_day"] == second["day"] == "2021-01-06"
    assert second["cash_before"] == pytest.approx(5000 + first["profit"])
    assert ledger.stats()["closed"] == 1
    assert ledger.stats()["wins"] == 0
    assert ledger.stats()["max_drawdown"] > 0


def test_unfinished_trade_marked_but_not_counted() -> None:
    m = market()
    m["close"][2, 2] = 10.6
    ledger = Ledger(m, RULES[0]).run("2021-01-01", "2021-01-03")
    stats = ledger.stats()
    assert stats["open"]
    assert stats["win_rate"] is None
    assert ledger.trades[0]["confirmed"] == "2021-01-03"
    assert ledger.last()["holding"] == m.codes[2]
    assert ledger.last()["top"] == []
    assert stats["ending_equity"] == pytest.approx(5000 + 240 - fees(4000, sell=False, pressure=1))


def test_ex_day_cannot_change_opening_sale_or_release_dividend_early() -> None:
    m = market()
    m.actions[3, 2] = Distribution(record=2, pay=5, listed=-1, cash=0.1, shares=0)
    m["factor"][3:, 2] = 1.01
    ledger = Ledger(m, short_rule()).run("2021-01-01", "2021-01-04")
    t = ledger.trades[0]
    assert t["exit_day"] == "2021-01-04"
    assert t["target"] == 10.50
    assert t["profit"] == pytest.approx(32 - t["fees"])
    assert ledger.cash == pytest.approx(5000 - t["fees"])
    assert ledger.stats()["ending_equity"] == pytest.approx(ledger.cash + 32)


def test_new_shares_cannot_be_sold_retroactively() -> None:
    m = market()
    m.actions[3, 2] = Distribution(record=2, pay=-1, listed=4, cash=0, shares=0.1)
    m["factor"][3:, 2] = 1.1
    ledger = Ledger(m, short_rule()).run("2021-01-01", "2021-01-06")
    assert [r["shares"] for r in ledger.trades[0]["sales"]] == [400, 40]
    assert ledger.trades[0]["exit_day"] == "2021-01-06"
    assert ledger.trades[1]["cash_before"] == pytest.approx(5000 + ledger.trades[0]["profit"])


def test_unknown_rights_and_intraday_suspension() -> None:
    m = market()
    m["factor"][2:, 2] = 1.10
    ledger = Ledger(m, short_rule()).run("2021-01-01", "2021-01-04")
    assert ledger.issues == ["unexplained_action:600001.SH:2021-01-03"]
    assert _halt_at_open("S:")
    assert _halt_at_open("S:09:30-13:00")
    assert not _halt_at_open("R:")
    assert not _halt_at_open("S:13:00-15:00")


def test_published_ranking_read_model_and_independent_cash_arithmetic() -> None:
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.get("/api/research/opportunities/single")
        assert response.status_code == 200
        assert len(response.content) < 500000
        assert response.json() == single_report()
    data = response.json()
    assert data["verified"] is False
    assert "fresh_oos" in data["gaps"]
    assert data["selected"]["id"] == "O"
    assert len(data["validation"]) == 18
    assert data["budget"] == 5000
    assert data["selected"]["closed"] == 24
    assert data["selected"]["wins"] == 12
    assert data["selected"]["ending_equity"] == pytest.approx(4107.93)
    cash = 5000.0
    for t in data["trades"]:
        assert t["cash_before"] == pytest.approx(cash)
        assert sorted([p["score"] for p in t["top"]], reverse=True) == [
            p["score"] for p in t["top"]
        ]
        if t["status"] == "closed":
            assert t["entry_day"] < t["exit_day"]
            assert t["qty"] % 100 == 0
            earned = sum(s["price"] * s["shares"] for s in t["sales"])
            dividends = sum(a["cash"] for a in t["distributions"])
            delta = earned + dividends - t["entry"] * t["qty"] - t["fees"]
            assert delta == pytest.approx(t["profit"])
            cash += delta
            assert t["cash_after"] == pytest.approx(cash)
    assert cash == pytest.approx(data["equity"][-1]["value"])
    first = single_page(limit=1)
    assert first["next_offset"] == 1
    day = first["trades"][0]["day"]
    assert single_page(day)["trades"] == first["trades"]
    assert day in single_page(day)["link"]
    with pytest.raises(ValueError, match="page"):
        single_page(day, offset=1)
    with pytest.raises(ValueError, match="day"):
        single_page("2100-01-01")


@pytest.mark.parametrize(
    ("study", "expected", "control", "stress"),
    [
        ("carry", (0.12209060, 0.11726092, 0.78508892), -0.42376160, 0.54471744),
        ("original", (-0.06811435, -0.06547370, -0.30937328), 0.08269858, -0.46688209),
    ],
)
def test_single_performance_includes_cash_days_and_open_positions(
    study, expected, control, stress
) -> None:
    data = single_report(study)
    row = data["selected"]
    values = np.array([q["value"] for q in data["equity"]])
    daily = np.diff(values) / values[:-1]
    years = (len(values) - 1) / 252
    assert row["annualized_return"] == pytest.approx(
        (values[-1] / data["budget"]) ** (1 / years) - 1
    )
    sharpe = np.sqrt(252) * daily.mean() / daily.std(ddof=1)
    assert row["sharpe_rf0_ddof1"] == pytest.approx(sharpe)
    assert (row["annualized_return"], row["annualized_return_calendar"], sharpe) == pytest.approx(
        expected
    )
    assert data["baseline"]["sharpe_rf0_ddof1"] == pytest.approx(control)
    assert row["stress_metrics"]["sharpe_rf0_ddof1"] == pytest.approx(stress)
    for stats in (row, data["baseline"]):
        assert stats["stress_metrics"]["annualized_return"] == pytest.approx(
            (1 + stats["stress_return"]) ** (1 / years) - 1
        )
    for variant in data["validation"]:
        assert np.isfinite(variant["sharpe_rf0_ddof1"])
        assert variant["annualized_return_calendar"] == pytest.approx(
            (1 + variant["total_return"])
            ** (
                365.25
                / int((np.datetime64(variant["end"]) - np.datetime64(variant["start"])).astype(int))
            )
            - 1
        )
    model = data["fee_model"]
    assert model["basis"] == "fixed_research"
    for t in data["trades"]:
        if t["qty"]:
            assert t["qty"] % model["buy_lot"] == 0
            assert t["qty"] == lots(t["cash_before"], t["entry"], 1)
            assert t["invested"] <= t["cash_before"]
            gross = round(t["entry"] * t["qty"], 2)
            cost = max(model["minimum_commission"], gross * model["commission_rate"])
            cost += gross * (model["transfer_rate"] + model["slippage_rate"])
            assert t["invested"] == pytest.approx(gross + round(cost, 2))
            for sale in t["sales"]:
                gross = round(sale["price"] * sale["shares"], 2)
                cost = max(model["minimum_commission"], gross * model["commission_rate"])
                cost += gross * (
                    model["transfer_rate"] + model["slippage_rate"] + model["sell_stamp_rate"]
                )
                assert sale["charge"] == round(cost, 2)


def test_frozen_reference_is_not_an_entry_or_a_new_position() -> None:
    from finboard_app.single_account_metrics import enrich_single, entry_reference

    data = single_page(day="2026-11-27", study="carry")
    assert not data["trades"]
    assert data["early"]["sharpe_rf0_ddof1"] == pytest.approx(0.66445034)
    assert data["latest"]["position"] == {
        "symbol": "000651.SZ",
        "entry_day": "2026-11-19",
        "qty": 300,
        "entry": 40.65,
        "target": 42.69,
    }
    assert data["watch"]["reference"] == {
        "basis": "if_next_open_equals_close",
        "filled": False,
        "symbol": "000651.SZ",
        "name": "格力电器",
        "entry": 40.26,
        "qty": 100,
        "fees": 9.07,
        "target": 42.28,
    }
    small = entry_reference(data["watch"]["top"][0], 4026, 5)
    assert small["qty"] == 0
    assert small["fees"] is None
    assert small["target"] is None
    assert "position" not in single_report("original")["latest"]
    with pytest.raises(ValueError, match="single_metrics_source"):
        enrich_single(data, "changed", "carry")


def test_scan_requires_complete_matching_pages_and_orders_by_score() -> None:
    from finboard_app.opportunity_ranking import RankingCache
    from finboard_backtest.single_rank import RankSignal

    cache = RankingCache()
    first = RankSignal("000001.SZ", "/a", 8, dict.fromkeys(RULES[0].weights, 0.1))
    later = RankSignal("600001.SH", "/b", 9, dict.fromkeys(RULES[0].weights, 0.9))

    def page(key: str, i: int, signals: list[RankSignal], *, bad: bool = False):
        return cache.record(key, offset=i, total=3, size=1, scanned=1, hits=signals, incomplete=bad)

    assert not page("anchor", 2, [later])["complete"]
    assert not page("anchor", 0, [first])["complete"]
    assert not page("anchor", 2, [later])["complete"]
    assert not page("changed", 1, [])["complete"]
    assert not page("anchor", 1, [])["complete"]
    # Concurrent clients revisiting page one, or a bad offset, must not erase page two.
    assert not page("anchor", 0, [first])["complete"]
    assert not page("anchor", 300, [])["complete"]
    done = page("anchor", 2, [later])
    assert done["complete"]
    assert done["matched"] == 2
    assert done["top"][0]["symbol"] == later.symbol
    assert done["top"][0]["score"] == 100
    assert not page("anchor", 1, [], bad=True)["complete"]
    assert not page("anchor", 2, [later])["complete"]
    page("key", 0, [first])
    page("key", 1, [])
    assert not page("key", 2, [first])["complete"]


def test_financial_rows_respect_announcement_revision_and_intraday_cutoffs() -> None:
    from datetime import date

    from finboard_backtest.single_financial import align_reports

    original = {
        "report_period": date(2020, 9, 30),
        "announcement_date": "2020-11-01",
        "available_at": "2020-11-01T00:00:00+08:00",
        "roe_q": 0.03,
        "revenue_yoy": 0.1,
        "net_profit_yoy": 0.2,
        "eps": 0.1,
        "operating_cash_flow_per_share": 0.3,
        "debt_to_assets": 0.4,
    }
    update = {**original, "available_at": "2020-11-03T17:00:01+08:00", "roe_q": 0.04}
    days = np.arange("2020-11-01", "2020-11-06", dtype="datetime64[D]")
    v = align_reports(days, [update, original, original])
    assert np.isnan(v[0, 0])
    assert v[1, 0] == v[2, 0] == 0.03
    assert v[3, 0] == 0.04
    assert v[1, 3] == pytest.approx(3)
    conflicting = align_reports(days, [update, original, {**update, "roe_q": 0.18}])
    assert np.isnan(conflicting[3]).all()
    np.testing.assert_array_equal(conflicting[:3], v[:3])


def test_screened_day_does_not_restate_confirmed_target_for_later_dividend() -> None:
    order = single_page("2024-09-24")["trades"][0]
    assert order["pool"] == 838
    assert order["initial_target"] == order["target"] == 9.98
    assert order["confirmed"] == "2024-09-27"
    assert order["distributions"][0]["day"] == "2024-09-30"
    assert order["profit"] == pytest.approx(459.92)


def test_weighted_midrank_ties_are_exact_even_when_floats_differ() -> None:
    from finboard_backtest.single_rank import rank_order

    almost = np.nextafter(50.0, 100.0)
    pts = np.array([[almost, 0], [25, 25], [0, 51]])
    assert rank_order(pts, np.array(["C", "A", "B"])).tolist() == [2, 1, 0]
    top = single_page("2024-09-30")["trades"][0]["top"]
    assert top[1]["score"] == top[2]["score"]
    assert top[1]["symbol"] < top[2]["symbol"]


def test_previous_year_label_excludes_a_pending_trade_and_future_data() -> None:
    from finboard_backtest.single_learning import historical_label, learning

    m = market()
    assert historical_label(m, short_rule(), 0, 2, 3) == ("open", None)
    m["opening"][3, 2] = 10.8
    assert historical_label(m, short_rule(), 0, 2, 3) == ("open", None)
    state, ret = historical_label(m, short_rule(), 0, 2, 4)
    assert state == "closed"
    assert ret is not None
    assert ret > 0
    with pytest.raises(ValueError, match="locked"):
        learning(m)


def test_ridge_balances_signal_days_and_keeps_intercept_unpenalized() -> None:
    from finboard_backtest.single_learning import ridge

    coef = ridge([np.zeros((1, 2)), np.zeros((5, 2))], [np.array([0.1]), np.full(5, -0.7)])
    np.testing.assert_allclose(coef[0], [0.5, -0.05])
    np.testing.assert_allclose(coef[1:], 0)
    with pytest.raises(ValueError, match="training"):
        ridge([], [])


def test_carry_uses_only_three_preceding_years_of_verified_cash() -> None:
    from finboard_backtest.single_durability import minimum_yield

    m = market()
    days = np.arange("2015-01-01", "2019-01-01", dtype="datetime64[D]")
    price = np.full((len(days), 3), 0.04)
    x = Market(days, m.codes, {"yield_ttm": price}, {})
    for i in (100, 500, 900):
        for j in (0, 1):
            x.actions[i, j] = Distribution(i - 1, i, -1, 0.12, 0)
    price[364, 1] = 0.025
    price[1096:] = 0.99
    x.actions[1100, 2] = Distribution(1099, 1100, -1, 0.99, 0)
    np.testing.assert_allclose(minimum_yield(x, 2018), [0.04, 0.025, 0])
    with pytest.raises(ValueError, match="missing_years"):
        minimum_yield(x, 2017)


@pytest.mark.parametrize(
    ("change", "end", "extended"), [("same", 7, 2), ("other", 3, 0), ("target", 3, 0)]
)
def test_extension_never_resets_target_or_counts_an_extra_win(change, end, extended) -> None:
    from finboard_backtest.single_durability import Durable

    class Fixture(Durable):
        def _rank(self, i, budget):
            sid = 1 if change == "other" and i > 0 else 2
            return sid, 3, [{"symbol": self.market.codes[sid]}]

    m = market()
    if change == "target":
        m["close"][2, 2] = 10.6
    led = Fixture(m, short_rule(), extend=True)
    for i in range(end + 1):
        led.step(i)
    trade = led.trades[0]
    assert len(trade.get("extensions", [])) == extended
    assert trade["exit_day"] == str(m.days[end])
    assert trade["target"] == 10.50
    assert len(trade["sales"]) == 1
    assert led.stats()["closed"] == 1
    assert trade["fees"] == fees(4000, sell=False, pressure=1) + fees(4000, sell=True, pressure=1)


def test_carry_web_report_keeps_early_balance_and_unclosed_position() -> None:
    app = FastAPI()
    app.include_router(router)
    route = "/api/research/opportunities/single"
    with TestClient(app) as client:
        answer = client.get(route, params={"study": "carry"})
        assert answer.status_code == 200
        assert len(answer.content) < 500000
        assert client.get(route, params={"study": "guess"}).status_code == 422
    d = answer.json()
    assert d["verified"] is False
    assert d["historical_passed"] is False
    assert d["watch"]["day"] == d["latest"]["day"] == "2026-11-27"
    assert d["watch"]["empty_start"] is True
    assert d["watch"]["pool"] == 102
    assert len(d["watch"]["top"]) == 3
    assert d["latest"]["holding"] == d["trades"][-1]["top"][0]["symbol"]
    assert d["selected"]["open"] is True
    assert d["early"]["ending_equity"] == single_page("2023-12-29", study="carry")["closing_equity"]
    assert d["selected"]["wins"] == 51
    assert d["selected"]["closed"] == 79
    assert d["paired"]["paired"] == 77
    closed = [t for t in d["trades"] if t["status"] == "closed"]
    assert sum(t["profit"] > 0 for t in closed) == 51
    for t in d["trades"]:
        assert len(t.get("extensions", [])) <= 2
        assert t["top"][0]["score"] == pytest.approx(sum(t["top"][0]["parts"]), abs=3e-6)
        for extension in t.get("extensions", []):
            assert extension["symbol"] == t["top"][0]["symbol"]
            assert extension["day"] > t["entry_day"]
    pending = d["trades"][-1]
    cash = 5000 + sum(t["profit"] for t in closed)
    assert pending["cash_before"] == pytest.approx(cash)
    assert pending["profit"] is None
    assert pending["distributions"] == []
    final = cash - pending["invested"] + pending["qty"] * 40.26
    assert final == pytest.approx(d["selected"]["ending_equity"])
    assert final == pytest.approx(13414.74)
    assert "study=carry" in single_page(study="carry")["link"]
    assert single_page(study="carry", limit=1)["outcomes"] == {
        "closed": 79,
        "symbols": 18,
        "confirmed": 33,
        "confirmed_in_first_period": 26,
        "net_at_least_target": 17,
        "extended": 29,
    }
    with pytest.raises(ValueError, match="invalid_study"):
        single_page(study="../original")


def test_local_dividend_ranking_requires_five_matches_across_whole_pool() -> None:
    from finboard_app.opportunity_ranking import RankingCache
    from finboard_backtest.single_durability import income_rule
    from finboard_backtest.single_rank import RankSignal

    rule = income_rule()
    cache = RankingCache(rule, policy="D", minimum=5)
    cols = [RankSignal(str(j), "/", 2.0, dict.fromkeys(rule.weights, float(j))) for j in range(5)]
    small = cache.record("few", offset=0, total=4, size=80, scanned=4, hits=cols[:4])
    assert small["complete"]
    assert small["matched"] == 4
    assert small["top"] == []
    first = cache.record("all", offset=0, total=81, size=80, scanned=80, hits=cols[:4])
    assert not first["complete"]
    last = cache.record("all", offset=80, total=81, size=80, scanned=1, hits=cols[4:])
    assert last["complete"]
    # Reproducing the archive must also preserve JSON field order.
    assert list(last["top"][0]) == list(single_report("carry")["watch"]["top"][0])
    assert last["top"][0]["symbol"] == "4"
    assert last["top"][0]["score"] == 100


def test_carry_route_rejects_unanchored_continuations_and_custom_parameters() -> None:
    from finboard_api.deps import get_db_session

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db_session] = object
    with TestClient(app) as client:
        for req in [
            {"offset": 80},
            {"offset": 1, "as_of": "2026-11-27", "releases": ["A", "B", "C", "D"]},
            {"budget": 6000},
            {"symbols": ["000001.SZ"]},
            {"releases": ["A", "B", "C", "C"]},
        ]:
            assert (
                client.post("/api/research/opportunities/carry-scan", json=req).status_code == 422
            )
