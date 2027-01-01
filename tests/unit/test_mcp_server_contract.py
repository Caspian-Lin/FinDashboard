"""MCP server 契约测试 —— 通过内存 ``Client`` 验证工具暴露与权限矩阵。

不启动真实传输(``Client(mcp)`` 直连 server 对象),验证:

* 工具集命名空间正确;
* 实盘能力(下单 / 撤单 / 持仓 / Kill Switch / broker)未被暴露为工具;
* 工具调用返回统一信封结构;
* 越权请求经权限矩阵映射为 ``denied``。
"""

from __future__ import annotations

from typing import Any

from mcp import Client

from finboard_mcp import build_mcp_server
from finboard_mcp.audit import AuditRecorder
from finboard_mcp.envelope import ToolEnvelope
from finboard_mcp.execution import run_tool
from finboard_mcp.identity import McpClientIdentity
from finboard_mcp.scopes import (
    SCOPE_PRESETS,
    TOOL_SCOPES,
    VALID_SCOPES,
    arm_scope_enforcement,
    identity_has_scopes,
    reset_scope_policy,
)

#: 只读客户端(readonly 预设)身份。
_READONLY_IDENTITY = McpClientIdentity(
    client_id="MC-readonly", name="readonly", scopes=frozenset({"research.read"})
)
#: 全权身份(等价旧共享 token;仅用于验证“作用域足够时不会被误拒”)。
_FULL_IDENTITY = McpClientIdentity(
    client_id="MC-full", name="full", scopes=frozenset(VALID_SCOPES)
)

