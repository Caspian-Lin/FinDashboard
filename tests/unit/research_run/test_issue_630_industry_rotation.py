from dataclasses import fields, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest

from finboard_backtest.research_run.contracts import EquityPoint
from finboard_backtest.research_run.industry_rotation import (
    SMALL_CAP_BENCHMARK,
    WIDE_BENCHMARK,
    IndustryRotationSpec,
    pick_industry_rotation,
    require_rotation_benchmark_history,
)
from finboard_backtest.research_run.raw_execution import RawOpenPolicy
from finboard_backtest.research_run.signal_engine import compare_daily_exposure
from finboard_data.quarterly_eps import quarterly_eps_acceleration
from finboard_data.releases import FrozenReleaseProvider, PointInTimePrice
from finboard_data.research import IncomeStatement
from finboard_shared.models import Symbol
from finboard_shared.types import BarPeriod

pytestmark = pytest.mark.unit
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _report(period: date, announced: date, eps: str, kind: str) -> IncomeStatement:
    available = datetime.combine(announced + timedelta(days=1), time.min, _SHANGHAI)
    values: dict[str, Any] = dict.fromkeys(field.name for field in fields(IncomeStatement))
    values.update(
        symbol="600000.SH", report_period=period, announcement_date=announced, report_type=kind,
        basic_eps=Decimal(eps), source="tushare", observed_at=available, available_at=available,
    )
    return IncomeStatement(**values)


def test_quarterly_eps_across_years_and_before_and_after_revision() -> None:
    periods = (
        _report(date(2024, 3, 31), date(2024, 4, 20), "0.9", "2"),
        _report(date(2023, 12, 31), date(2024, 4, 19), "0.5", "2"),
        _report(date(2023, 3, 31), date(2023, 4, 20), "0.6", "1"),
        _report(date(2022, 12, 31), date(2023, 4, 18), "0.4", "2"),
    )
    revised = _report(date(2024, 3, 31), date(2024, 5, 2), "1.1", "3")
    before = datetime(2024, 5, 2, 10, tzinfo=UTC)
    after = datetime(2024, 5, 3, 10, tzinfo=UTC)
    records = (*periods, revised)
    assert quarterly_eps_acceleration(records, decision_at=before).value == Decimal("0.2")
    assert quarterly_eps_acceleration(records, decision_at=after).value == Decimal("0.4")
    assert quarterly_eps_acceleration(
        records, decision_at=after, share_change_dates=(date(2023, 5, 20),),
    ).reason == "quarterly_eps_share_basis_unverified"
    assert quarterly_eps_acceleration(
        (*records, replace(revised, basic_eps=Decimal("1.2"))), decision_at=after,
    ).reason == "quarterly_eps_conflicting_revision_q_minus_0"
    same_day_update = replace(revised, basic_eps=Decimal("1.2"), update_flag="1")
    assert quarterly_eps_acceleration((*records, same_day_update), decision_at=after).value == Decimal("0.5")
    cumulative_q4 = replace(periods[1], report_type="1")
    assert quarterly_eps_acceleration(
        (*periods[:1], cumulative_q4, *periods[2:]), decision_at=after,
    ).reason == "quarterly_eps_missing_q_minus_1"


