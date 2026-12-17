"""绩效指标计算测试。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from finboard_backtest.metrics import (
    buy_and_hold_return,
    max_drawdown,
    realized_win_rate,
    sharpe_ratio,
    total_return,
    win_rate,
)
from finboard_shared.identifiers import ClientOrderId
from finboard_shared.models import Fill, Symbol
from finboard_shared.types import Market, Side


class TestTotalReturn:
    @pytest.mark.unit
    def test_positive_return(self) -> None:
        curve = [
            (date(2024, 1, 1), Decimal("100000")),
            (date(2024, 6, 30), Decimal("110000")),
        ]
        assert total_return(curve) == pytest.approx(0.10)

    @pytest.mark.unit
    def test_negative_return(self) -> None:
        curve = [
            (date(2024, 1, 1), Decimal("100000")),
            (date(2024, 6, 30), Decimal("95000")),
        ]
        assert total_return(curve) == pytest.approx(-0.05)

    @pytest.mark.unit
    def test_empty_curve(self) -> None:
        assert total_return([]) == 0.0


class TestMaxDrawdown:
    @pytest.mark.unit
    def test_simple_drawdown(self) -> None:
        curve = [
            (date(2024, 1, 1), Decimal("100")),
            (date(2024, 1, 2), Decimal("120")),  # peak
            (date(2024, 1, 3), Decimal("90")),   # 25% drawdown
            (date(2024, 1, 4), Decimal("95")),
        ]
        dd = max_drawdown(curve)
        assert dd == pytest.approx(-0.25)

    @pytest.mark.unit
    def test_no_drawdown(self) -> None:
        curve = [
            (date(2024, 1, 1), Decimal("100")),
            (date(2024, 1, 2), Decimal("110")),
            (date(2024, 1, 3), Decimal("120")),
        ]
        assert max_drawdown(curve) == pytest.approx(0.0)


class TestSharpeRatio:
    @pytest.mark.unit
    def test_positive_sharpe(self) -> None:
        # Steadily increasing equity → positive sharpe
        curve = [
            (date(2024, 1, 1), Decimal("100")),
            (date(2024, 1, 2), Decimal("101")),
            (date(2024, 1, 3), Decimal("102")),
            (date(2024, 1, 4), Decimal("103")),
            (date(2024, 1, 5), Decimal("104")),
        ]
        sr = sharpe_ratio(curve)
        assert sr > 0

    @pytest.mark.unit
    def test_volatile_returns(self) -> None:
        # Alternating up/down → lower sharpe
        curve = [
            (date(2024, 1, 1), Decimal("100")),
            (date(2024, 1, 2), Decimal("110")),
            (date(2024, 1, 3), Decimal("100")),
            (date(2024, 1, 4), Decimal("110")),
            (date(2024, 1, 5), Decimal("100")),
        ]
        sr = sharpe_ratio(curve)
        assert sr < 5  # Should be modest due to volatility


class TestWinRate:
    @pytest.mark.unit
    @pytest.mark.parametrize(("exit_price", "expected"), [("6", 1.0), ("4", 0.0)])
    def test_closed_trade(self, exit_price: str, expected: float) -> None:
        fills = [_fill("A", Side.BUY, 100, "5"), _fill("A", Side.SELL, 100, exit_price)]
        assert win_rate(fills) == expected

    @pytest.mark.unit
    def test_no_sells(self) -> None:
        assert win_rate([_fill("A", Side.BUY, 100, "5")]) is None

    @pytest.mark.unit
    def test_interleaved_symbols_and_unmatched_sell(self) -> None:
        fills = [
            _fill("A", Side.BUY, 100, "10"),
            _fill("B", Side.BUY, 100, "20"),
            _fill("B", Side.SELL, 150, "19"),
            _fill("A", Side.SELL, 100, "9"),
        ]
        stats = realized_win_rate(fills)
        assert stats.rate == 0
        assert stats.realized_pairs == 2
        assert win_rate([fills[0], fills[2]]) is None
        assert win_rate([]) is None

    @pytest.mark.unit
    def test_split_fills_and_proportional_fees(self) -> None:
        fills = [
            _fill("A", Side.BUY, 300, "10", commission="6"),
            _fill("A", Side.BUY, 100, "9"),
            # 每股毛利 0.05,扣两端佣金 0.02 + 0.02 和税 0.01 后持平。
            _fill("A", Side.SELL, 100, "10.05", commission="2", tax="1"),
            # 先平掉第一批剩余 200 股,净盈利。第二批的 50 股也盈利。
            _fill("A", Side.SELL, 250, "10.06", commission="5", tax="2.5"),
            _fill("A", Side.SELL, 50, "9.01", tax="1"),
        ]
        stats = realized_win_rate(fills)
        assert stats.realized_pairs == 4
        assert stats.profitable_pairs == 2
        assert stats.rate == 0.5
        assert win_rate(fills[:3]) == 0


def _fill(
    symbol: str, side: Side, quantity: int, price: str, commission: str = "0", tax: str = "0"
) -> Fill:
    return Fill(
        fill_id=symbol,
        client_order_id=ClientOrderId(symbol),
        symbol=Symbol(code=symbol, market=Market.A_SHARE),
        side=side,
        quantity=Decimal(quantity),
        price=Decimal(price),
        commission=Decimal(commission),
        tax=Decimal(tax),
    )


class TestBuyAndHold:
    @pytest.mark.unit
    def test_basic(self) -> None:
        bars = [
            (date(2024, 1, 1), Decimal("4.00")),
            (date(2024, 1, 2), Decimal("5.00")),
        ]
        curve = buy_and_hold_return(bars, Decimal("10000"))
        # 10000 / 4.00 = 2500 shares
        assert curve[0][1] == Decimal("10000")
        assert curve[1][1] == Decimal("12500")
