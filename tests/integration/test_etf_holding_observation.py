"""复核真实持仓月的权益、费用和纳指 ETF 溢价归因。"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_backtest.strategy_spec.registry import FIXED_ETF_SYMBOLS
from finboard_persistence.models import SimulationLedgerModel, SimulationOrderModel
from finboard_persistence.trade_calendar_repo import TradeCalRepository
from finboard_simulation.etf_observation import build_etf_observation
from finboard_simulation.repository import SimulationRepository

pytestmark = pytest.mark.integration
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _ledger_row(
    day: date, kind: str, equity: str, payload: dict[str, object], *, commission: str = "0"
) -> SimulationLedgerModel:
    return SimulationLedgerModel(
        event_type=kind,
        equity_after=Decimal(equity),
        payload={"trade_date": day.isoformat(), **payload},
        occurred_at=datetime.combine(day, time(15), _SHANGHAI),
        commission=Decimal(commission),
        tax=Decimal("0"),
    )


async def test_three_holding_months_and_point_in_time_premium(db_session: AsyncSession) -> None:
    prior = date(2024, 12, 31)
    first = date(2025, 1, 1)
    next_month = date(2025, 4, 1)
    sessions = [
        day for offset in range((next_month - prior).days + 1)
        if (day := prior + timedelta(days=offset)).weekday() < 5
    ]
    await TradeCalRepository(db_session).upsert_trading_days(set(sessions), source="fixture")
    nasdaq, gold = FIXED_ETF_SYMBOLS
    no_iopv = date(2025, 2, 7)
    ledger = []
    for day in sessions[:-1]:
        if day == first:
            ledger.append(_ledger_row(
                day, "fill", "9900",
                {"symbol": nasdaq, "signed_quantity": "100", "price": "10.02", "iopv": "10"},
                commission="5",
            ))
        for symbol in (nasdaq, gold):
            ledger.append(_ledger_row(
                day, "market_close",
                "10000" if day == prior else "9900" if day == first else "10100",
                {
                    "symbol": symbol,
                    "position_quantity": "0" if day == prior else "100",
                    "close": "10.10",
                    **({"iopv": "10"} if day != no_iopv else {}),
                },
            ))
    orders = [
        SimulationOrderModel(
            rule_snapshot={"termination": {"trade_date": first.isoformat(), "reason": "trading_day_expired"}}
        )
    ]
    result = await build_etf_observation(
        SimulationRepository(db_session), ledger=ledger, orders=orders, as_of=sessions[-2], row_limit=1000,
    )
    assert result["status"] == "complete"
    assert result["complete_holding_months"] == 3
    months = result["months"]
    assert isinstance(months, list)
    january, february, march = months
    assert january["net_return"] == "0.01"
    assert january["max_drawdown"] == "0.01"
    assert january["commission_paid"] == "5"
    assert Decimal(january["nasdaq_premium_pnl"]) == Decimal("8")
    assert Decimal(january["nasdaq_premium_return"]) == Decimal("0.0008")
    assert january["unfilled_reasons"] == {"trading_day_expired": 1}
    assert february["status"] == "complete"
    assert february["nasdaq_premium_pnl"] is None
    assert february["nasdaq_iopv_missing_dates"] == ["2025-02-07"]
    assert Decimal(march["nasdaq_premium_pnl"]) == 0

    incomplete = await build_etf_observation(
        SimulationRepository(db_session), orders=orders, as_of=sessions[-2], row_limit=1000,
        ledger=[
            row for row in ledger
            if not (row.payload["trade_date"] == no_iopv.isoformat() and row.payload["symbol"] == nasdaq)
        ],
    )
    assert incomplete["status"] == "observing"
    assert incomplete["complete_holding_months"] == 2
    rows = incomplete["months"]
    assert isinstance(rows, list)
    assert rows[1]["missing_close_dates"] == [no_iopv.isoformat()]
    assert rows[1]["net_return"] is None