@pytest.mark.asyncio
@pytest.mark.parametrize(("missing_code", "offset", "valuation_offset", "expect_gap"), [
    (None, 0, None, False),
    (WIDE_BENCHMARK, 1, None, True),
    (WIDE_BENCHMARK, 5, 10, False),
    (WIDE_BENCHMARK, 15, 10, True),
    (WIDE_BENCHMARK, 280, None, True),
    (SMALL_CAP_BENCHMARK, 260, None, True),
    ("801780.SI", 210, None, True),
])
async def test_rotation_preflight_checks_frozen_benchmark_warmup_and_valuation(
    missing_code: str | None, offset: int, valuation_offset: int | None, expect_gap: bool,
) -> None:
    industry_code = "801780.SI"
    start = date(2024, 1, 1)
    calendar = [day for i in range(395) if (day := start + timedelta(days=i)).weekday() < 5]
    decisions = [calendar[245], calendar[265]]
    gap = calendar[offset]
    valuation_start = calendar[valuation_offset] if valuation_offset is not None else None

    async def closes(symbol: Symbol, period: BarPeriod, start: date, end: date, *,
                     decision_at: datetime, adjust: str) -> list[PointInTimePrice]:
        return [PointInTimePrice(datetime.combine(day, time(7), UTC), Decimal(100), decision_at)
                for day in calendar if start <= day <= end and (symbol.code, day) != (missing_code, gap)]

    provider = Mock(spec=FrozenReleaseProvider, release=SimpleNamespace(period=BarPeriod.D1, adjustment="qfq"),
                    fetch_point_in_time_prices=AsyncMock(side_effect=closes))
    spec = IndustryRotationSpec(version="industry_trend_v1", variant="B", taxonomy="SW2021",
                                industry_benchmarks={"801780": industry_code})
    if expect_gap:
        with pytest.raises(ValueError, match=rf"industry_rotation_benchmark_gap: {missing_code} {gap}"):
            await require_rotation_benchmark_history(spec, provider, calendar, decisions, valuation_start=valuation_start)
    else:
        await require_rotation_benchmark_history(spec, provider, calendar, decisions, valuation_start=valuation_start)


def test_rotation_variants_share_qualification_and_c_keeps_b_positions() -> None:
    sectors = {f"S{group}": 1.0 - group * 0.07 for group in range(12)}
    industries = {f"{sector}:{stock}": sector for sector in sectors for stock in range(5)}
    strength = {code: float(int(code[-1])) for code in industries}
    eps = {code: -value for code, value in strength.items() if not code.endswith(":0")}
    a_scores, a, a_gross = pick_industry_rotation("A", industries, strength, eps, sectors, weak_market=True)
    b_scores, b, b_gross = pick_industry_rotation("B", industries, strength, eps, sectors, weak_market=True)
    c_scores, c, c_gross = pick_industry_rotation("C", industries, strength, eps, sectors, weak_market=True)
    assert a_scores.keys() == b_scores.keys() == c_scores.keys()
    assert b_scores == c_scores
    assert b_scores["S0:4"] == (1.0 + 0.25) / 2
    assert list(b) == list(c)
    assert list(a) != list(b)
    assert len(c) == 12
    assert all(sum(industries[code] == sector for code in c) <= 3 for sector in sectors)
    assert a_gross == b_gross == pytest.approx(0.9)
    assert c_gross == pytest.approx(0.4)


def test_exposure_uses_previous_close_stock_assets_and_excludes_receivables() -> None:
    dates = [date(2024, 4, n) for n in (1, 2, 3)]
    equity = [
        EquityPoint(dates[0], Decimal(100), cash=Decimal(40), corporate_action_receivable=Decimal(10)),
        EquityPoint(dates[1], Decimal(100), cash=Decimal(75)),
        EquityPoint(dates[2], Decimal(100), cash=Decimal(100)),
    ]
    closes = list(zip(dates, map(Decimal, (100, 110, 99)), strict=True))
    assert compare_daily_exposure(equity, closes) == (Decimal("-0.01"), Decimal("0.02375"))
    with pytest.raises(ValueError, match="calendar_mismatch"):
        compare_daily_exposure(equity, closes[1:])


def test_open_delay_counts_trading_sessions_and_requires_retry_tail() -> None:
    dates = [date(2023, 8, n) for n in (24, 25, 28, 29)]
    assert RawOpenPolicy(0).sessions(dates, dates[0]) == (dates[1], dates[2])
    assert RawOpenPolicy(1).sessions(dates, dates[0]) == (dates[2], dates[3])
    with pytest.raises(ValueError, match="retry_window_uncovered"):
        RawOpenPolicy(1).sessions(dates, dates[1])
    with pytest.raises(ValueError, match="overlaps_next_decision"):
        RawOpenPolicy(0).validate_schedule(dates, dates[:2])
