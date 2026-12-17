"""从冻结期货分钟数据和结算记录导出模拟盘事件。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime

from finboard_data.futures_inputs import FuturesEventKind, normalize_futures_symbol
from finboard_data.releases import FrozenReleaseProvider, ReleaseDatasetKind
from finboard_shared.types import BarPeriod, Market


async def futures_replay_events(
    daily: FrozenReleaseProvider,
    intraday: FrozenReleaseProvider,
    symbols: Sequence[str],
    start: date,
    end: date,
) -> tuple[list[dict[str, str | bool]], int]:
    """生成可幂等补投的 REST 事件, 另返回未转为可撮合事件的 L1 快照数。"""
    if daily.release.dataset_kind is not ReleaseDatasetKind.FUTURES_EXECUTION_DAILY:
        raise ValueError("需提供 futures_execution_daily 发布")
    if intraday.release.dataset_kind is not ReleaseDatasetKind.FUTURES_INTRADAY:
        raise ValueError("需提供 futures_intraday 发布")
    if not daily.verify_files or not intraday.verify_files or start > end:
        raise ValueError("期货回放要求校验文件和有效的交易日窗口")
    codes = sorted({normalize_futures_symbol(symbol) for symbol in symbols})
    if not codes:
        raise ValueError("至少需要一个具体交割月合约")
    events: list[tuple[datetime, int, dict[str, str | bool]]] = []
    snapshot_count = 0
    for symbol in codes:
        day_rows = await daily.fetch_futures_execution_daily(symbol, start, end)
        minute_rows = await intraday.fetch_futures_intraday(
            symbol,
            start,
            end,
            allow_unverified_samples=True,
        )
        if not day_rows or not minute_rows:
            raise ValueError(f"冻结发布缺少待回放合约的日表或盘中记录: {symbol}")
        by_day = {row.trade_date: row for row in day_rows}
        contract = {
            "symbol": symbol,
            "market": Market.FUTURE.value,
            "contract_id": symbol.split(".")[0],
        }
        for sample in minute_rows:
            expected = by_day.get(sample.trade_date)
            if (
                expected is None
                or not expected.session_open_at <= sample.event_at <= expected.session_close_at
            ):
                raise ValueError(f"盘中数据与冻结时段不符: {symbol} {sample.trade_date}")
            if sample.kind is FuturesEventKind.L1_SNAPSHOT:
                snapshot_count += 1
                continue
            if sample.available_at > expected.available_at:
                raise ValueError(f"分钟数据晚于当日结算到达: {symbol} {sample.trade_date}")
            assert sample.close is not None
            assert sample.volume is not None
            assert sample.amount is not None
            reference = sample.close
            # 分钟结束后才看得到整分钟成交量。以结束时最后价作为价格代理。
            event: dict[str, str | bool] = {
                **contract,
                "source_event_id": (
                    f"futures-minute:{intraday.release.release_checksum}:"
                    f"{symbol}:{sample.trade_date}:{sample.sequence}"
                ),
                "period": BarPeriod.M1.value,
                "timestamp": sample.event_at.isoformat(),
                "available_at": sample.available_at.isoformat(),
                "trade_date": sample.trade_date.isoformat(),
                "phase": "continuous",
                "tradable": sample.volume > 0,
                "open": str(reference),
                "high": str(reference),
                "low": str(reference),
                "close": str(reference),
                "volume": str(sample.volume),
                "amount": str(sample.amount),
                "observable_volume": str(sample.volume),
            }
            events.append((sample.available_at, 0, event))
        for row in day_rows:
            source_id = f"{daily.release.release_checksum}:{symbol}:{row.trade_date}"
            metadata = {
                **contract,
                "period": BarPeriod.D1.value,
                "timestamp": row.session_close_at.isoformat(),
                "available_at": row.available_at.isoformat(),
                "trade_date": row.trade_date.isoformat(),
            }
            if row.close is not None:
                close: dict[str, str | bool] = {
                    **metadata,
                    "source_event_id": f"futures-close:{source_id}",
                    "phase": "close",
                    "open": str(row.open),
                    "high": str(row.high),
                    "low": str(row.low),
                    "close": str(row.close),
                    "volume": str(row.volume),
                    "amount": str(row.amount),
                }
                events.append((row.available_at, 1, close))
            price = str(row.settlement_price)
            settlement: dict[str, str | bool] = {
                **metadata,
                "source_event_id": f"futures-settlement:{source_id}",
                "phase": "settlement",
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": "0",
                "amount": "0",
                "settlement_price": price,
            }
            events.append((row.available_at, 2, settlement))
    events.sort(key=lambda entry: (entry[0], entry[1], str(entry[2]["source_event_id"])))
    return [entry[2] for entry in events], snapshot_count
