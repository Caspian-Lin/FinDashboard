"""Fixed account histories, calendar edges and missing benchmark evidence."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from finboard_app.cash_reference import cash_returns
from finboard_app.period_performance import Benchmark, backtest_performance, period_performance
from finboard_persistence.models import BacktestRunModel


def test_continuous_account_uses_previous_year_end_and_real_opportunity_cost():
    days = [date.fromisoformat(day) for day in ("2023-12-28", "2023-12-29", "2024-01-02", "2024-01-03")]
    curve = list(zip(days, map(Decimal, (100, 140, 133, 126)), strict=True))
    prices = dict(zip(days, map(Decimal, (100, 125, 130, 150)), strict=True))
    report = period_performance(curve, Decimal(100), days[0], days[-1], Benchmark("test", prices))
    first, second = report["years"]
    assert first["net_return"] == pytest.approx(0.4)
    assert second["anchor_date"] == "2023-12-29"
    assert second["observed_start"] == "2024-01-02"
    assert second["net_return"] == pytest.approx(-0.10)
    assert second["benchmark_return"] == pytest.approx(0.20)
    assert second["excess_return"] == pytest.approx(-0.30)
    assert second["max_drawdown"] == pytest.approx(0.10)
    assert second["cash_returns"] == cash_returns(days[1], days[-1])
    assert report["period"]["net_return"] == pytest.approx(0.26)
    assert report["trailing_12m"]["reason"] == "short_history"
    assert report["previous_12m"]["reason"] == "short_history"


def test_recent_windows_are_adjacent_even_on_leap_day_and_stop_at_last_valuation():
    start, end = date(2022, 2, 27), date(2024, 2, 29)
    curve = [(start + timedelta(days=i), Decimal(5000 + i)) for i in range((end - start).days + 1)]
    data = period_performance(
        curve, Decimal(5000), start, date(2024, 3, 31), Benchmark(None, {}), yearly=False,
    )
    assert data["period"]["observed_end"] == "2024-02-29"
    previous, recent = data["previous_12m"], data["trailing_12m"]
    assert recent["observed_end"] == "2024-02-29"
    assert recent["anchor_date"] == previous["observed_end"] == "2023-02-28"
    assert previous["anchor_date"] == "2022-02-28"
    assert previous["observations"] == 365
    assert recent["observations"] == 366
    assert recent["benchmark_return"] is None
    assert recent["excess_return"] is None
    assert data["years"] == []
    cropped = period_performance(curve, Decimal(5000), date(2023, 4, 1), end, Benchmark(None, {}))
    assert cropped["trailing_12m"]["reason"] == "short_history"


@pytest.mark.parametrize(("year", "key"), [(2024, "trailing_12m"), (2025, "previous_12m")])
def test_review_starting_on_first_valuation_after_new_year_is_not_short(year, key):
    first, end = date(2024, 1, 2), date(year, 12, 31)
    curve = [(date(2023, 12, 29), Decimal(1000))]
    curve.extend(
        (first + timedelta(days=i), Decimal(1001 + i))
        for i in range((end - first).days + 1) if (first + timedelta(days=i)).weekday() < 5
    )
    row = period_performance(curve, Decimal(1000), first, end, Benchmark(None, {}))[key]
    assert row["status"] == "completed"
    assert row["anchor_date"] == "2023-12-29"
    assert row["observed_start"] == "2024-01-02"
    assert row["observed_end"] == "2024-12-31"
    cropped = period_performance(curve, Decimal(1000), date(2024, 1, 3), end, Benchmark(None, {}))
    assert cropped[key]["reason"] == "short_history"
    no_anchor = period_performance(curve[1:], Decimal(1000), first, end, Benchmark(None, {}))
    assert no_anchor[key]["reason"] == "short_history"


def test_year_end_hole_is_not_a_completed_year_or_previous_twelve_months():
    start, end = date(2023, 1, 1), date(2025, 12, 31)
    curve = [
        (start + timedelta(days=i), Decimal(1000 + i))
        for i in range((end - start).days + 1)
        if not date(2024, 10, 1) <= start + timedelta(days=i) <= date(2025, 1, 31)
    ]
    report = period_performance(curve, Decimal(1000), start, end, Benchmark(None, {}))
    assert report["years"][0]["status"] == "completed"
    for row in [report["years"][1], report["previous_12m"], report["trailing_12m"]]:
        assert row["status"] == "unsupported"
        assert row["reason"] == "equity_calendar_gap"
    # A truncated archive has no evidence of a later recovery. The last
    # partial year remains a valid comparison through its actual endpoint.
    partial = [item for item in curve if item[0] < date(2025, 1, 1)]
    last = period_performance(partial, Decimal(1000), start, date(2024, 12, 31), Benchmark(None, {}))
    assert last["years"][-1]["status"] == "completed"
    assert last["years"][-1]["observed_end"] == "2024-09-30"


def test_backtest_references_actual_curve_and_retains_complete_years_despite_holes():
    history = BacktestRunModel(
        id=92, strategy="ma_cross", symbols=["X"], start="2023-12-27", end="2024-01-03",
        capital=Decimal(100), params={}, metrics={"benchmark_source": "equal_weight_selection_pool"},
        equity_curve=[
            {"date": "2023-12-28", "equity": 125, "benchmark": 100},
            {"date": "2023-12-29", "equity": 150, "benchmark": 100},
            {"date": "2024-01-02", "equity": 155, "benchmark": None},
            {"date": "2024-01-03", "equity": 165, "benchmark": 130},
        ],
    )
    report = backtest_performance(history)
    assert report["run_id"] == 92
    assert report["period"]["net_return"] == pytest.approx(0.32)
    assert report["benchmark"]["source"] == "equal_weight_selection_pool"
    assert report["benchmark"]["status"] == "partial"
    assert report["period"]["benchmark_return"] is None
    assert report["years"][0]["benchmark_return"] == 0
    assert report["years"][1]["benchmark_return"] is None
    assert report["years"][1]["excess_return"] is None
    assert report["years"][1]["net_return"] == pytest.approx(0.10)
    for bad_price in (0, "not-a-price"):
        history.equity_curve[2]["benchmark"] = bad_price
        damaged = backtest_performance(history)
        assert damaged["benchmark"]["status"] == "partial"
        assert damaged["period"]["excess_return"] is None
        assert damaged["period"]["net_return"] == pytest.approx(0.32)
        assert damaged["years"][0]["benchmark_return"] == 0
        assert damaged["years"][1]["benchmark_return"] is None
        assert damaged["years"][1]["net_return"] == pytest.approx(0.10)
    history.equity_curve.append(history.equity_curve[-1])
    assert backtest_performance(history)["status"] == "unsupported"


def test_sparse_or_missing_history_never_becomes_zero_or_invented_cash():
    start, end = date(2014, 12, 30), date(2015, 1, 5)
    benchmark = Benchmark(None, {})
    short = [(start, Decimal(100))]
    first = period_performance(short, Decimal(100), start, end, benchmark)
    assert first["period"]["reason"] == "insufficient_observations"
    assert first["years"][1]["reason"] == "empty_equity_window"
    curve = [*short, (end, Decimal(110))]
    data = period_performance(curve, Decimal(100), start, end, benchmark)
    assert data["period"]["cash_returns"] == {"demand": None, "treasury": None}
    last = date(2015, 5, 4)
    missing = period_performance([*curve, (last, Decimal(120))], Decimal(100), start, last, benchmark)
    assert missing["period"]["reason"] == "equity_calendar_gap"
    with pytest.raises(ValueError, match="invalid_equity_calendar"):
        period_performance(curve[::-1], Decimal(100), start, end, benchmark)
    with pytest.raises(ValueError, match="invalid_performance_window"):
        period_performance(curve, Decimal(100), end, start, benchmark)
