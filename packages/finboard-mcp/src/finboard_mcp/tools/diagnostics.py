"""研究诊断的受控只读接口 (#501)。"""

from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.context import Context

from finboard_app.period_performance import IntervalView, diagnostics_view
from finboard_app.research_diagnostics import (
    ComparisonDimension,
    compare_runs,
    daily_ledger,
    decision_projection,
    run_day,
)
from finboard_app.research_stress import stress_matrix
from finboard_mcp.context import McpAppContext, app_context
from finboard_mcp.envelope import ToolEnvelope
from finboard_mcp.execution import McpToolError, run_tool
from finboard_mcp.tools.workspace import sanitize


async def call(app: McpAppContext, operation: str, args: dict[str, Any]) -> ToolEnvelope:
    args = sanitize(args)

    async def perform() -> dict[str, Any]:
        async with app.session_maker() as session:
            try:
                if operation == "stress":
                    return await stress_matrix(session, actor="agent:mcp", **args)
                if operation == "interval":
                    return await diagnostics_view(session, **args)
                if operation == "compare":
                    return await compare_runs(session, **args)
                if operation == "daily_ledger":
                    return await daily_ledger(session, **args)
                if operation == "day":
                    return await run_day(session, **args)
                return await decision_projection(session, **args)
            except ValueError as exc:
                raise McpToolError(
                    "payload_too_large" if "payload_too_large" in str(exc) else "invalid_argument",
                    str(exc),
                ) from exc
            except LookupError as exc:
                raise McpToolError("not_found", str(exc)) from exc

    return await run_tool(
        audit=app.audit,
        tool_name=f"finboard.diagnostics.{operation}",
        arguments=args,
        handler=perform,
    )


def register(mcp: MCPServer) -> None:
    @mcp.tool(name="finboard_research_stress", description="冻结基线生成有限费用/滑点/资金压力矩阵;operation=plan/get只读,queue显式入队;最多24档;2Bar延迟unsupported。")
    async def stress(baseline_run_id: str, plan_key: str, operation: str = "plan",
                     cost_multipliers: list[float] | None = None, slippage_bps: list[float] | None = None,
                     capitals: list[str] | None = None, execution_delay_bars: list[int] | None = None,
                     ctx: Context = None,  # type: ignore[assignment]
                     ) -> ToolEnvelope:
        return await call(app_context(ctx), "stress", {"baseline_run_id": baseline_run_id, "plan_key": plan_key,
            "operation": operation, "cost_multipliers": cost_multipliers, "slippage_bps": slippage_bps,
            "capitals": capitals, "execution_delay_bars": execution_delay_bars})
    @mcp.tool(
        name="finboard_run_diagnostics",
        description=(
            "显式日期闭区间/逐年确定性指标。full 默认含成交和 Markdown。rf=0/ddof=1。"
            "view=performance 仅限已完成运行。按估值日核对冻结基准、现金代理与最近两段 12 个月。"
            "不加载决策产物。缺失项不作零收益。事后分段不能替代新样本外验证。"
            "view=capital 只读已完成运行在区间内的三档资金可行性,统计同一目标从现金起步的比较,"
            "不计算收益。按决策日和输入签名配对,无记录单列,yearly 不适用。"
        ),
    )
    async def interval(
        run_id: str, start: str, end: str, yearly: bool = True,
        view: IntervalView = "full",
        ctx: Context = None,  # type: ignore[assignment]
    ) -> ToolEnvelope:
        return await call(
            app_context(ctx),
            "interval",
            {"run_id": run_id, "start": start, "end": end, "yearly": yearly, "view": view},
        )

    @mcp.tool(
        name="finboard_run_compare",
        description="2-6个冻结run可比性检查(research.read);允许差异见schema,initial_capital映射capital;未知值返回invalid_argument。",
    )
    async def comparison(
        run_ids: list[str], allowed_differences: list[ComparisonDimension] | None = None,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> ToolEnvelope:
        return await call(
            app_context(ctx),
            "compare",
            {"run_ids": run_ids, "allowed_differences": allowed_differences},
        )

    @mcp.tool(
        name="finboard_decision_projection",
        description=(
            "SQL先投影/分页;阶段/字段白名单;最多200条/256KiB,单决策同样护栏;"
            "附total/next_offset/trace/checksum。orders 可选 raw_open、instruction_id 复核开盘和续单。"
        ),
    )
    async def projection(
        run_id: str,
        stage: str = "features",
        decision_id: str | None = None,
        symbol: str | None = None,
        fields: list[str] | None = None,
        limit: int = 100,
        offset: int = 0,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> ToolEnvelope:
        return await call(
            app_context(ctx),
            "projection",
            {
                "run_id": run_id,
                "stage": stage,
                "decision_id": decision_id,
                "symbol": symbol,
                "fields": fields,
                "limit": limit,
                "offset": offset,
            },
        )

    @mcp.tool(
        name="finboard_run_day",
        description=(
            "按观察日 trade_date 查询当日账本和截至当日最近决策。省略日期取最后一次决策。"
            "stage 如 orders/fills/signals,按 symbol 可选过滤,最多100行。"
            "阶段行包含决策后的执行,成交看 filled_at。返回可打开的复盘链接。"
        ),
    )
    async def day(
        run_id: str, trade_date: str | None = None, stage: str = "orders",
        symbol: str | None = None, limit: int = 20, offset: int = 0,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> ToolEnvelope:
        return await call(app_context(ctx), "day", {
            "run_id": run_id, "trade_date": trade_date, "stage": stage,
            "symbol": symbol, "limit": limit, "offset": offset,
        })

    @mcp.tool(
        name="finboard_run_daily_ledger",
        description=(
            "只读:按交易日起止闭区间查询冻结日账本,含无调仓日。"
            "SQL 按日期过滤、分页,最多 200 行/256 KiB。返回 trade_date、equity、cash、"
            "corporate_action_receivable、corporate_action_events、结果 checksum 和 next_offset。"
            "旧运行未记录的金额为 null。ledger_available 表示运行是否保存了日权益。"
        ),
    )
    async def ledger(
        run_id: str,
        start: str,
        end: str,
        limit: int = 100,
        offset: int = 0,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> ToolEnvelope:
        return await call(
            app_context(ctx), "daily_ledger",
            {"run_id": run_id, "start": start, "end": end, "limit": limit, "offset": offset},
        )
