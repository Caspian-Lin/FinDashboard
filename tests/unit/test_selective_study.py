"""Selection abstention, independent check of the archived ledgers, and read-only pages."""

from __future__ import annotations

import hashlib
import itertools
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from scripts.selective_extremes import concentration, consistent, severe, washouts
from scripts.selective_filters import neighbors, sector_strength, thrust
from scripts.selective_study import (
    LABELS,
    account,
    build,
    contrast,
    gates,
    metrics,
    peer_flags,
    wilson,
)

from finboard_app.opportunity_study import single_page
from finboard_backtest.large_move import END, START, Pool
from finboard_backtest.single_market import Market


def panel() -> Market:
    days = np.arange("2019-09-01", "2020-02-12", dtype="datetime64[D]")
    days[-1] = np.datetime64(END)
    codes = [f"{600000 + j}.SH" for j in range(13)]
    shape = (len(days), len(codes))
    values = {
        key: np.full(shape, value, dtype=float)
        for key, value in {
            "close": 10,
            "opening": 10,
            "high": 10.01,
            "low": 9.95,
            "factor": 1,
            "turnover": 0.02,
            "cap": 5e9,
            "recovery": 0.75,
            "up": 11,
            "down": 9,
        }.items()
    }
    for k in ("eligible", "tradable", "auction"):
        values[k] = np.ones(shape, dtype=bool)
    return Market(days, codes, values, {})


def test_boundaries_exclude_todays_breadth_and_require_real_recovery() -> None:
    widths = [0.10] + [0.2] * 14
    now = {"breadth": 0.50, "median": 0.015, "rising": 0.80}
    assert gates(widths, now) == (True, False, True)
    widths[-1] = 0.15
    assert gates(widths, now) == (True, True, True)
    assert gates([0.51] * 15, now) == (False, False, False)
    assert gates(widths, {**now, "rising": 0.59}) == (False, False, False)
    assert gates(widths, {**now, "median": 0.0149}) == (True, False, True)


def test_leave_one_out_industry_confirmation_and_prior_cap() -> None:
    m = panel()
    i = 88
    group = np.ones(len(m.codes), dtype=int)
    m["close"][i, :9] = 11
    m["close"][i - 6, 1:4] = 9
    m["cap"][i - 1, 1:4] = 7e9
    assert peer_flags(m, group, m["close"], i, 0) == (True, True)
    m["close"][i, 0] = 1
    m["cap"][i, 4:] = 8e9
    assert peer_flags(m, group, m["close"], i, 0) == (True, True)
    m["close"][i - 6, 1:4] = 11
    assert peer_flags(m, group, m["close"], i, 0) == (True, False)
    m["close"][i, 8] = 10
    assert peer_flags(m, group, m["close"], i, 0) == (False, False)
    m["eligible"][i, 10:] = False
    assert peer_flags(m, group, m["close"], i, 0) == (False, False)


def test_warmup_and_cooldown_and_future_mutation() -> None:
    m = panel()
    i = int(m.days.searchsorted(np.datetime64(START)))
    fake = Pool(np.array([0]), np.ones((1, 5)))
    days = dict.fromkeys((i - 1, i, i + 1, i + 20, i + 21), fake)
    industry = {c[:6]: 31 for c in m.codes}
    boards = ["sse_main"] * len(m.codes)
    for j in (i, i + 1, i + 20, i + 21):
        m["close"][j] = m["close"][j - 1] * 1.04
    book, states = build(m, boards, industry, {("V", False): days}, {i: fake})
    assert min(states) == i
    assert list(book["X"]) == [i, i + 21]
    assert list(book["A"]) == [i]
    for mat in m.data.values():
        mat[i + 1 :] = mat[i]
    changed, after = build(m, boards, industry, {("V", False): days}, {i: fake})
    assert states[i] == after[i]
    for k in LABELS:
        assert (i in book[k]) == (i in changed[k])


def test_flat_cash_does_not_invent_forecasts_or_wins() -> None:
    m = panel()
    a = account(m, {})
    a.run(START, END)
    stats = metrics(a)
    assert stats["net_20_rate"] is None
    assert stats["profit_wilson"] is None
    assert stats["net_20_month_ci"] is None
    assert stats["invested_days"] == 0
    assert stats["ending_equity"] == 50000
    assert stats["max_drawdown"] == 0
    assert contrast({}, {})["paired"] == 0
    assert wilson(10, 33) == pytest.approx([0.1738, 0.4734], abs=0.0001)


