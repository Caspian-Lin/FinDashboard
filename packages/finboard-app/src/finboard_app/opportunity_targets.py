"""Read-only exit-price arithmetic and dated evidence for manual stock observations."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from math import ceil
from typing import Any, Literal

import numpy as np

from finboard_app.cash_reference import CASH_VERSION, cash_returns
from finboard_app.opportunity_comparison import CAPITALS
from finboard_backtest.opportunities import COST, Plan, buy_cost
from finboard_backtest.opportunity_data import (
    CLOCK,
    Sample,
    Tape,
    Vector,
    _aligned,
    _instrument,
    _table,
)
from finboard_backtest.single_account import fees

type CostModel = Literal["screen", "single"]
type Row = dict[str, Any]
TARGET_BUDGET_LIMIT = 500_000


def target_quote(
    *,
    entry_cents: int,
    budget: int,
    target: int,
    cost_model: CostModel,
    exit_cents: int | None = None,
    include_lot_window: bool = False,
) -> Row:
    """Assume one full fill per side. Never change a study's actual exit policy.

    A lot of 100 shares at a price in cents costs exactly that many whole yuan.
    The screen charges fractional cents, while the single-account archive rounds
    the aggregate charge on each side. Preserve both when checking inequalities.
    """
    commission = Decimal(str(COST["commission"]))
    slippage = Decimal(COST["slippage_bps"]) / 10_000
    sell_tax = Decimal(str(COST["sell_tax"]))

    def charge(gross: int, *, sell: bool) -> Decimal:
        if cost_model == "single":
            return Decimal(str(fees(gross, sell=sell, pressure=1)))
        return max(Decimal(COST["minimum"]), gross * commission) + gross * (
            slippage + (sell_tax if sell else 0)
        )

    def paid(n: int) -> Decimal:
        gross = entry_cents * n
        return gross + charge(gross, sell=False)

    # Find the largest affordable lot count, including the minimum commission.
    low, high = 0, budget // entry_cents + 1
    while high - low > 1:
        mid = (low + high) // 2
        if paid(mid) <= budget:
            low = mid
        else:
            high = mid
    lots = low
    base: Row = {
        "mode": "target",
        "verified": False,
        "filled": False,
        "entry_cents": entry_cents,
        "budget": budget,
        "target": target,
        "cost_model": cost_model,
        "cost": {**COST, "transfer_rate": 0.00001 if cost_model == "single" else 0},
        "shares": lots * 100,
        "one_lot": float(paid(1)),
    }
    if exit_cents is not None:
        base["exit_cents"] = exit_cents
    if not lots:
        return {**base, "status": "budget_short"}
    invested = paid(lots)

    def profit(cents: int) -> Decimal:
        gross = cents * lots
        return gross - charge(gross, sell=True) - invested

    def sale(
        cents: int, *, count: int = lots, outlay: Decimal = invested, cash: int = budget
    ) -> Row:
        proceeds = cents * count
        sell_fees = charge(proceeds, sell=True)
        pnl = proceeds - sell_fees - outlay
        return {
            "price": cents / 100,
            "sell_fees": float(sell_fees),
            "profit": float(pnl),
            "net": float(pnl / outlay),
            "budget_return": float(pnl / cash),
        }

    def minimum_sale(required: Decimal) -> Row:
        lo, hi = entry_cents, entry_cents * 2
        while profit(hi) < required:
            hi *= 2
        while hi - lo > 1:
            mid = (hi + lo) // 2
            if profit(mid) >= required:
                hi = mid
            else:
                lo = mid
        return sale(hi)

    net_target = minimum_sale(invested * target / 100)
    budget_target = minimum_sale(Decimal(budget) * target / 100)
    nominal_cents = (entry_cents * (100 + target) + 99) // 100
    if include_lot_window:
        # The form accepts whole yuan. Round the total outlay UP only after
        # applying the selected fee policy, including sub-cent screen charges.
        lower = ceil(invested)
        next_cost = paid(lots + 1)
        next_budget = ceil(next_cost)
        assumed = exit_cents if exit_cents is not None else nominal_cents
        premiums = [
            max(Decimal(0), Decimal(COST["minimum"]) - cents * lots * commission)
            for cents in (entry_cents, assumed)
        ]
        step = None
        if next_budget <= TARGET_BUDGET_LIMIT:
            step = {
                "budget": next_budget,
                "shares": (lots + 1) * 100,
                **sale(assumed, count=lots + 1, outlay=next_cost, cash=next_budget),
            }
        base["lot_window"] = {
            "lower_budget": lower,
            "upper_budget": min(next_budget - 1, TARGET_BUDGET_LIMIT),
            "lower_budget_return": float(profit(assumed) / lower),
            "exit_cents": assumed,
            "minimum_sides": sum(p > 0 for p in premiums),
            "minimum_premium": float(sum(premiums)),
            "next_cost": float(next_cost),
            "next": step,
        }
    if exit_cents is not None:
        value = sale(exit_cents)
        base["hypothetical"] = {
            **value,
            "met": profit(exit_cents) * 100 >= invested * target,
            "budget_met": profit(exit_cents) * 100 >= Decimal(budget) * target,
            "vs_net_cents": exit_cents - round(net_target["price"] * 100),
            "vs_budget_cents": exit_cents - round(budget_target["price"] * 100),
        }
    return {
        **base,
        "status": "illustration",
        "invested": float(invested),
        "buy_fees": float(invested - entry_cents * lots),
        "cash_left": float(budget - invested),
        "break_even": minimum_sale(Decimal(0)),
        "nominal": sale(nominal_cents),
        "net_target": net_target,
        # This is one hypothetical trade. Unspent cash earns no interest.
        "budget_target": budget_target,
    }


def compare_target_budgets(
    *,
    entry_cents: int,
    budget: int,
    target: int,
    cost_model: CostModel,
    exit_cents: int | None,
) -> Row:
    """One explicit calculator request. Historical previews stay byte-compatible."""

    def calculate(amount: int) -> Row:
        return target_quote(
            entry_cents=entry_cents,
            budget=amount,
            target=target,
            cost_model=cost_model,
            exit_cents=exit_cents,
            include_lot_window=True,
        )

    options = [calculate(amount) for amount in CAPITALS]
    current = options[CAPITALS.index(budget)] if budget in CAPITALS else calculate(budget)
    return {**current, "capital_options": options}


def observed_progress(t: Tape, events: dict[str, Vector], index: int, plan: Plan) -> Row:
    """Read the visible prefix without requiring a full path or a matched hold exit.

    The historical study's paired labels deliberately remain untouched. In
    particular a later interruption cannot erase a close already observed, and
    no unpaired cash flow is counted as a return. A usable daily opening print
    is retrospective evidence only, never proof of an executable auction fill.
    """
    signal = int(events["day"][index])
    entry = signal + 1
    progress: Row = {
        "basis": "daily_postcheck",
        "filled": False,
        "as_of": str(t.days[-1]),
        "entry_day": None,
        "checked_sessions": 0,
        "touch": None,
        "confirmation": None,
        "trigger": None,
        "reference_day": None,
        "reference_open": None,
        "blocked_at": None,
        "blocked_by": None,
    }
    if entry >= len(t.days):
        return {**progress, "state": "awaiting_open"}

    def blocked(day: int, state: str, reason: str) -> Row:
        return {**progress, "state": state, "blocked_at": str(t.days[day]), "blocked_by": reason}

    def gap(day: int) -> str | None:
        if not np.isfinite(t.factor[day]) or t.factor[day] <= 0:
            return "missing_factor"
        if t.factor[day] != t.factor[signal]:
            return "factor_changed"
        if not t.tradable[day]:
            return "halt_or_missing"
        return None

    # Reuse the original day-one reference, including eligibility, lot and gap checks.
    if not np.isfinite(events["entry"][index]):
        return blocked(entry, "no_entry", gap(entry) or str(events["status"][index]))
    progress.update(entry_day=str(t.days[entry]), checked_sessions=1)
    target = events["target"][index]
    due = signal + plan.sessions
    for day in range(entry + 1, min(due + 1, len(t.days))):
        if reason := gap(day):
            return blocked(day, "path_blocked", reason)
        progress["checked_sessions"] = day - signal
        if progress["touch"] is None and t.high[day] >= target:
            progress["touch"] = str(t.days[day])
        if t.close[day] >= target:
            progress.update(confirmation=str(t.days[day]), trigger="confirmation")
            due = day
            break

    if due >= len(t.days):
        return {**progress, "state": "watching"}
    if progress["confirmation"] is None:
        progress["trigger"] = "expiry"
    opening = due + 1
    if opening >= len(t.days):
        return {**progress, "state": "awaiting_exit"}
    if reason := gap(opening):
        return blocked(opening, "exit_blocked", reason)
    if t.opening[opening] <= t.down[opening]:
        return blocked(opening, "exit_blocked", "limit_down")
    return {
        **progress,
        "state": "exit_reference",
        "reference_day": str(t.days[opening]),
        "reference_open": float(t.opening[opening]),
    }


def benchmark_openings(sample: Sample) -> Vector | None:
    """Use the checked calendar index in the same bars release as the stock."""
    anchor = _instrument(sample.bars, CLOCK)
    try:
        table = _table(sample.root / sample.bars.release_id, anchor, ["timestamp", "open"])
    except ValueError as exc:
        if str(exc) == "opportunity_missing_field":
            return None  # Older releases may only provide closing prices.
        raise
    (prices,) = _aligned(sample.days, table, "timestamp", ["open"])
    return prices


def _references(
    days: Vector, events: dict[str, Vector], openings: Vector | None
) -> dict[str, Vector]:
    """Measure each reference over the actual paired entry and exit, never the signal day."""
    references = {
        key: np.full(len(events["day"]), np.nan) for key in ("market", "demand", "treasury")
    }
    for j in np.flatnonzero(events["status"] == "closed"):
        entry, exit_day = int(events["day"][j]) + 1, int(events["exit"][j])
        if openings is not None:
            first, last = openings[entry], openings[exit_day]
            if np.isfinite(first) and np.isfinite(last) and first > 0 and last > 0:
                references["market"][j] = last / first - 1
        # cash_returns uses (start, end] for closing accounts. Opening-to-opening
        # accrual spans [entry, exit), so shift both boundaries by one calendar day.
        rates = cash_returns(
            date.fromisoformat(str(days[entry])) - timedelta(days=1),
            date.fromisoformat(str(days[exit_day])) - timedelta(days=1),
        )
        for key, value in rates.items():
            if value is not None:
                references[key][j] = value
    return references


def _comparison(net: Vector, reference: Vector) -> Row:
    paired = int(np.isfinite(reference).sum())
    # No cherry-picking a smaller sample when a reference has a gap.
    if not paired or paired != len(net):
        return {"paired": paired, "mean": None, "excess": None, "beats": None}
    return {
        "paired": paired,
        "mean": float(reference.mean()),
        "excess": float((net - reference).mean()),
        "beats": int((net > reference + 1e-12).sum()),
    }


def _invested(events: dict[str, Vector], index: Vector | slice, budget: int) -> Vector:
    """Use the paired screen's original lots and unrounded charges, never resize a trade."""
    shares = events["shares"][index]
    paid = buy_cost(events["entry"][index] * shares)
    if not (
        (shares > 0)
        & (shares % 100 == 0)
        & (events["entry"][index] > 0)
        & np.isfinite(paid)
        & (paid <= budget + 1e-8)
        & np.isfinite(events["net"][index])
        & np.isfinite(events["hold"][index])
    ).all():
        raise ValueError("opportunity_budget_mismatch")
    return paid