_EXPECTED_TOOLS = {
    "finboard_run_diagnostics", "finboard_run_compare",
    "finboard_decision_projection", "finboard_research_stress",
    "finboard_source_check",
    "finboard_topic_read", "finboard_topic_write", "finboard_memory_page",
    "finboard_topic_interview_preview", "finboard_topic_interview_save",
    "finboard_strategy_explain", "finboard_decision_explain",
    # #110 研究记忆工具
    "finboard_memory_remember",
    "finboard_memory_list",
    "finboard_memory_get",
    "finboard_memory_forget",
    "finboard_memory_correct",
    "finboard_memory_confirm",
    "finboard_memory_archive",
    "finboard_run_list",
    "finboard_run_get",
    "finboard_run_artifacts",
    "finboard_run_daily_ledger",
    "finboard_run_day",
    "finboard_run_queue",
    "finboard_run_cancel",
    "finboard_run_replay",
    "finboard_run_lineage",
    # #518 研究操作审计
    "finboard_audit_query",
    # #515 课题发起运行 / 关联
    "finboard_topic_run_start",
    "finboard_topic_run_list",
    "finboard_topic_run_get",
    "finboard_topic_run_retry",
    "finboard_topic_run_cancel",
    "finboard_run_topics",
    # #516 课题内白名单动作(因子实验 / 沙箱执行 / OOS)
    "finboard_topic_action",
    # #124 数据查询工具
    "finboard_instrument_list",
    "finboard_instrument_get",
    "finboard_instrument_search",
    "finboard_dataset_release_list",
    "finboard_dataset_release_get",
    "finboard_dataset_release_diff",
    "finboard_dataset_manifest_list",
    "finboard_data_cache_status",
    "finboard_data_quality_check",
    "finboard_tushare_quota",
    "finboard_tushare_probe",
    "finboard_opportunities",
    "finboard_opportunity_single",
    "finboard_opportunity_carry_scan",
    # #509 全局数据目录工具(5 只读;不触发 sync/publish)
    "finboard_data_catalog_list",
    "finboard_data_catalog_get",
    "finboard_data_catalog_presence",
    "finboard_data_coverage_get",
    "finboard_dataset_release_instruments",
    "finboard_dataset_release_references",
    # #642 冻结样例与标的复盘
    "finboard_dataset_sample",
    "finboard_symbol_review",
    # #510 统一数据范围预览(1 只读;提交仍走 finboard_run_queue)
    "finboard_data_scope_preview",
    # #511 补数请求工具(2 只读 + 2 写;预检/提交/查询/取消)
    "finboard_data_bundle_export",
    "finboard_data_bundle_status",
    "finboard_data_backfill_preview",
    "finboard_data_backfill_submit",
    "finboard_data_backfill_list",
    "finboard_data_backfill_cancel",
    # #125 因子实验室工具
    "finboard_factor_catalog",
    "finboard_feature_snapshot_list",
    "finboard_feature_snapshot_get",
    "finboard_feature_snapshot_create",
    "finboard_feature_snapshot_job_start",
    "finboard_feature_snapshot_job_status",
    "finboard_factor_signal_list",
    "finboard_factor_signal_get",
    "finboard_factor_experiment_list",
    "finboard_factor_experiment_get",
    "finboard_factor_experiment_create",
    "finboard_factor_experiment_sync_validation",
    # #126 策略规格工具(8 只读 + 8 写)
    "finboard_strategy_registry",
    "finboard_strategy_template",
    "finboard_strategy_list",
    "finboard_strategy_history",
    "finboard_strategy_version_get",
    "finboard_strategy_diff",
    "finboard_preset_list",
    "finboard_preset_get",
    "finboard_strategy_validate",
    "finboard_strategy_draft_create",
    "finboard_strategy_supersede",
    "finboard_strategy_publish",
    "finboard_strategy_rollback",
    "finboard_preset_create",
    "finboard_preset_update",
    "finboard_preset_delete",
    # #127 回测工具(3 只读 + 2 写)
    "finboard_backtest_strategy_list",
    "finboard_backtest_run",
    "finboard_backtest_history_list",
    "finboard_backtest_history_get",
    "finboard_backtest_history_delete",
    # #175 批量参数网格回测工具(1 只读 + 1 写)
    "finboard_backtest_grid_submit",
    "finboard_backtest_grid_get",
    # #127 模拟盘工具(10 只读 + 8 写)
    "finboard_sim_account_list",
    "finboard_sim_account_get",
    "finboard_sim_account_create",
    "finboard_sim_session_list",
    "finboard_sim_session_get",
    "finboard_sim_session_create",
    "finboard_sim_session_start",
    "finboard_sim_session_pause",
    "finboard_sim_session_stop",
    "finboard_sim_session_reset",
    "finboard_sim_decision_submit",
    "finboard_sim_order_cancel",
    "finboard_sim_orders",
    "finboard_sim_fills",
    "finboard_sim_positions",
    "finboard_sim_ledger",
    "finboard_sim_audit",
    "finboard_sim_report",
    # #139 模拟盘补全工具(3 写:archive / market_event / evaluate)
    "finboard_sim_session_archive",
    "finboard_sim_market_event",
    "finboard_sim_session_evaluate",
    # #128 portfolio 计算工具(4 个纯计算)
    "finboard_portfolio_allocate",
    "finboard_portfolio_sizing",
    "finboard_portfolio_feasibility",
    "finboard_portfolio_attribution",
    # #136 任务队列工具(2 只读 + 2 写)+ #221 归档(2 写)+ #443 等待(1 只读)
    "finboard_job_list",
    "finboard_job_get",
    "finboard_job_wait",
    "finboard_job_enqueue",
    "finboard_job_cancel",
    "finboard_job_archive",
    "finboard_job_unarchive",
    # #137 数据写操作工具(10 写 + 2 只读)
    "finboard_data_fetch",
    "finboard_data_sync_universe",
    "finboard_data_bulk_download_start",
    "finboard_data_quality_repair",
    "finboard_dataset_release_publish",
    "finboard_data_config_get",
    "finboard_data_config_update",
    "finboard_etf_sync",
    "finboard_etf_batch_confirm",
    "finboard_etf_update",
    "finboard_etf_review_queue",
    # #138 验证实验工具(2 只读 + 4 写)+ #233 执行入队(1 写)
    "finboard_validation_experiment_create",
    "finboard_validation_experiment_list",
    "finboard_validation_experiment_get",
    "finboard_validation_experiment_reject",
    "finboard_validation_experiment_add_trial",
    "finboard_validation_experiment_delete",
    "finboard_validation_experiment_run",
    # #140 自选股工具(2 只读 + 5 写)
    "finboard_watchlist_list",
    "finboard_watchlist_get",
    "finboard_watchlist_create",
    "finboard_watchlist_update",
    "finboard_watchlist_delete",
    "finboard_watchlist_add_symbols",
    "finboard_watchlist_remove_symbol",
    # #141 报告聚合与导出工具(3 只读)
    "finboard_report_run",
    "finboard_report_backtest",
    "finboard_report_export",
    # #215/#219 研究代码仓库工具(2 只读 + 3 写;提交/晋级治理,不执行代码)
    "finboard_research_code_submit",
    "finboard_research_code_list",
    "finboard_research_code_get",
    "finboard_research_code_rollback",
    "finboard_research_code_promote",
    # #216 研究代码沙箱执行工具(1 只读 + 1 写;一次性 Docker 容器)
    "finboard_research_code_run",
    "finboard_research_code_run_get",
    # #360 因子序列工件工具(1 只读 + 1 写;内容寻址缓存 + 托管重建)
    "finboard_factor_series_get",
    "finboard_factor_series_build",
}

