"""BaoStock 行情来源、停牌与时间口径。"""

from contextlib import nullcontext
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from finboard_data import baostock_provider
from finboard_shared.models import Symbol
from finboard_shared.types import BarPeriod, Market


@pytest.mark.asyncio
async def test_baostock_filters_daily_suspension_and_keeps_raw_quote(monkeypatch):
    active = {
        "date": "2023-04-25", "open": "398", "high": "398", "low": "380",
        "close": "385.9", "volume": "1", "amount": "398", "tradestatus": "1",
    }

    def rows(code, fields, start, end, frequency, adjustment):
        assert (code, frequency, adjustment) == ("300750.SZ", "d", "none")
        assert "tradestatus" in fields
        return [active, {**active, "date": "2023-04-26", "tradestatus": "0"}]

    monkeypatch.setattr(baostock_provider, "baostock_session", nullcontext)
    monkeypatch.setattr(baostock_provider, "history_rows", rows)
    provider = baostock_provider.BaoStockProvider(use_cache=False)
    bars = await provider.fetch_bars(
        Symbol("300750.SZ", Market.A_SHARE), BarPeriod.D1,
        date(2023, 4, 25), date(2023, 4, 26), adjust="none",
    )
    bar, = bars
    assert bar.close == Decimal("385.9")
    assert bar.source == "baostock"
    assert bar.timestamp == datetime(2023, 4, 25, tzinfo=UTC)


@pytest.mark.asyncio
async def test_baostock_minute_bar_records_start_time_in_utc(monkeypatch):
    monkeypatch.setattr(baostock_provider, "baostock_session", nullcontext)
    monkeypatch.setattr(baostock_provider, "history_rows", lambda *_: [{
        "time": "20230425093500000", "open": "398", "high": "398",
        "low": "397", "close": "397", "volume": "1", "amount": "397",
    }])
    provider = baostock_provider.BaoStockProvider(use_cache=False)
    start = date(2023, 4, 25)
    bar, = await provider.fetch_bars(
        Symbol("300750.SZ", Market.A_SHARE), BarPeriod.M5, start, start, adjust="none",
    )
    assert bar.timestamp == datetime(2023, 4, 25, 1, 30, tzinfo=UTC)
