"""A chronological research ledger, independent of accounts, orders and simulation."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .opportunity_data import Vector
from .single_market import Market
from .single_rank import Rule, choose

INITIAL = 5000.0
type Row = dict[str, Any]


def fees(gross: float, *, sell: bool, pressure: int) -> float:
    """Both sides pay minimum commission, transfer and slippage. Stress all items."""
    return round(
        pressure * (max(5.0, gross * 0.0003) + gross * (0.00101 + (0.001 if sell else 0))), 2
    )


def lots(cash: float, price: float, pressure: int) -> int:
    n = int(cash / (100 * price))
    while n > 0:
        gross = round(n * 100 * price, 2)
        if round(gross + fees(gross, sell=False, pressure=pressure), 2) <= cash:
            return n * 100
        n -= 1
    return 0


def target_price(entry: float, target: int) -> float:
    return ((round(entry * 100) * (100 + target) + 99) // 100) / 100


@dataclass
class Slot:
    sid: int
    signal: int
    row: Row
    entered: int = -1
    qty: int = 0
    due: bool = False
    last: float = 0
    factor: float = 0
    basis: float = 0
    dividend: float = 0
    proceeds: float = 0
    sold: int = 0
    pending_shares: dict[int, int] = field(default_factory=dict)


@dataclass
class Ledger:
    market: Market
    rule: Rule
    pressure: int = 1
    baseline: bool = False
    cash: float = INITIAL
    opening_balance: float = field(init=False)
    slot: Slot | None = None
    trades: list[Row] = field(default_factory=list)
    equity: list[Row] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    payouts: dict[int, float] = field(default_factory=dict)
    empty_days: int = 0
    exposure: int = 0

    def __post_init__(self) -> None:
        self.opening_balance = self.cash

    def _buy_quantity(self, sid: int, price: float) -> int:
        return lots(self.cash, price, self.pressure)

    def _enter(self, i: int, s: Slot) -> None:
        m = self.market
        j = s.sid
        r = s.row
        price = float(m["opening"][i, j])
        status = ""
        if not m["auction"][i, j] or not m["eligible"][i, j]:
            status = "unavailable"
        elif price >= m["up"][i, j] or price <= m["down"][i, j]:
            status = "limit"
        elif abs(price / m["close"][s.signal, j] - 1) > 0.03 + 1e-12:
            status = "gap"
        else:
            s.qty = self._buy_quantity(j, price)
            if not s.qty:
                status = "budget"
        r["attempt_day"] = str(m.days[i])
        if status:
            r.update(status=status, cash_after=self.cash)
            self.slot = None
            return
        gross = round(price * s.qty, 2)
        charge = fees(gross, sell=False, pressure=self.pressure)
        s.basis = round(gross + charge, 2)
        self.cash = round(self.cash - s.basis, 2)
        s.entered = i
        s.last = price
        s.factor = float(m["factor"][i, j])
        r.update(
            status="open",
            entry_day=str(m.days[i]),
            entry=price,
            qty=s.qty,
            target=target_price(price, self.rule.target),
            initial_target=target_price(price, self.rule.target),
            fees=charge,
            invested=s.basis,
        )

    def _rights(self, i: int, s: Slot) -> None:
        m = self.market
        j = s.sid
        a = m.actions.get((i, j))
        f = float(m["factor"][i, j])
        changed = math.isfinite(f) and not math.isclose(f, s.factor, rel_tol=1e-4)
        if a and s.entered <= a.record and a.record >= 0 and s.qty:
            # Use only verified terms. Haircut is a modelling assumption.
            cash = round(s.qty * a.cash * 0.8, 2)
            shares = math.floor(s.qty * a.shares + 1e-8)
            if cash:
                if a.pay >= len(m.days):
                    self.issues.append(f"missing_or_pending_pay:{m.codes[j]}:{m.days[i]}")
                pay = max(i, a.pay)
                self.payouts[pay] = self.payouts.get(pay, 0) + cash
                s.dividend += cash
            if shares:
                listed = max(i, a.listed)
                s.pending_shares[listed] = s.pending_shares.get(listed, 0) + shares
                if listed >= len(m.days):
                    self.issues.append(f"missing_or_pending_listing:{m.codes[j]}:{m.days[i]}")
            s.row["distributions"].append({"day": str(m.days[i]), "cash": cash, "shares": shares})
            if not s.due:
                s.row["target"] = (
                    math.ceil((s.row["target"] * s.qty - cash) * 100 / (s.qty + shares) - 1e-8)
                    / 100
                )
        elif changed or (a and a.record < 0):
            self.issues.append(f"unexplained_action:{m.codes[j]}:{m.days[i]}")
        s.qty += s.pending_shares.pop(i, 0)
        if math.isfinite(f):
            s.factor = f

    def _carry(self, i: int, s: Slot) -> None:
        m = self.market
        j = s.sid
        price = float(m["opening"][i, j])
        # Only previously known shares are available at the open. Rights are
        # reconciled after the sale decision, on the record-date quantity.
        sold = s.qty if s.due and m["auction"][i, j] and price > m["down"][i, j] else 0
        self._rights(i, s)
        if not s.due:
            return
        if sold:
            gross = round(price * sold, 2)
            charge = fees(gross, sell=True, pressure=self.pressure)
            s.proceeds = round(s.proceeds + gross - charge, 2)
            s.sold += sold
            s.qty -= sold
            self.cash = round(self.cash + gross - charge, 2)
            s.row["fees"] = round(s.row["fees"] + charge, 2)
            s.row["sales"].append(
                {"day": str(m.days[i]), "shares": sold, "price": price, "charge": charge}
            )
        if s.qty or s.pending_shares:
            s.row["delay"] += 1
            return
        pnl = round(s.proceeds + s.dividend - s.basis, 2)
        s.row.update(
            status="closed",
            exit_day=str(m.days[i]),
            exit_price=price,
            sold=s.sold,
            profit=pnl,
            net=pnl / s.basis,
            cash_after=self.cash,
        )
        self.slot = None

    def _pick(self, i: int) -> tuple[int, int, list[Row]] | None:
        return choose(self.market, i, self.cash, self.rule, self.pressure, baseline=self.baseline)

    def _observe(self, i: int) -> None:
        found = self._pick(i)
        if not found:
            self.empty_days += 1
            return
        sid, pool, top = found
        row: Row = {
            "day": str(self.market.days[i]),
            "pool": pool,
            "top": top,
            "status": "awaiting_open",
            "entry_day": None,
            "entry": None,
            "qty": 0,
            "target": None,
            "initial_target": None,
            "confirmed": None,
            "exit_day": None,
            "exit_price": None,
            "fees": None,
            "profit": None,
            "cash_before": self.cash,
            "cash_after": None,
            "delay": 0,
            "distributions": [],
            "sales": [],
        }
        self.slot = Slot(sid, i, row)
        self.trades.append(row)

    def _expired(self, i: int, s: Slot) -> bool:
        return i - s.entered + 1 >= self.rule.sessions

    def step(self, i: int) -> None:
        m = self.market
        s = self.slot
        if s:
            if s.entered == -1:
                self._enter(i, s)
            else:
                self._carry(i, s)
        self.cash = round(self.cash + self.payouts.pop(i, 0), 2)
        if s and self.slot is None:
            s.row["cash_after"] = self.cash
        value = self.cash + sum(self.payouts.values())
        s = self.slot
        if s:
            self.exposure += 1
            last = float(m["close"][i, s.sid])
            if math.isfinite(last) and last > 0:
                s.last = last
                if (
                    not s.due
                    and i > s.entered
                    and last >= s.row["target"]
                    and m["tradable"][i, s.sid]
                ):
                    s.row["confirmed"] = str(m.days[i])
                    s.due = True
            if not s.due and self._expired(i, s):
                s.due = True
            value += s.last * (s.qty + sum(s.pending_shares.values()))
        else:
            self._observe(i)
        self.equity.append({"day": str(m.days[i]), "value": round(value, 2)})

    def run(self, start: str, end: str) -> Ledger:
        days = self.market.days
        lo, hi = (
            int(days.searchsorted(np.datetime64(start))),
            int(days.searchsorted(np.datetime64(end), side="right")),
        )
        if self.equity or lo >= hi or days[hi - 1] != np.datetime64(end):
            raise ValueError("single_invalid_window")
        for i in range(lo, hi):
            self.step(i)
        return self

    def last(self) -> Row:
        day = self.equity[-1]["day"]
        if self.slot and self.slot.entered < 0:
            return {
                "day": day,
                "holding": None,
                "pool": self.slot.row["pool"],
                "top": self.slot.row["top"],
            }
        return {
            "day": day,
            "holding": self.market.codes[self.slot.sid] if self.slot else None,
            "pool": 0,
            "top": [],
        }

    def stats(self) -> Row:
        closed = [r for r in self.trades if r["status"] == "closed"]
        net = np.asarray([r["net"] for r in closed])
        assets = np.array([self.opening_balance] + [r["value"] for r in self.equity])
        wins = int((net > 0).sum())
        count = len(closed)
        dates = np.array([r["day"] for r in closed], dtype="datetime64[M]")
        years = sorted({r["day"][:4] for r in self.equity})
        prev = self.opening_balance
        yearly: dict[str, Row] = {}
        for y in years:
            cohort = [r for r in closed if r["exit_day"][:4] == y]
            last = [r["value"] for r in self.equity if r["day"][:4] == y][-1]
            yearly[y] = {
                "closed": len(cohort),
                "wins": sum(1 for r in cohort if r["profit"] > 0),
                "return": last / prev - 1,
            }
            prev = last
        return {
            "name": self.rule.name,
            "en": self.rule.en,
            "id": self.rule.key,
            "start": self.equity[0]["day"],
            "end": self.equity[-1]["day"],
            "signals": len(self.trades),
            "closed": count,
            "wins": wins,
            "skipped": sum(
                1 for r in self.trades if r["status"] not in ("open", "closed", "awaiting_open")
            ),
            "win_rate": wins / count if count else None,
            "mean_net": float(net.mean()) if count else None,
            "total_return": float(assets[-1] / self.opening_balance - 1),
            "ending_equity": float(assets[-1]),
            "max_drawdown": float((1 - assets / np.maximum.accumulate(assets)).max()),
            "win_ci": win_interval(dates, net > 0),
            "open": bool(self.slot and self.slot.entered >= 0),
            "issues": self.issues,
            "by_year": yearly,
            "exposure_days": self.exposure,
            "empty_days": self.empty_days,
            "fees": round(sum(r["fees"] or 0 for r in self.trades), 2),
            "sessions": self.rule.sessions,
            "target_pct": self.rule.target,
        }


def win_interval(months: Vector, wins: Vector) -> list[float] | None:
    blocks, indices = np.unique(months, return_inverse=True)
    n = len(blocks)
    if n < 2:
        return None
    draws = np.random.default_rng(647).integers(n, size=(3000, n))
    rates = np.bincount(indices, wins.astype(float))[draws].sum(axis=1) / np.bincount(indices)[
        draws
    ].sum(axis=1)
    return [float(x) for x in np.quantile(rates, [0.025, 0.975])]