# 永久不得暴露的实盘 / 凭证能力关键字。
# 注意:``finboard_sim_*`` 工具操作模拟盘(simulation_* 表,SIM-* ID),其名称含
# order/fill/position/cancel/trade 等词是模拟域语义,不是实盘能力,因此豁免。
_FORBIDDEN_KEYWORDS = (
    "kill_switch",
    "killswitch",
    "broker",
    "qmt",
    "ctp",
    "credential",
    "api_key",
)
# 对非 sim_ 工具额外检查的实盘交易动词(模拟盘工具豁免)。
# 注意:``finboard_job_*``(#136)操作 background_jobs 表(研究/数据域任务队列),
# 其 ``cancel`` 属研究域协作式取消(非实盘撤单),与 ``finboard_run_*`` 同理豁免。
_LIVE_TRADING_VERBS = ("order", "fill", "cancel", "buy", "sell", "trade", "position")


async def _tool_names() -> set[str]:
    mcp = build_mcp_server()
    async with Client(mcp) as client:
        result = await client.list_tools()
        return {t.name for t in result.tools}


class TestToolExposure:
    async def test_expected_tools_registered(self) -> None:
        # #157:精确相等 —— 新增/删除工具必须同步本清单与文档(#123 同步规范)。
        assert await _tool_names() == _EXPECTED_TOOLS

    async def test_tool_scopes_cover_all_registered_tools(self) -> None:
        """#517:TOOL_SCOPES 必须与注册工具集一一对应(集合相等,不锁数量)。

        #519:去掉 ``len(names) == 155`` 这类字面量 —— 新增 / 删除工具应改
        ``scopes.py``,而不是改这里的数字;双向集合相等才是契约本体。
        """
        names = await _tool_names()
        assert set(TOOL_SCOPES) == names
        assert TOOL_SCOPES["finboard_dataset_sample"] == {"research.read"}
        assert TOOL_SCOPES["finboard_data_catalog_presence"] == {"research.read"}
        assert TOOL_SCOPES["finboard_symbol_review"] == {"research.read"}
        for tool_name, scopes in TOOL_SCOPES.items():
            assert scopes, f"{tool_name} 没有声明作用域"
            assert scopes <= VALID_SCOPES, f"{tool_name} 含未知作用域 {scopes - VALID_SCOPES}"
            assert "*" not in scopes, f"{tool_name} 不得使用通配作用域"

    async def test_compare_schema_advertises_canonical_dimensions_and_alias(self) -> None:
        from finboard_app.research_diagnostics import COMPARISON_DIMENSIONS
        from finboard_mcp.server import tool_catalog_summary

        mcp = build_mcp_server()
        catalog = await tool_catalog_summary(mcp)
        assert catalog == await tool_catalog_summary(build_mcp_server())
        assert catalog["tool_count"] == len(TOOL_SCOPES)
        async with Client(mcp) as client:
            compare = next(tool for tool in (await client.list_tools()).tools if tool.name == "finboard_run_compare")
        field = compare.input_schema["properties"]["allowed_differences"]
        choices = next(item["items"]["enum"] for item in field["anyOf"] if item["type"] == "array")
        assert choices == [*COMPARISON_DIMENSIONS, "initial_capital"]

    async def test_scope_presets_are_valid_subsets(self) -> None:
        """#517:预设只由合法作用域组成,readonly 只读、topic-writer 不含 data.write。"""
        assert set(SCOPE_PRESETS) == {"readonly", "topic-writer", "data-operator"}
        for name, scopes in SCOPE_PRESETS.items():
            assert scopes, name
            assert scopes <= VALID_SCOPES, name
        assert SCOPE_PRESETS["readonly"] == frozenset({"research.read"})
        assert "data.write" not in SCOPE_PRESETS["topic-writer"]
        assert "data.write" in SCOPE_PRESETS["data-operator"]

    async def test_topic_run_descriptions_match_replay_cancel_guards(self) -> None:
        """#515: MCP descriptions must not promise failed-run retry or cancel."""

        mcp = build_mcp_server()
        async with Client(mcp) as client:
            tools = {tool.name: tool.description or "" for tool in (await client.list_tools()).tools}
        retry = tools["finboard_topic_run_retry"]
        assert "completed/interrupted" in retry
        assert "failed/cancelled" in retry
        assert "run_not_replayable" in retry
        cancel = tools["finboard_topic_run_cancel"]
        assert "queued/running/interrupted" in cancel
        assert "completed/failed/cancelled" in cancel
        assert "run_terminal" in cancel

    async def test_no_live_trading_tools_exposed(self) -> None:
        names = await _tool_names()
        for name in names:
            lowered = name.lower()
            # 绝对禁止的关键字(broker / kill_switch / 凭证 / QMT / CTP)——任何工具
            # 都不得含。
            for keyword in _FORBIDDEN_KEYWORDS:
                assert keyword not in lowered, f"工具 {name} 暴露了禁止能力 {keyword}"
            # 实盘交易动词(order/fill/cancel/buy/sell/trade/position)——模拟盘
            # (``finboard_sim_*``,操作 simulation_* 表与 SIM-* ID)、ResearchRun
            # (``finboard_run_*``/``finboard_topic_run_*``,操作 research_runs 表与
            # RR- ID;topic_run_cancel 是课题内协作式取消,非实盘撤单)与补数请求
            # (``finboard_data_backfill_*``,操作 data_backfill_* 表与 BF- ID;
            # "backfill" 是数据补数,与实盘 fills 无关)豁免;其他工具不得暴露
            # 这些动词。
            if (
                lowered.startswith("finboard_sim_")
                or lowered.startswith("finboard_run_")
                or lowered.startswith("finboard_topic_run_")
                or lowered.startswith("finboard_job_")
                or lowered.startswith("finboard_data_backfill_")
            ):
                continue
            for verb in _LIVE_TRADING_VERBS:
                assert verb not in lowered, (
                    f"工具 {name} 暴露了实盘交易动词 {verb}(非研究/模拟域工具)"
                )


