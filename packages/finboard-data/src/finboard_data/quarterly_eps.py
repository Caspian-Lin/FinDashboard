"""Point-in-time selection of directly reported consolidated quarterly EPS."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from finboard_data.research import IncomeStatement

_QUARTERS = {3: 31, 6: 30, 9: 30, 12: 31}
_CONSOLIDATED = frozenset({"1", "2", "3", "4", "5"})


@dataclass(frozen=True, slots=True)
class QuarterlyEPSAcceleration:
    value: Decimal | None
    reason: str | None = None
    reports: tuple[IncomeStatement, ...] = ()


def _quarter(period: date) -> int:
    return period.year * 4 + period.month // 3 - 1


def _revision_key(item: IncomeStatement) -> tuple[datetime, date, bool, bool]:
    return (
        item.available_at,
        item.announcement_date,
        item.report_type in {"3", "4"},
        item.update_flag == "1",
    )


def quarterly_eps_acceleration(
    records: Iterable[IncomeStatement],
    *,
    decision_at: datetime,
    share_change_dates: Iterable[date] = (),
) -> QuarterlyEPSAcceleration:
    """Compute (q - q-4) - (q-1 - q-5) from as-of versions of direct EPS.

    A cumulative first quarter has the same measurement period and can fill a
    missing direct first quarter. Other cumulative reports only establish that a
    quarter was disclosed. Share-count events require a verified comparable basis.
    """
    if decision_at.utcoffset() is None:
        raise ValueError("quarterly_eps_decision_requires_timezone")
    business_date = decision_at.astimezone(ZoneInfo("Asia/Shanghai")).date()
    visible: dict[int, list[IncomeStatement]] = {}
    symbol: str | None = None
    for item in records:
        if symbol is not None and item.symbol != symbol:
            raise ValueError("quarterly_eps_mixed_symbols")
        symbol = item.symbol
        if item.available_at.utcoffset() is None:
            raise ValueError("quarterly_eps_available_at_requires_timezone")
        if (
            item.available_at <= decision_at and item.announcement_date <= business_date
            and item.report_period <= item.announcement_date
            and item.report_type in _CONSOLIDATED
            and _QUARTERS.get(item.report_period.month) == item.report_period.day
        ):
            visible.setdefault(_quarter(item.report_period), []).append(item)
    if not visible:
        return QuarterlyEPSAcceleration(None, "quarterly_eps_no_visible_report")
    newest = max(visible)
    selected = []
    values = []
    for offset in (0, 1, 4, 5):
        period = visible.get(newest - offset, ())
        candidates = [item for item in period if item.report_type in {"2", "3"}]
        if not candidates:
            candidates = [item for item in period if item.report_period.month == 3]
        if not candidates:
            return QuarterlyEPSAcceleration(None, f"quarterly_eps_missing_q_minus_{offset}")
        version = max(_revision_key(item) for item in candidates)
        revisions = [item for item in candidates if _revision_key(item) == version]
        eps = revisions[0].basic_eps
        if eps is None or not eps.is_finite():
            return QuarterlyEPSAcceleration(None, f"quarterly_eps_missing_value_q_minus_{offset}")
        if any(item.basic_eps != eps for item in revisions):
            return QuarterlyEPSAcceleration(None, f"quarterly_eps_conflicting_revision_q_minus_{offset}")
        selected.append(revisions[0])
        values.append(eps)

    earliest = selected[-1].report_period
    earliest_quarter_start = earliest.replace(month=earliest.month - 2, day=1)
    if any(earliest_quarter_start <= day <= business_date for day in share_change_dates):
        return QuarterlyEPSAcceleration(None, "quarterly_eps_share_basis_unverified", tuple(selected))
    current, previous, last_year, previous_last_year = values
    return QuarterlyEPSAcceleration(
        (current - last_year) - (previous - previous_last_year), reports=tuple(selected),
    )