def test_fixed_evidence_is_paged_and_reconciles_to_prior_trades() -> None:
    page = single_page(study="selective", limit=2)
    assert page["next_offset"] == 2
    assert page["verified"] is False
    assert page["primary"] == "A"
    assert page["reference"] == "B"
    assert [r["id"] for r in page["records"]] == ["B", "A"]
    with pytest.raises(ValueError, match="frozen"):
        single_page(study="selective", day=END)
    report = single_page(study="selective", limit=10)
    assert report["total"] == len(LABELS)
    while report["next_offset"] is not None:
        more = single_page(study="selective", offset=report["next_offset"], limit=10)
        report["records"].extend(more["records"])
        report["next_offset"] = more["next_offset"]
    folder = Path("docs/research/rounds/2026-12-18-selective")
    assert [r["id"] for r in report["records"]] == list(LABELS)
    for r in report["records"]:
        raw = (folder / f"{r['id']}.json").read_text(encoding="utf8")
        assert hashlib.sha256(raw.encode()).hexdigest() == r["ledger_sha256"]
        evidence = json.loads(raw)
        t = r["account"]
        assert evidence["equity"][-1]["value"] == t["ending_equity"]
        assert t["total_return"] == pytest.approx(t["ending_equity"] / 50000 - 1)
        closed = [tx for tx in evidence["trades"] if tx["status"] == "closed"]
        assert len(closed) == t["completed"]
        assert sum(x["profit"] > 0 for x in closed) == t["profitable"]
        assert sum(x["net"] >= 0.2 for x in closed) == t["net_20"]
        assert sum(x["profit"] >= 10_000 for x in closed) == t["gain_10000"]
        old = r["original_trades"]
        if r["id"] == "H":
            assert old is None
            assert r["overlap_reference"] == "Q"
            assert r["overlap"]["paired"] == 66
            assert r["sessions"] == 120
        else:
            for name, n in [("completed", 33), ("profitable", 14), ("net_20", 10)]:
                assert old["eligible"][name] + old["excluded"][name] == n
        for prev, now in itertools.pairwise(closed):
            assert now["day"] >= prev["exit_day"]
        for tx in closed:
            assert tx["qty"] % 100 == 0
            assert tx["qty"] >= 100
            assert tx["invested"] <= min(50_000, tx["cash_before"])
            assert START <= tx["day"] < tx["entry_day"] <= tx["exit_signal"] < tx["exit_day"] <= END
            assert tx["day"] in evidence["signal_states"]
        if r["id"] == "B":
            assert t["completed"] == 33
            assert t["net_20"] == 10
            assert t["profitable"] == 14
            assert t["gain_10000"] == 9


def test_no_future_labels_or_same_week_duplicates() -> None:
    days = np.arange("2020-01-01", "2021-01-01", dtype="datetime64[D]")
    i = 211
    features = np.zeros((len(days), 7))
    rows = {
        j: {
            "status": "closed",
            "exit_day": str(days[j + 61]),
            "issues": [],
            "invested": 100,
            "profit": 21,
        }
        for j in range(0, i - 60, 5)
    }
    rows[4] = {**rows[0], "profit": -10}
    check = neighbors(days, features, rows, 0, i)
    assert check == {"count": 30, "hits": 29, "wins": 29, "allow": True}
    # An exit on the deciding day is excluded. An earlier signal can settle late.
    rows[145]["exit_day"] = str(days[i])
    rows[150]["exit_day"] = str(days[i - 1])
    rows[i] = {}
    assert neighbors(days, features, rows, 0, i)["allow"] is False
    rows[145]["exit_day"] = str(days[i - 1])
    assert neighbors(days, features, rows, 0, i) == check
    rows[145]["issues"] = ["pending"]
    assert neighbors(days, features, rows, 0, i)["count"] == 29