class TestCallToolContract:
    async def test_run_list_compact_is_opt_in_and_bounded(self) -> None:
        """从 MCP 客户端验证旧调用、显式投影、过滤条件与越界错误。"""
        from unittest.mock import ANY, patch

        from finboard_mcp.scopes import set_default_identity
        from finboard_mcp.tools import runs
        from finboard_persistence.research_run_repo import ResearchRunRepository

        choices = [{"run_id": "RR-compact", "strategy_version": 8, "initial_capital": "120000"}]
        async with Client(build_mcp_server()) as client:
            set_default_identity(_READONLY_IDENTITY)
            with (
                patch.object(runs, "run_choices", return_value=choices) as projection,
                patch.object(ResearchRunRepository, "list_recent", return_value=[]) as legacy,
            ):
                for args in ({}, {"compact": False}):
                    result = await client.call_tool("finboard_run_list", args)
                    assert result.structured_content is not None
                    assert result.structured_content["data"] == []
                assert legacy.await_count == 2
                projection.assert_not_awaited()
                filters = {
                    "statuses": ["completed"], "strategy_kind": "multi_factor", "limit": 500
                }
                result = await client.call_tool("finboard_run_list", {"compact": True, **filters})
                assert result.structured_content is not None
                assert result.structured_content["data"] == choices
                for limit in (0, 501):
                    result = await client.call_tool(
                        "finboard_run_list", {"compact": True, "limit": limit}
                    )
                    assert result.structured_content is not None
                    assert result.structured_content["error"]["kind"] == "invalid_argument"
                projection.assert_awaited_once_with(ANY, **filters)
                assert legacy.await_count == 2

    async def test_interview_wire_schema_and_readonly_scope(self) -> None:
        from finboard_mcp.scopes import set_default_identity

        async with Client(build_mcp_server()) as client:
            set_default_identity(_READONLY_IDENTITY)
            preview = await client.call_tool(
                "finboard_topic_interview_preview", {"answers": {"scope": "one"}}
            )
            assert preview.structured_content is not None
            assert preview.structured_content["status"] == "ok"
            assert preview.structured_content["data"]["next_question"]["key"] == "symbols"
            denied = await client.call_tool(
                "finboard_topic_interview_save",
                {"mode": "draft", "idempotency_key": "denied", "answers": {"scope": "one"}},
            )
            assert denied.structured_content is not None
            assert denied.structured_content["status"] == "denied"
            assert denied.structured_content["error"]["kind"] == "permission_denied"

    async def test_single_position_report_is_read_only_and_bounded(self) -> None:
        from finboard_mcp.scopes import set_default_identity

        async with Client(build_mcp_server()) as client:
            set_default_identity(_READONLY_IDENTITY)
            result = await client.call_tool("finboard_opportunity_single", {"limit": 1})
            content = result.structured_content
            assert content is not None
            assert content["status"] == "ok"
            assert content["data"]["verified"] is False
            assert len(content["data"]["trades"]) == 1
            assert "equity" not in content["data"]
            assert content["data"]["selected"]["id"] == "D"
            assert content["data"]["watch"]["verified"] is False
            assert content["data"]["watch"]["reference"]["target"] == 42.28
            assert content["data"]["latest"]["position"]["target"] == 42.69
            assert content["data"]["selected"]["sharpe_rf0_ddof1"] > 0
            assert content["data"]["baseline"]["annualized_return"] < 0
            assert content["data"]["fee_model"]["buy_lot"] == 100
            fresh = await client.call_tool(
                "finboard_opportunity_single",
                {"flat_interval": "12m", "budget": 50000, "limit": 2},
            )
            assert fresh.structured_content is not None
            start = fresh.structured_content["data"]
            assert start["basis"] == "flat"
            assert start["flat"]["ending_equity"] == 50373.4
            assert start["flat"]["continuous_opening"] == 125472.67
            assert start["total"] == 9
            assert len(start["trades"]) == 2
            assert start["next_offset"] == 2
            assert "watch" not in start
            invalid = await client.call_tool(
                "finboard_opportunity_single",
                {"flat_interval": "12m", "day": "2026-11-18"},
            )
            assert invalid.structured_content is not None
            assert invalid.structured_content["error"]["kind"] == "invalid_argument"
            original = await client.call_tool(
                "finboard_opportunity_single", {"study": "original", "day": "2024-09-24"}
            )
            assert original.structured_content is not None
            assert original.structured_content["data"]["trades"][0]["pool"] == 838
            unanchored = await client.call_tool("finboard_opportunity_carry_scan", {"offset":80})
            assert unanchored.structured_content is not None
            assert unanchored.structured_content["error"]["kind"] == "invalid_argument"
            large = await client.call_tool(
                "finboard_opportunity_single", {"study": "large_move", "limit": 2}
            )
            assert large.structured_content is not None
            report = large.structured_content["data"]
            assert report["verified"] is False
            assert report["next_offset"] == 2
            assert report["records"][0]["account"]["net_20"] == 6
            assert report["records"][1]["id"] == "T"
            expanded = report["records"][1]["capital_50000"]
            assert expanded["budget"] == 50_000
            assert expanded["large_orders"]["counts"]["eligible"] > 0
            assert report["large_order_source_50000"]["lookback"] == 10
            selective = await client.call_tool(
                "finboard_opportunity_single", {"study": "selective", "offset": 20, "limit": 1}
            )
            assert selective.structured_content is not None
            low = selective.structured_content["data"]
            assert low["budget"] == 50_000
            assert low["verified"] is False
            assert low["next_offset"] == 21
            assert low["records"][0]["id"] == "B1"
            assert low["records"][0]["recent"]["net_20"] == 0
            bad = await client.call_tool("finboard_opportunity_single", {"limit": 11})
            assert bad.structured_content is not None
            assert bad.structured_content["error"]["kind"] == "invalid_argument"

    async def test_opportunity_evidence_is_available_read_only(self) -> None:
        from finboard_mcp.scopes import set_default_identity

        async with Client(build_mcp_server()) as client:
            set_default_identity(_READONLY_IDENTITY)
            result = await client.call_tool("finboard_opportunities", {})
        content = result.structured_content
        assert content is not None
        assert content["status"] == "ok"
        assert not content["data"]["verified"]
        assert content["data"]["holdout"]["C"]["wins"] == 2563

    async def test_run_list_returns_envelope(self) -> None:
        mcp = build_mcp_server()
        async with Client(mcp) as client:
            # lifespan 已装配作用域强制;进程内测试显式给最小读取权限。
            from finboard_mcp.scopes import set_default_identity

            set_default_identity(
                McpClientIdentity(
                    client_id="MC-pytest", name="pytest", scopes=frozenset({"research.read"})
                )
            )
            result = await client.call_tool("finboard_run_list", {"limit": 1})
        content = result.structured_content
        assert content is not None
        # 信封结构恒定;status 取决于运行环境是否可达 DB(CI 有 PostgreSQL → ok,
        # 本机 Windows psycopg 事件循环 → error),两种均合法。
        assert content["status"] in {"ok", "error"}
        assert str(content["operation_id"]).startswith("OP-")
        if content["status"] == "ok":
            assert isinstance(content["data"], list)
        else:
            assert content["error"]["kind"] in {"unavailable", "timeout", "degraded"}

    async def test_unknown_tool_does_not_succeed(self) -> None:
        mcp = build_mcp_server()
        async with Client(mcp) as client:
            try:
                result = await client.call_tool("finboard_evil_steal_credential", {})
            except Exception:
                # MCP 层抛错(未知工具)也视为通过
                return
        # 若未抛错,结果必须标记为错误,不得静默成功
        assert result.is_error


