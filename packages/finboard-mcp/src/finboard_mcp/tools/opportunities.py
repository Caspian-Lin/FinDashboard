"""Controlled, read-only access to opportunity studies."""

from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.context import Context

from finboard_app.opportunity_carry import CarryScan, scan_carry
from finboard_app.opportunity_study import OpportunityRequest, opportunities, single_page
from finboard_mcp.context import McpAppContext, app_context
from finboard_mcp.envelope import ToolEnvelope
from finboard_mcp.execution import McpToolError, run_tool
from finboard_mcp.tools.workspace import sanitize


async def call(app: McpAppContext, args: dict[str, Any], *, carry: bool = False) -> ToolEnvelope:
    clean = sanitize(args)

    async def perform() -> dict[str, Any]:
        async with app.session_maker() as session:
            try:
                if carry:
                    return await scan_carry(session, CarryScan.model_validate(clean))
                return await opportunities(session, OpportunityRequest.model_validate(clean))
            except ValueError as exc:
                code = str(exc)
                raise McpToolError(
                    "invalid_argument",
                    code if code.startswith("opportunity_") else "opportunity_invalid_request",
                ) from exc
            except LookupError as exc:
                raise McpToolError("not_found", "opportunity_release_missing") from exc
            except RuntimeError as exc:
                if str(exc) != "opportunity_busy":
                    raise
                raise McpToolError("conflict", "opportunity_busy") from exc

    return await run_tool(
        audit=app.audit,
        tool_name="finboard.opportunity.carry.scan" if carry else "finboard.opportunities",
        # The common sensitive flag only truncates. Never pass the budget or watchlist.
        arguments={
            k: clean.get(k)
            for k in ("mode", "as_of", "sessions", "target", "offset", "follow_until", "cost_model")
        },
        handler=perform,
    )


