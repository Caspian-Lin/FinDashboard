from datetime import date, timedelta
from decimal import Decimal, localcontext
from pathlib import Path

import pytest

from finboard_app.cash_reference import CASH_END, CASH_START, _schedules, cash_returns


def test_full_schedule_matches_daily_decimal_accrual_to_the_last_bit() -> None:
    # The result is serialized in a checksummed cross-platform file. Do not use
    # approximate equality here: glibc and the Windows CRT can differ by one ulp.
    result = cash_returns(CASH_START, CASH_END)
    with localcontext() as ctx:
        ctx.prec = 60
        for name, schedule in zip(("demand", "treasury"), _schedules(), strict=True):
            balance = Decimal(1)
            changes = dict(schedule)
            rate = next(bp for day, bp in reversed(schedule) if day <= CASH_START)
            day = CASH_START
            while day < CASH_END:
                day += timedelta(days=1)
                rate = changes.get(day, rate)
                balance += balance * rate / 10_000 / 365
            assert result[name] == float(balance - 1)


def test_demand_reprices_on_publication_day_and_treasury_lags_a_month() -> None:
    # May 2025 demand reset (10 → 5 bp). Never use May's final quote in May.
    first = cash_returns(date(2025, 5, 18), date(2025, 5, 20))
    assert first["demand"] == pytest.approx((1 + 0.001 / 365) * (1 + 0.0005 / 365) - 1)
    may = cash_returns(date(2025, 5, 30), date(2025, 5, 31))
    june = cash_returns(date(2025, 5, 31), date(2025, 6, 1))
    assert june["treasury"] == pytest.approx(0.0145 / 365)
    assert may["treasury"] != june["treasury"]


def test_same_day_leap_year_and_coverage_limits() -> None:
    assert cash_returns(date(2024, 2, 29), date(2024, 2, 29)) == {"demand": 0, "treasury": 0}
    assert cash_returns(date(2024, 2, 28), date(2024, 3, 1))["demand"] == pytest.approx(
        (1 + 0.002 / 365) ** 2 - 1
    )
    for first, last in [
        (date(2014, 12, 31), date(2020, 1, 1)),
        (date(2026, 12, 31), date(2027, 1, 1)),
    ]:
        assert cash_returns(first, last) == {"demand": None, "treasury": None}
        with pytest.raises(ValueError, match="invalid_window"):
            cash_returns(last, first)


def test_treasury_covers_every_month_and_tampering_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    assert len(_schedules()[1]) == 12 * 12
    _schedules.cache_clear()
    monkeypatch.setattr(Path, "read_text", lambda *a, **kw: "{}")
    with pytest.raises(ValueError, match="cash_reference_checksum"):
        cash_returns(date(2024, 1, 1), date(2024, 1, 2))
