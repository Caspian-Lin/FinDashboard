"""按沪市完整持仓月复核双 ETF 前瞻模拟。"""

from __future__ import annotations

from calendar import monthrange
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from finboard_backtest.strategy_spec.registry import FIXED_ETF_SYMBOLS

if TYPE_CHECKING:
    from finboard_persistence.models import SimulationLedgerModel, SimulationOrderModel
    from finboard_simulation.repository import SimulationRepository

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_ZERO = Decimal("0")
_TARGET_MONTHS = 3
_NASDAQ = FIXED_ETF_SYMBOLS[0]


@dataclass(frozen=True, slots=True)
class _Close:
    quantity: Decimal
    price: Decimal
    iopv: Decimal | None


async def build_etf_observation(
    repo: SimulationRepository,
    *,
    ledger: list[SimulationLedgerModel],
    orders: list[SimulationOrderModel],
    as_of: date | None,
    row_limit: int,
) -> dict[str, object]:
    report: dict[str, object] = {
        "target_holding_months": _TARGET_MONTHS,
        "complete_holding_months": 0,
        "status": "waiting_for_holdings",
        "months": [],
    }
    if len(ledger) >= row_limit or len(orders) >= row_limit:
        return {**report, "status": "ledger_window_limit"}
    if as_of is None or not ledger:
        return report

    closes: dict[date, dict[str, _Close]] = defaultdict(dict)
    fills: dict[date, list[SimulationLedgerModel]] = defaultdict(list)
    equity: dict[date, Decimal] = {}
    for event in ledger:
        day = _event_day(event)
        equity[day] = event.equity_after
        payload = event.payload
        symbol = str(payload.get("symbol"))
        if event.event_type == "fill" and symbol in FIXED_ETF_SYMBOLS:
            fills[day].append(event)
        if event.event_type == "market_close" and symbol in FIXED_ETF_SYMBOLS:
            quantity = payload.get("position_quantity")
            iopv = payload.get("iopv")
            if quantity is not None:
                closes[day][symbol] = _Close(
                    Decimal(str(quantity)),
                    Decimal(str(payload["close"])),
                    Decimal(str(iopv)) if iopv is not None else None,
                )

    first_holding = min(
        (day for day, marks in closes.items() if any(mark.quantity > 0 for mark in marks.values())),
        default=None,
    )
    if first_holding is None:
        return report
    reasons: dict[str, Counter[str]] = defaultdict(Counter)
    for order in orders:
        termination = order.rule_snapshot.get("termination")
        if isinstance(termination, dict) and isinstance(termination.get("trade_date"), str):
            reasons[termination["trade_date"][:7]][str(termination["reason"])] += 1
        elif order.reject_reason:
            key = order.submitted_market_at.astimezone(_SHANGHAI).date().isoformat()[:7]
            reasons[key][order.reject_reason] += 1

    month = first_holding.replace(day=1)
    report_end = as_of.replace(day=monthrange(as_of.year, as_of.month)[1])
    calendar = await repo.calendar_dates(
        "SSE", min(min(equity), month), report_end + timedelta(days=31)
    )
    known_through = max(calendar, default=date.min)
    open_dates = [day for day, is_open in calendar.items() if is_open]
    months: list[dict[str, object]] = []
    while month <= report_end:
        end = month.replace(day=monthrange(month.year, month.month)[1])
        key = month.isoformat()[:7]
        observations = [day for day in open_dates if month <= day <= end]
        seen = [day for day in observations if day <= as_of]
        previous = max((day for day in open_dates if day < month), default=None)
        opening_marks = closes.get(previous, {}) if previous is not None else {}
        opening_equity = equity.get(previous) if previous is not None else None
        missing_closes = [day for day in seen if len(closes.get(day, {})) != len(FIXED_ETF_SYMBOLS)]
        unheld = [
            day for day in seen
            if len(closes.get(day, {})) == len(FIXED_ETF_SYMBOLS)
            and any(mark.quantity <= 0 for mark in closes[day].values())
        ]
        missing_opening = (
            len(opening_marks) != len(FIXED_ETF_SYMBOLS)
            or opening_equity is None
            or opening_equity <= 0
        )
        status = "calendar_missing"
        if observations and known_through >= end:
            if len(seen) < len(observations):
                status = "in_progress"
            elif missing_closes or unheld or missing_opening:
                status = "incomplete"
            else:
                status = "complete"

        month_fills = [fill for day in seen for fill in fills.get(day, ())]
        nasdaq_fills = [fill for fill in month_fills if fill.payload["symbol"] == _NASDAQ]
        missing_iopv = {
            day.isoformat() for day in seen
            if (mark := closes.get(day, {}).get(_NASDAQ)) is None
            or (mark.quantity > 0 and mark.iopv is None)
        }
        missing_iopv.update(
            _event_day(fill).isoformat()
            for fill in nasdaq_fills
            if fill.payload.get("iopv") is None or fill.payload.get("signed_quantity") is None
        )
        start_mark = opening_marks.get(_NASDAQ)
        if previous and start_mark and start_mark.quantity > 0 and start_mark.iopv is None:
            missing_iopv.add(previous.isoformat())

        row: dict[str, object] = {
            "month": key,
            "status": status,
            "trading_days": len(observations),
            "missing_close_dates": [day.isoformat() for day in missing_closes],
            "unheld_dates": [day.isoformat() for day in unheld],
            "opening_close_missing": missing_opening,
            "nasdaq_iopv_missing_dates": sorted(missing_iopv),
            "commission_paid": str(sum((fill.commission for fill in month_fills), _ZERO)),
            "tax_paid": str(sum((fill.tax for fill in month_fills), _ZERO)),
            "unfilled_reasons": dict(sorted(reasons[key].items())),
            "closing_equity": None,
            "net_return": None,
            "max_drawdown": None,
            "nasdaq_premium_pnl": None,
            "nasdaq_premium_return": None,
        }
        if status == "complete" and opening_equity is not None and opening_equity > 0:
            closing = equity[seen[-1]]
            high = opening_equity
            drawdown = _ZERO
            for day in seen:
                high = max(high, equity[day])
                drawdown = max(drawdown, (high - equity[day]) / high)
            row.update(
                closing_equity=str(closing),
                net_return=str(closing / opening_equity - 1),
                max_drawdown=str(drawdown),
            )
            if not missing_iopv and start_mark is not None:
                finish = closes[seen[-1]][_NASDAQ]
                premium = _mark_premium(finish) - _mark_premium(start_mark) - sum(
                    (
                        Decimal(str(fill.payload["signed_quantity"]))
                        * (Decimal(str(fill.payload["price"])) - Decimal(str(fill.payload["iopv"])))
                        for fill in nasdaq_fills
                    ),
                    _ZERO,
                )
                row.update(
                    nasdaq_premium_pnl=str(premium),
                    nasdaq_premium_return=str(premium / opening_equity),
                )
        months.append(row)
        month = end + timedelta(days=1)

    completed = sum(row["status"] == "complete" for row in months)
    return {
        **report,
        "complete_holding_months": completed,
        "status": "complete" if completed >= _TARGET_MONTHS else "observing",
        "months": months,
    }


def _mark_premium(mark: _Close) -> Decimal:
    if mark.quantity == 0:
        return _ZERO
    assert mark.iopv is not None
    return mark.quantity * (mark.price - mark.iopv)


def _event_day(event: SimulationLedgerModel) -> date:
    trade_date = event.payload.get("trade_date")
    if isinstance(trade_date, str):
        return date.fromisoformat(trade_date)
    return event.occurred_at.astimezone(_SHANGHAI).date()