def register(mcp: MCPServer) -> None:
    @mcp.tool(
        name="finboard_opportunity_carry_scan",
        description=(
            "D 连续分红。用本机已登记数据按空仓复排,每页 80 只。"
            "budget 为 5000(默认)、10000、50000、100000、200000 元之一,分页必须同档。"
            "未指定发布时优先最新截止日,同日优先覆盖范围大的发布。"
            "续页原样传 as_of、4 个 releases,offset 取 next_offset。只在末页 ranking.complete 时展示前三。"
            "ranking.reference 按次日平开假设试算首选股数和目标。仅研究,无独立验证,没有下单能力。"
        ),
    )
    async def carry_scan(
        as_of: str | None = None,
        releases: list[str] | None = None,
        offset: int = 0,
        budget: int = 5000,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> ToolEnvelope:
        return await call(
            app_context(ctx),
            {"as_of": as_of, "releases": releases, "offset": offset, "budget": budget},
            carry=True,
        )

    @mcp.tool(
        name="finboard_opportunity_single",
        description=(
            "单持仓历史复核。按多因子排名首选,附对照、限制和前 3 名贡献。"
            "D 的 budget 可选 5000(默认)、10000、50000、100000、200000,其余方案不传。"
            "D 可用 flat_interval=12m、prior_12m、3m、6m、all、年份或 rolling_YYYY-MM,"
            "单独读取区间首日空仓重算的决定行,不可同时传 day。flat.equal_opening 为等额市值空仓对照。"
            "comparison 比较分年、近期及滚动年度的净收益、价格指数、活期与短期国债估算。"
            "met 按含费投入,met_on_cash 按每笔买入前全部现金计。滚动窗口重叠。"
            "exposure.indices 另按上个收盘的股票占比计算指数收益,其余现金零息。"
            "study=carry 查看连续分红的历史探索、到期续持与冻结日空仓排名,original 查看原留段。"
            "含扣费年化、夏普、费用假设与双倍成本。区分持仓目标和假设次日平开的参考价。"
            "上述两组按决定日倒序,day 可选 YYYY-MM-DD,只筛选决定行。prior 只含当时已知退出,"
            "comparison、outcomes 与交易执行为事后证据。study=large_move 查 60 日 20% 探索,"
            "按方案分页且不传 day,区分触及、确认与扣费达标。含 5000 和 50000 元,S/T/V 另有大单对照。"
            "study=selective 查 5 万元低频筛选,按方案分页,不传 day。首看主对照和分段,避免从小样本推断胜率。"
            "limit 1-10。只读,未独立验证,不预测未来。"
        ),
    )
    async def single(
        study: str = "carry",
        day: str | None = None,
        offset: int = 0,
        limit: int = 3,
        budget: int | None = None,
        flat_interval: str | None = None,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> ToolEnvelope:
        app = app_context(ctx)

        async def perform() -> dict[str, Any]:
            try:
                return single_page(
                    day=sanitize(day),
                    offset=offset,
                    limit=limit,
                    study=sanitize(study) or "",
                    budget=budget,
                    flat_interval=sanitize(flat_interval),
                )
            except ValueError as exc:
                raise McpToolError("invalid_argument", "opportunity_single_invalid_query") from exc

        return await run_tool(
            audit=app.audit,
            tool_name="finboard.opportunity.single",
            arguments={
                "study": sanitize(study),
                "day": sanitize(day),
                "flat_interval": sanitize(flat_interval),
                "offset": offset,
                "limit": limit,
            },
            handler=perform,
        )

    @mcp.tool(
        name="finboard_opportunities",
        description=(
            "手动做多研究。evidence 看历史,study 传 1-20 个沪深主板代码,scan 每页 80 只。"
            "保持 releases、as_of、参数和 next_offset。只在末页 ranking.complete 时引用 C 筛选 F 排名。"
            "study 的 target_review 按观察日分全期、近 365 日和此前,净达标率只看完成退出。"
            "默认按最新截止日解析,同日优先覆盖更多所查代码或更大扫描范围。显式发布不替换。"
            "各段按含费投入,另读 on_budget 以全预算计入空闲资金,对照净达标与配对超额。"
            "案例和跟进的 budget_return、budget_met 需在完整配对后读取。"
            "comparisons 用入场至退出开盘的沪深300、活期和3个月国债参照,缺配对不报超额。"
            "examples[].observed 截至原观察日,follow.observed 截至后续日。"
            "日线事后核对的触价、确认、开盘参考并非成交,仅原 closed 计入净达标率。"
            "mode=target 独立试算保本、名义及扣费净达标卖价。必传 entry_cents 正整数分、"
            "cost_model=screen(规则 C) 或 single(单持仓),可传 target=1-30 整数百分比、"
            "budget=1-500000 整元。不传标的、日期、发布或观察期。"
            "可选 exit_cents 以整数分试算自定卖价的净盈亏与达标差额。capital_options 是同一组价格下五档本金的结果。"
            "lot_window 给出同手数的整元预算范围、最低佣金差额及相同卖价下多一手的试算。"
            "net_target 按含费投入,budget_target 按全部单笔本金,闲置现金不计息。"
            "未验证,不推断未来概率,不代客下单。"
        ),
    )
    async def review(
        mode: str = "evidence",
        symbols: list[str] | None = None,
        as_of: str | None = None,
        releases: list[str] | None = None,
        follow_until: str | None = None,
        follow_releases: list[str] | None = None,
        budget: int = 5000,
        sessions: int = 10,
        target: int = 5,
        offset: int = 0,
        entry_cents: int | None = None,
        exit_cents: int | None = None,
        cost_model: str | None = None,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> ToolEnvelope:
        return await call(
            app_context(ctx),
            {
                "mode": mode,
                "symbols": symbols or [],
                "as_of": as_of,
                "releases": releases,
                "follow_until": follow_until,
                "follow_releases": follow_releases,
                "budget": budget,
                "sessions": sessions,
                "target": target,
                "offset": offset,
                "entry_cents": entry_cents,
                "exit_cents": exit_cents,
                "cost_model": cost_model,
            },
        )