def _spy_handler() -> tuple[Any, dict[str, bool]]:
    """返回 ``(handler, hit)``;``hit`` 记录 handler 是否真的被执行。"""
    hit = {"called": False}

    async def handler() -> dict[str, bool]:
        hit["called"] = True
        return {"written": True}

    return handler, hit


class TestPermissionMatrixRegression:
    """#519:按 ``TOOL_SCOPES`` 全量回归只读客户端不得调用写工具。

    与 ``tests/integration/test_issue_517_mcp_authz.py`` 的分工:那里验证真实
    HTTP 凭据 / 吊销 / 过期;这里是**不依赖 DB 的全量矩阵**(每个注册工具都过
    一遍唯一漏斗 ``run_tool``),新增工具自动纳入,不需要改本测试。
    """

    async def test_readonly_identity_denied_for_every_privileged_tool(self) -> None:
        names = await _tool_names()
        arm_scope_enforcement()
        try:
            for name in sorted(names):
                required = TOOL_SCOPES[name]
                handler, hit = _spy_handler()
                envelope: ToolEnvelope = await run_tool(
                    audit=AuditRecorder(),
                    tool_name=name,
                    arguments={},
                    handler=handler,
                    identity=_READONLY_IDENTITY,
                )
                read_only_tool = required <= frozenset({"research.read"})
                if read_only_tool:
                    assert envelope.status == "ok", f"{name} 只读工具被误拒"
                    assert hit["called"] is True
                else:
                    assert envelope.status == "denied", (
                        f"{name} 需要 {sorted(required)},只读客户端却未被拒绝"
                    )
                    assert envelope.error is not None
                    assert envelope.error.kind == "permission_denied"
                    # 越权必须零业务写入:handler 根本没被执行。
                    assert hit["called"] is False
        finally:
            reset_scope_policy()

    async def test_scope_sufficient_identity_is_not_falsely_denied(self) -> None:
        """作用域足够时不误拒(避免“全部拒绝”式的假绿)。"""
        names = await _tool_names()
        arm_scope_enforcement()
        try:
            for name in sorted(names):
                handler, hit = _spy_handler()
                envelope = await run_tool(
                    audit=AuditRecorder(),
                    tool_name=name,
                    arguments={},
                    handler=handler,
                    identity=_FULL_IDENTITY,
                )
                assert envelope.status == "ok", f"{name} 全权身份被误拒"
                assert hit["called"] is True
        finally:
            reset_scope_policy()

    async def test_unregistered_tool_is_fail_closed(self) -> None:
        """未登记 ``TOOL_SCOPES`` 的工具 = 契约错误 = 拒绝(不静默放行)。"""
        arm_scope_enforcement()
        try:
            handler, hit = _spy_handler()
            envelope = await run_tool(
                audit=AuditRecorder(),
                tool_name="finboard_tool_not_registered_in_scopes",
                arguments={},
                handler=handler,
                identity=_FULL_IDENTITY,
            )
        finally:
            reset_scope_policy()
        assert envelope.status == "denied"
        assert envelope.error is not None
        assert envelope.error.kind == "permission_denied"
        assert hit["called"] is False

    async def test_presets_are_nested_and_readonly_smallest(self) -> None:
        """预设偏序:readonly ⊂ topic-writer ⊂ data-operator;audit 不进常规预设。"""
        readonly = SCOPE_PRESETS["readonly"]
        writer = SCOPE_PRESETS["topic-writer"]
        operator = SCOPE_PRESETS["data-operator"]
        assert readonly < writer < operator
        assert "audit.read" not in (readonly | writer | operator)
        # 只读身份对所有非只读工具的判定与 identity_has_scopes 同源。
        for name, required in TOOL_SCOPES.items():
            expected = required <= readonly
            assert identity_has_scopes(_READONLY_IDENTITY, required) is expected, name
