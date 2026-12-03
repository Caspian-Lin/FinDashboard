"""BaoStock 沪深股票历史行情,按来源单独存储和校验。"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo

import baostock
from baostock.util import socketutil

from finboard_data.cache import ParquetCache
from finboard_shared.models import Bar, Symbol
from finboard_shared.types import BarPeriod, Market

_ADJUSTMENTS = {"none": "3", "qfq": "2", "hqfq": "1"}
_FREQUENCIES = {
    BarPeriod.D1: "d",
    BarPeriod.M5: "5",
    BarPeriod.M15: "15",
    BarPeriod.M30: "30",
    BarPeriod.H1: "60",
}
_SESSION_LOCK = Lock()
_SHANGHAI = ZoneInfo("Asia/Shanghai")
BAOSTOCK_CACHE_DIR = Path("data_cache") / "baostock"


class _BoundedSocket(socket.socket):
    def recv(self, bufsize: int, flags: int = 0) -> bytes:
        result = super().recv(bufsize, flags)
        if not result:
            # SDK 0.8.9 的接收循环会在 EOF 后反复 recv,必须转为它能处理的网络错误。
            raise ConnectionError("BaoStock 上游关闭连接")
        return result


@contextmanager
def baostock_session() -> Iterator[None]:
    """SDK 使用进程级 socket,序列化登录及查询并限定网络等待。"""
    with _SESSION_LOCK:
        original = socketutil.SocketUtil.connect
        with _BoundedSocket(socket.AF_INET, socket.SOCK_STREAM) as connection:
            connection.settimeout(20)

            def connect(_self: object) -> None:
                connection.connect(
                    (socketutil.cons.BAOSTOCK_SERVER_IP, socketutil.cons.BAOSTOCK_SERVER_PORT)
                )
                socketutil.context.default_socket = connection

            socketutil.SocketUtil.connect = connect
            try:
                _check_result(baostock.login())
            finally:
                socketutil.SocketUtil.connect = original
            try:
                yield
            finally:
                baostock.logout()


def _check_result(result: object) -> None:
    code = getattr(result, "error_code", None)
    if code != "0":
        raise RuntimeError(f"BaoStock 请求失败 {code}: {getattr(result, 'error_msg', '')}")


def history_rows(
    code: str, fields: str, start: date, end: date, frequency: str, adjustment: str
) -> list[dict[str, str]]:
    """在已有会话中读取一个标的,校验上游复权口径。"""
    ticker, market = code.split(".")
    upstream_code = f"{market.lower()}.{ticker}"
    flag = _ADJUSTMENTS[adjustment]
    response = baostock.query_history_k_data_plus(
        upstream_code,
        fields,
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        frequency=frequency,
        adjustflag=flag,
    )
    _check_result(response)
    rows = []
    while response.next():
        row = dict(zip(response.fields, response.get_row_data(), strict=True))
        if row["code"] != upstream_code or row["adjustflag"] != flag:
            raise ValueError("BaoStock 返回的标的或复权标记与请求不符")
        if not start <= date.fromisoformat(row["date"]) <= end:
            raise ValueError("BaoStock 返回了请求窗口外的行情")
        rows.append(row)
    _check_result(response)
    return rows


class BaoStockProvider:
    """同步 SDK 在后台线程查询。日线缓存仅在来源相同的情况下复用。"""

    def __init__(
        self,
        *,
        use_cache: bool = True,
        read_cache_max_bytes: int | None = None,
    ) -> None:
        self._cache = (
            ParquetCache(BAOSTOCK_CACHE_DIR, read_cache_max_bytes=read_cache_max_bytes)
            if use_cache
            else None
        )

    async def fetch_bars(
        self,
        symbol: Symbol,
        period: BarPeriod,
        start: date,
        end: date,
        *,
        adjust: str = "qfq",
    ) -> list[Bar]:
        if (
            symbol.market is not Market.A_SHARE
            or len(symbol.code) != 9
            or not symbol.code[:6].isascii()
            or not symbol.code[:6].isdigit()
            or not symbol.code.endswith((".SH", ".SZ"))
        ):
            raise ValueError("BaoStock 仅支持沪深 A 股市场标的")
        if period not in _FREQUENCIES or adjust not in _ADJUSTMENTS:
            raise ValueError("BaoStock 支持日线、5/15/30/60 分钟及 none/qfq/hqfq")
        if end < start:
            raise ValueError("开始日期不得晚于结束日期")

        cache = self._cache
        if cache is not None:
            metadata = await cache.metadata_for(symbol, period, adjust)
            if (
                metadata is not None
                and metadata.source == "baostock"
                and metadata.covers(start, end)
            ):
                return ParquetCache.filter_by_date(
                    await cache.read(symbol, period, adjust), start, end
                )

        daily = period is BarPeriod.D1
        fields = "date,code,open,high,low,close,volume,amount,adjustflag"
        fields += ",tradestatus" if daily else ",time"

        def fetch() -> list[Bar]:
            with baostock_session():
                rows = history_rows(symbol.code, fields, start, end, _FREQUENCIES[period], adjust)
            bars = []
            for row in rows:
                if daily and row["tradestatus"] != "1":
                    continue
                if daily:
                    timestamp = datetime.combine(
                        date.fromisoformat(row["date"]), time.min, tzinfo=UTC
                    )
                else:
                    closing_time = datetime.strptime(row["time"][:14], "%Y%m%d%H%M%S")
                    timestamp = (
                        closing_time.replace(tzinfo=_SHANGHAI)
                        - timedelta(minutes=int(_FREQUENCIES[period]))
                    ).astimezone(UTC)
                bars.append(
                    Bar(
                        symbol,
                        period,
                        timestamp,
                        Decimal(row["open"]),
                        Decimal(row["high"]),
                        Decimal(row["low"]),
                        Decimal(row["close"]),
                        Decimal(row["volume"] or "0"),
                        Decimal(row["amount"] or "0"),
                        "baostock",
                    )
                )
            return sorted(bars, key=lambda bar: bar.timestamp)

        bars = await asyncio.to_thread(fetch)
        if cache is not None and bars:
            existing = await cache.read(symbol, period, adjust)
            if existing and {bar.source for bar in existing} != {"baostock"}:
                raise ValueError("现有缓存含其他来源,请使用按来源冻结的数据包")
            await cache.merge(
                symbol, period, adjust, bars, existing_bars=existing, covered_ranges=((start, end),)
            )
        return bars

    async def update_cache(
        self,
        symbol: Symbol,
        period: BarPeriod,
        start: date,
        end: date,
        *,
        adjust: str = "qfq",
    ) -> bool:
        return bool(await self.fetch_bars(symbol, period, start, end, adjust=adjust))

    async def update_cache_batch(
        self,
        symbols: list[Symbol],
        period: BarPeriod,
        start: date,
        end: date,
        *,
        adjust: str = "qfq",
        on_progress: Callable[[str, int, int], None] | None = None,
        on_error: Callable[[str, str], None] | None = None,
    ) -> dict[str, bool]:
        results = {}
        for index, symbol in enumerate(symbols, 1):
            try:
                results[symbol.code] = await self.update_cache(
                    symbol, period, start, end, adjust=adjust
                )
            except (OSError, ValueError, RuntimeError) as exc:
                results[symbol.code] = False
                if on_error is not None:
                    on_error(symbol.code, str(exc))
            if on_progress is not None:
                on_progress(symbol.code, index, len(symbols))
        return results
