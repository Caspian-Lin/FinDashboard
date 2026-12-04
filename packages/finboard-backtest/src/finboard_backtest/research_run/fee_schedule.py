"""公布日期与代码冻结的研究费税规则。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal

from finboard_backtest.research_run.contracts import JsonValue, stable_checksum
from finboard_shared.types import InstrumentType, Market

STAMP_DUTY_SCHEDULE_KEY = "stamp_duty_schedule"
CHINA_STAMP_DUTY_V1 = "cn_stock_stamp_duty_v1"
_STOCK_RATES = ((date(2023, 8, 28), Decimal("0.0005")), (date(2008, 9, 19), Decimal("0.001")))
_EXEMPT = frozenset({InstrumentType.ETF, InstrumentType.BOND, InstrumentType.CONVERTIBLE})


def freeze_stamp_duty_schedule(overrides: Mapping[str, object]) -> dict[str, JsonValue] | None:
    if STAMP_DUTY_SCHEDULE_KEY not in overrides:
        return None
    if overrides[STAMP_DUTY_SCHEDULE_KEY] != CHINA_STAMP_DUTY_V1:
        raise ValueError(f"fee_config.{STAMP_DUTY_SCHEDULE_KEY} 仅支持 {CHINA_STAMP_DUTY_V1}")
    if "sell_tax_rate" in overrides:
        raise ValueError("stamp_duty_schedule 与固定 sell_tax_rate 只能选一个")
    stock_rules: list[JsonValue] = [
        {"effective_from": day.isoformat(), "sell_rate": str(rate)} for day, rate in _STOCK_RATES
    ]
    exempt_types: list[JsonValue] = [asset.value for asset in sorted(_EXEMPT)]
    payload: dict[str, JsonValue] = {
        "version": CHINA_STAMP_DUTY_V1,
        "match": "execution_date_market_instrument_type",
        "market": Market.A_SHARE.value,
        "buy_rate": "0",
        "stock_rules": stock_rules,
        "exempt_instrument_types": exempt_types,
        "unmatched": "asset_defaults",
    }
    return {**payload, "checksum": stable_checksum(payload)}


def verified_stamp_duty_schedule(
    fee_config: Mapping[str, object], overrides: Mapping[str, object],
) -> dict[str, JsonValue] | None:
    frozen = freeze_stamp_duty_schedule(overrides)
    if fee_config.get(STAMP_DUTY_SCHEDULE_KEY) != frozen:
        raise ValueError("frozen_stamp_duty_schedule_mismatch")
    return frozen


def historical_stamp_duty_rate(day: date, market: Market, asset: InstrumentType) -> float | None:
    """卖出费率。缺少适用制度时由原标的费率处理。"""
    if market is not Market.A_SHARE:
        return None
    if asset in _EXEMPT:
        return 0.0
    if asset is not InstrumentType.STOCK:
        return None
    for effective_from, rate in _STOCK_RATES:
        if day >= effective_from:
            return float(rate)
    raise ValueError(f"stamp_duty_date_not_covered: {day.isoformat()}")