def test_concentration_resets_on_occurrence_and_never_reads_deciding_flows() -> None:
    m = panel()
    p = Pool(np.array([0]), np.ones((1, 5)))
    data = {m.codes[0]: {str(d).replace("-", ""): Decimal(1) for d in m.days}}
    first = 11
    book = dict.fromkeys([first + 59, first + 60, first + 121], p)
    data[m.codes[0]][str(m.days[first + 121]).replace("-", "")] = Decimal(-100)
    result, details, before = concentration(m, book, first, data)
    assert list(result["B1"]) == [first + 121]
    assert details["B1"][first + 121]["absent_sessions"] == 60
    assert before["B2"] == 0
    assert before["B3"] == 3
    assert list(result["B3"]) == [first + 59, first + 121]
    assert not consistent(
        {"s": {str(n): Decimal(1 if n < 6 else -2) for n in range(10)}},
        "s",
        [str(n) for n in range(10)],
    )
    with pytest.raises(ValueError, match="flow_window"):
        consistent(data, m.codes[0], [])


def test_washout_rankings_share_universe_and_exclude_unaffordable_leader() -> None:
    m = panel()
    for k, v in {"pe": 10.0, "pb": 1.0, "risk": 0.02, "yield_ttm": 0.03}.items():
        m.data[k] = np.full_like(m["close"], v)
    i = 85
    m["cap"][i, :3] = 2e10
    m["close"][i] = 10.5
    m["risk"][i, :3] = [0.05, 0.01, 0.005]
    m["yield_ttm"][i, :3] = [0, 0.02, 0.10]
    m["close"][i, 2] = 501
    m["up"][i, 2] = 550
    m["high"][i - 20, 0] = 13
    state = {"low_10": 0.10, "rising": 0.90, "median": 0.02}
    boards = ["sse_main"] * len(m.codes)
    q, r, count = washouts(m, boards, {i: state, i + 1: state, i + 61: state})
    assert count == 1
    assert np.array_equal(q[i].ids, r[i].ids)
    assert len(q[i].ids) == 3
    defense = account(m, q, key="W1")._pick(i)
    rebound = account(m, r, key="W2")._pick(i)
    assert defense is not None
    assert defense[:2] == (1, 2)
    assert rebound is not None
    assert rebound[:2] == (0, 2)
    assert not severe({**state, "median": 0.01999})


def test_market_thrust_and_sector_never_count_self() -> None:
    assert thrust([0.3] + [0.56] * 19, 0.60, 0.65)
    assert not thrust([0.3] + [0.56] * 20, 0.60, 0.65)
    groups = np.zeros(11, dtype=int)
    ok = np.ones(11, dtype=bool)
    ret = np.full(11, 0.04)
    assert sector_strength(groups, 0, ok, ret, ret, 0.0)
    ok[-1] = False
    assert not sector_strength(groups, 0, ok, ret, ret, 0.0)


def test_single_page_rejects_changed_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "read_text", lambda self, encoding: "{}")
    with pytest.raises(ValueError, match="selective_checksum"):
        single_page(study="selective")


def test_signal_filter_precedes_ledger_and_files_match_across_methods() -> None:
    folder = Path("docs/research/rounds/2026-12-18-selective")

    def ledger(k: str) -> dict[str, Any]:
        artifact: dict[str, Any] = json.loads((folder / f"{k}.json").read_text(encoding="utf8"))
        return artifact

    b = ledger("B")
    days = [x["day"] for x in b["equity"]]
    pool = b["signal_states"]
    rare = ledger("B1")
    assert sorted(rare["signal_states"]) == [
        d
        for i, d in enumerate(days)
        if d in pool and i >= 60 and not pool.keys() & set(days[i - 60 : i])
    ]
    assert ledger("Q")["signal_states"] == ledger("H")["signal_states"]
    assert ledger("W1")["signal_states"] == ledger("W2")["signal_states"]
    low = single_page(study="selective", offset=20)["records"][0]
    assert low["id"] == "B1"
    assert low["subset_diagnostic"]["fraction"] == pytest.approx(0.170106, abs=1e-6)
    assert low["account"]["completed"] == 8
    assert low["account"]["net_20"] == 4
    assert low["account"]["skipped"] == 1
    assert low["recent"]["completed"] == 2
    assert low["recent"]["profitable"] == 0
    assert low["underwater"]["sessions_since_high"] == 742
    assert low["underwater"]["current_drawdown"] == pytest.approx(low["account"]["max_drawdown"])