def budget_case(events: dict[str, Vector], index: int, plan: Plan) -> Row:
    """An early indicative exit alone does not establish either paired return."""
    if events["status"][index] != "closed":
        return {"invested": None, "budget_return": None, "budget_hold": None, "budget_met": None}
    paid = float(_invested(events, slice(index, index + 1), plan.budget)[0])
    fraction = paid / plan.budget
    net = float(events["net"][index]) * fraction
    return {
        "invested": paid,
        "budget_return": net,
        "budget_hold": float(events["hold"][index]) * fraction,
        "budget_met": net >= plan.target / 100 - 1e-12,
    }


def target_review(
    days: Vector,
    events: dict[str, Vector],
    target: int,
    openings: Vector | None = None,
    *,
    budget: int | None = None,
) -> Row:
    """Split the same non-overlapping signals by observation day, never by exit.

    The last 365 calendar days end at the pinned observation, even if newer data
    was requested for a separate follow-up. The sample grid may start later.
    Older callers without a recorded budget get only the invested basis.
    """
    first_recent = int(np.searchsorted(days, days[-1] - np.timedelta64(364, "D")))
    references = _references(days, events, openings)

    def segment(start: int, stop: int) -> Row:
        signals = (events["day"] >= start) & (events["day"] < stop)
        path = signals & events["path"]
        confirmed = path & (events["confirm"] >= 0)
        closed = signals & (events["status"] == "closed")
        net = events["net"][closed]
        hold = events["hold"][closed]

        def outcomes(returns: Vector, at_expiry: Vector) -> Row:
            # _net computes a float ratio. Allow only machine noise at exact equality.
            met = returns >= target / 100 - 1e-12
            return {
                "confirmed_met": int((confirmed[closed] & met).sum()),
                "met": int(met.sum()),
                "met_rate": float(met.mean()) if len(returns) else None,
                "mean_net": float(returns.mean()) if len(returns) else None,
                "mean_hold": float(at_expiry.mean()) if len(returns) else None,
                "mean_delta": float((returns - at_expiry).mean()) if len(returns) else None,
                "worst_net": float(returns.min()) if len(returns) else None,
                "comparisons": {
                    key: _comparison(returns, data[closed]) for key, data in references.items()
                },
            }

        row: Row = {
            "start": str(days[start]),
            "end": str(days[stop - 1]),
            "last_signal": str(days[events["day"][signals][-1]]) if signals.any() else None,
            "last_exit": str(days[events["exit"][closed][-1]]) if len(net) else None,
            "total": int(signals.sum()),
            "paths": int(path.sum()),
            "touched": int((path & (events["touch"] >= 0)).sum()),
            "confirmed": int(confirmed.sum()),
            "closed": len(net),
            "wins": int((net > 0).sum()),
            "confirmed_closed": int(confirmed[closed].sum()),
            **outcomes(net, hold),
        }
        if budget is not None:
            # Idle cash earns zero. Scale both exits trade by trade, while a
            # market or cash alternative uses the whole available amount.
            fraction = _invested(events, closed, budget) / budget
            row["on_budget"] = {
                **outcomes(net * fraction, hold * fraction),
                "mean_unspent": float(np.maximum(0, 1 - fraction).mean()) if len(net) else None,
            }
        return row

    return {
        "target": target,
        **({"budget": budget} if budget is not None else {}),
        "basis": "signal_day",
        "benchmark": CLOCK,
        "cash_version": CASH_VERSION,
        "comparison_window": "entry_open_to_exit_open",
        "all": segment(0, len(days)),
        "recent": segment(first_recent, len(days)),
        "earlier": segment(0, first_recent) if first_recent else None,
    }
