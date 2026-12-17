"""查股与冻结样例,只读且复用目录的有界读取。"""

from __future__ import annotations

from datetime import date as business_date
from datetime import datetime
from typing import Any, cast

from mcp.server import MCPServer
from mcp.server.mcpserver.context import Context

from finboard_backtest.data_catalog.symbol import dataset_sample, symbol_review
from finboard_backtest.data_catalog.symbol_sources import ReviewError, find_symbols
from finboard_mcp.context import McpAppContext, app_context
from finboard_mcp.envelope import ToolEnvelope
from finboard_mcp.execution import McpToolError, run_tool
from finboard_mcp.tools._serde import to_jsonable


async def _query(app: McpAppContext, tool_name: str, params: dict[str, Any]) -> ToolEnvelope:
    async def _do() -> dict[str, Any]:
        try:
            async with app.session_maker() as session:
                if tool_name == "finboard.dataset.sample":
                    result = await dataset_sample(session, **params)
                elif params.get("symbol"):
                    result = await symbol_review(
                        session, params["symbol"], day=params["date"], release=params["release"],
                        run=params["run"], limit=params["limit"],
                    )
                elif params.get("run") or params.get("date"):
                    raise ReviewError("symbol_required", "按运行或日期查看须指定完整标的代码。", 422)
                else:
                    result = {"items": await find_symbols(session, params["q"], params["release"])}
                return cast(dict[str, Any], to_jsonable(result))
        except ReviewError as exc:
            raise McpToolError(
                "not_found" if exc.status == 404 else "invalid_argument" if exc.status == 422 else "conflict",
                f"{exc.code}: {exc}",
            ) from exc

    return await run_tool(
        audit=app.audit, tool_name=tool_name, arguments=to_jsonable(params), handler=_do,
    )


def register(mcp: MCPServer) -> None:
    @mcp.tool(
        name="finboard_dataset_sample",
        description="只读冻结发布的真实样例与字段字典。可指定标的、含时区的 as_of、limit 1-10。返回来源及 Web 相对链接。",
    )
    async def _sample(
        release: str, symbol: str | None = None, as_of: datetime | None = None, limit: int = 3,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> ToolEnvelope:
        return await _query(app_context(ctx), "finboard.dataset.sample", {
            "release": release, "symbol": symbol, "as_of": as_of, "limit": limit,
        })

    @mcp.tool(
        name="finboard_symbol_review",
        description=(
            "只读查股。传 q 搜中文名称/代码,传完整 symbol 看指定 date 截止的日线、量、MACD、估值、财报。"
            "release 限定日线发布,run + date 严格锁定原决策。limit 1-250。观察数据不等于策略决策依据。"
        ),
    )
    async def _review(
        symbol: str | None = None, q: str = "", date: business_date | None = None,
        release: str | None = None, run: str | None = None, limit: int = 20,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> ToolEnvelope:
        return await _query(app_context(ctx), "finboard.symbol.review", {
            "symbol": symbol, "q": q, "date": date, "release": release, "run": run, "limit": limit,
        })
