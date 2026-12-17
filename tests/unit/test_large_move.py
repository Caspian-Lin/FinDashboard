"""#653. Aggressive screens, quantity limits and isolated historical evidence."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from scripts.large_move_flow import accumulation, estimate, load_flows

from finboard_app.opportunity_study import single_page
from finboard_backtest.large_move import Account, Pool, quantity, rule_for, screens
from finboard_backtest.large_move_market import GrowthSample, industry_map
from finboard_backtest.opportunity_data import Sample
from finboard_backtest.single_account import fees
from finboard_backtest.single_market import Market
from finboard_data.releases import ReleasedInstrument


def tape() -> Market:
    days = np.arange("2019-11-01", "2020-04-30", dtype="datetime64[D]")
    codes = ["600001.SH", "000002.SZ", "300001.SZ", "688001.SH"]
    shape = (len(days), len(codes))
    data = {
        k: np.full(shape, v, dtype=float)
        for k, v in {
            "opening": 10,
            "close": 10,
            "high": 10.1,
            "low": 9.6,
            "up": 11,
            "down": 9,
            "factor": 1,
            "cap": 8e9,
            "turnover": 0.02,
            "recovery": 0.8,
        }.items()
    }
    for key in ("auction", "tradable", "eligible"):
        data[key] = np.ones(shape, dtype=bool)
    return Market(days, codes, data, {})


def test_growth_board_is_explicit_and_does_not_expand_original_screen() -> None:
    item = Mock(spec=ReleasedInstrument, listing_board="star", ready=True)
    item.market = Mock(value="a_share")
    item.instrument_type = Mock(value="stock")
    with pytest.raises(ValueError, match="main_board_only"):
        Sample._check_stock(item)
    GrowthSample._check_stock(item)
    item.instrument_type.value = "index"
    with pytest.raises(ValueError, match="ineligible"):
        GrowthSample._check_stock(item)


def test_minimum_order_and_cash_including_commission() -> None:
    assert quantity(5000, 25, 1, star=True) == 0
    assert quantity(5000, 24.90, 1, star=True) == 200
    assert quantity(5000, 18.60, 1, star=True) == 268
    assert quantity(5000, 18.60, 1, star=False) == 200
    for quote in (3.41, 12.0, 22.37, 24.95):
        qty = quantity(5000, quote, 2, star=True)
        if qty:
            assert qty >= 200
            assert (
                round(qty * quote + fees(round(qty * quote, 2), sell=False, pressure=2), 2) <= 5000
            )
        more = round(max(qty + 1, 200) * quote, 2)
        assert round(more + fees(more, sell=False, pressure=2), 2) > 5000


def test_pressure_precedes_breakout_and_pool_respects_industry_and_time() -> None:
    m = tape()
    boards = ["sse_main", "szse_main", "chinext", "star"]
    groups = {"600001": 39, "000002": 31}
    i = 80
    m["close"][i] = 10.5
    m["high"][i] = 10.6
    m["turnover"][i] = 0.04
    m["close"][i + 3] = 10.35
    m["high"][i + 3] = 10.4
    m["recovery"][:i, 1] = 0.5
    b = screens(m, boards, groups)
    for key, ids in [("M", [0]), ("T", [0]), ("G", [2]), ("S", [3])]:
        assert b[key, False][i].ids.tolist() == ids
    assert b["M", True][i].ids.tolist() == [0, 1]
    assert b["P", False][i + 3].ids.tolist() == [0]
    for v in m.data.values():
        v[i + 1 :] = 0
    again = screens(m, boards, groups)
    for key in ("M", "T", "G", "S"):
        np.testing.assert_array_equal(b[key, False][i].fields, again[key, False][i].fields)
    m["recovery"][:i] = 0.5
    assert i not in screens(m, boards, groups)["M", False]


def test_plateauing_prices_do_not_leak_the_breakout_into_prior_strength() -> None:
    m = tape()
    i = 80
    boards = ["sse_main", "szse_main", "chinext", "star"]
    m["close"][i - 1] = 8
    m["close"][i] = 10.4
    m["high"][i] = 10.5
    m["turnover"][i] = 0.04
    m["recovery"][i - 5 : i] = 0.89
    day = screens(m, boards, {"000002": 31, "600001": 39})
    assert day["V", False][i].ids.tolist() == [1]
    m["recovery"][i - 5 : i] = 0.8
    day = screens(m, boards, {"000002": 31, "600001": 39})
    assert i not in day["V", False]
    assert day["V", True][i].ids.tolist() == [1]


def account(m: Market) -> Account:
    return Account(
        m,
        rule_for("M"),
        pools={0: Pool(np.array([0, 1]), np.array([[1.0, 1, 1, 1, 1], [2.0, 2, 2, 2, 2]]))},
    )


def test_touch_confirmation_and_failed_sale_do_not_imply_realized_20_percent() -> None:
    m = tape()
    m["high"][1:4, 1] = 12.2
    m["close"][1, 1] = 12.1
    m["close"][3, 1] = 12.1
    m["auction"][4, 1] = False
    m["opening"][5, 1] = 11.8
    a = account(m)
    for i in range(6):
        a.step(i)
    t = a.trades[0]
    assert t["top"][0]["symbol"] == "000002.SZ"
    assert t["touch"] == str(m.days[2])
    assert t["confirmed_day"] == 3
    assert t["reason"] == "target"
    assert t["exit_day"] == str(m.days[5])
    assert t["delay"] == 1
    assert 0 < t["net"] < 0.20


def test_entry_close_can_only_stop_at_a_later_open() -> None:
    m = tape()
    m["close"][1, 1] = 9.2
    m["opening"][2, 1] = 9.05
    a = account(m)
    a.step(0)
    a.step(1)
    t = a.trades[0]
    assert t["status"] == "open"
    assert t["stop"] == t["entry_day"]
    a.step(2)
    assert t["exit_day"] == str(m.days[2])
    assert t["net"] < -0.08
    a.cash = 15000
    a.spend_cap = 5000
    assert a._buy_quantity(0, 10) == 400
    a.cash = 2000
    assert a._buy_quantity(0, 10) == 100


def test_report_is_paged_and_matches_each_primary_ledger(tmp_path: Path) -> None:
    page = single_page(study="large_move", limit=2)
    assert page["verified"] is False
    assert page["next_offset"] == 2
    assert page["total"] == 7
    with pytest.raises(ValueError, match="frozen"):
        single_page(study="large_move", day="2026-11-27")
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"invalid")
    with pytest.raises(ValueError, match="industry_pdf"):
        industry_map(bad)
    folder = Path("docs/research/rounds/2026-12-18-large-move")
    for r in single_page(study="large_move", limit=10)["records"]:
        archive = (folder / f"{r['id']}.json").read_text(encoding="utf8")
        assert hashlib.sha256(archive.encode()).hexdigest() == r["ledger_sha256"]
        evidence = json.loads(archive)
        stats = r["account"]
        closed = [t for t in evidence["trades"] if t["status"] == "closed"]
        assert len(closed) == stats["completed"]
        assert sum(t["profit"] > 0 for t in closed) == stats["profitable"]
        assert sum(t["net"] >= 0.2 for t in closed) == stats["net_20"]
        assert sum(bool(t.get("touch")) for t in closed) == stats["touched"]
        assert sum(bool(t["confirmed"]) for t in closed) == stats["confirmed"]
        assert evidence["equity"][-1]["value"] == stats["ending_equity"]
        assert stats["confirmed_in_20"] <= stats["confirmed"] <= stats["touched"]
        for t in evidence["trades"]:
            if t["qty"]:
                assert t["qty"] == quantity(t["cash_before"], t["entry"], 1, star=r["id"] == "S")
                assert t["invested"] <= t["cash_before"]
                assert t["day"] < t["entry_day"]
            if t["exit_day"]:
                assert t["entry_day"] <= t["exit_signal"] < t["exit_day"]
        if r["id"] in {"S", "T", "V"}:
            extra = r["large_orders"]
            flow_ledger = (folder / f"{r['id']}-flow.json").read_text(encoding="utf8")
            assert hashlib.sha256(flow_ledger.encode()).hexdigest() == extra["ledger_sha256"]
            history = json.loads(flow_ledger)
            done = [t for t in history["trades"] if t["status"] == "closed"]
            assert extra["account"]["completed"] == len(done)
            assert extra["account"]["net_20"] == sum(t["net"] >= 0.2 for t in done)
            assert all(t["invested"] <= min(5000, t["cash_before"]) for t in done)
            assert extra["counts"]["eligible"] >= extra["counts"]["passed"]
            assert extra["account"]["ending_equity"] == history["equity"][-1]["value"]
        else:
            assert "large_orders" not in r
        if r["id"] == "S":
            assert stats["net_20"] == 13
            assert r["capped"]["net_20"] == 8
            assert r["min_lot_above_budget"] == 16
        if r["id"] == "V":
            assert r["watch"]["symbol"] == "603993.SH"
            assert r["watch"]["flat_open_only"]["filled"] is False


def test_flow_requires_complete_prior_window_and_accumulation_on_down_days(tmp_path: Path) -> None:
    m = tape()
    i = 42
    m["close"][i - 11 : i, 0] = [10, 9, 8, 7, 6, 5, 6, 7, 8, 9, 10]
    code = m.codes[0]
    dates = [str(dt).replace("-", "") for dt in m.days[i - 10 : i]]
    path = tmp_path / f"{code}.json"
    rows = [[code, d, 5, 3, 1, 0] for d in dates]
    plan = {code: dates}
    with pytest.raises(FileNotFoundError):
        load_flows(plan, tmp_path)
    path.write_text(json.dumps([*rows, rows[0]]))
    with pytest.raises(ValueError, match="large_flow_key"):
        load_flows(plan, tmp_path)
    path.write_text(json.dumps(rows))
    data, counts = load_flows(plan, tmp_path)
    assert counts["available"] == 10
    assert accumulation(m, i, 0, data)
    data[code][str(m.days[i]).replace("-", "")] = Decimal("-1e7")
    assert accumulation(m, i, 0, data)
    for d in dates[:3]:
        data[code][d] = Decimal("-0.1")
    assert not accumulation(m, i, 0, data)
    del data[code][dates[-1]]
    assert accumulation(m, i, 0, data) is None
    rows[0][2] = -1
    path.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="large_flow_amount"):
        load_flows(plan, tmp_path)


def test_estimate_uses_only_paths_ending_strictly_before_the_decision() -> None:
    source = tape()
    count = 530
    m = Market(
        np.arange("2020-01-01", "2022-01-01", dtype="datetime64[D]")[:count],
        source.codes,
        {k: np.repeat(v[:1], count, axis=0) for k, v in source.data.items()},
        {},
    )
    sample = Pool(np.array([3]), np.ones((1, 5)))
    key = ("S", False)
    # 50 earlier entries span more than 12 months. Today's maturity is still invisible.
    yesterday = count - 62
    picks = [*range(20, 412, 8), yesterday, yesterday + 1, count - 1]
    book = {key: dict.fromkeys(picks, sample)}
    m["close"][yesterday + 60, 3] = 15
    m["close"][-1, 3] = 20
    result = estimate(m, "S", book)
    assert result["estimates"] == 1
    assert result["last"]["mature"] == 50
    assert result["last"]["estimate"] == pytest.approx(0.01)
    m["close"][-1, 3] = 10
    assert estimate(m, "S", book) == result
    del book[key][yesterday]
    assert estimate(m, "S", book)["estimates"] == 0


def test_larger_balance_reprices_minimum_lot_and_performance() -> None:
    from scripts.large_move_capital import CAPITAL, accessibility
    from scripts.large_move_study import account as make_account
    from scripts.large_move_study import summary

    m = tape()
    m["close"][:, 3] = 100.0
    m["opening"][:, 3] = 100.0
    m["up"][:, 3] = 120.0
    m["down"][:, 3] = 80.0
    book = {("S", False): {0: Pool(np.array([3]), np.ones((1, 5)))}}
    assert accessibility(m, book, "S") == {
        "extra_symbol_days": 1,
        "additional_days": 1,
        "common_days": 0,
        "changed_top": 0,
    }
    a = make_account(m, "S", book, capital=CAPITAL)
    a.spend_cap = CAPITAL
    for i in range(65):
        a.step(i)
    assert a.trades[0]["qty"] == 499
    assert a.trades[0]["cash_before"] == 50_000
    report = summary(a)
    ret = a.trades[0]["profit"] / 50_000
    assert report["total_return"] == pytest.approx(ret)
    assert a.stats()["by_year"]["2019"]["return"] == pytest.approx(
        a.equity[60]["value"] / 50_000 - 1
    )
    assert -0.03 < report["annualized_return"] < 0
    assert report["max_drawdown"] == pytest.approx(-ret)


def test_larger_budget_report_matches_repriced_trades_and_fees() -> None:
    folder = Path("docs/research/rounds/2026-12-18-large-move/50k")
    for r in single_page(study="large_move", limit=10)["records"]:
        large = r["capital_50000"]
        assert large["id"] == r["id"]
        for suffix in ("", "-flow") if "large_orders" in large else ("",):
            section = large["large_orders"] if suffix else large
            stats = section["account" if suffix else "capped"]
            text = (folder / f"{r['id']}{suffix}.json").read_text(encoding="utf8")
            assert hashlib.sha256(text.encode()).hexdigest() == section["ledger_sha256"]
            book = json.loads(text)
            assert book["trades"][0]["cash_before"] == 50_000
            assert stats["ending_equity"] == book["equity"][-1]["value"]
            assert stats["total_return"] == pytest.approx(stats["ending_equity"] / 50_000 - 1)
            done = [t for t in book["trades"] if t["status"] == "closed"]
            assert stats["completed"] == len(done)
            assert stats["net_20"] == sum(t["net"] >= 0.2 for t in done)
            for t in book["trades"]:
                if t["qty"]:
                    budget = min(50_000, t["cash_before"])
                    assert t["invested"] <= budget
                    assert t["qty"] == quantity(budget, t["entry"], 1, star=r["id"] == "S")
