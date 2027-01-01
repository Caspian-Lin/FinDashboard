"""回测端点。"""

from __future__ import annotations

import json
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from finboard_api.deps import get_db_session
from finboard_api.job_schemas import JobOut
from finboard_api.schemas import (
    BacktestFillOut,
    BacktestHistoryDetailOut,
    BacktestHistoryItemOut,
    BacktestRunRequest,
    EquityPointOut,
    FactorSnapshotOut,
    FactorSnapshotSummaryOut,
    StrategyInfoOut,
)
from finboard_api.strategy_validation import strategy_info
from finboard_app.backtest_preflight import describe_backtest_inputs
from finboard_app.period_performance import backtest_chart_point, backtest_performance
from finboard_app.selection_schema import FactorSelectionParams
from finboard_persistence import BackgroundJobPersistenceConflictError, ResearchDatasetRepository

router = APIRouter(prefix="/api/backtest", tags=["backtest"])


@router.get("/strategies", response_model=list[StrategyInfoOut])
async def list_strategies() -> list[StrategyInfoOut]:
    """列出可用策略及其参数 schema。"""
    from finboard_app.strategies import list_strategy_definitions

    return [strategy_info(definition) for definition in list_strategy_definitions()]


def _provider_name(request: Request) -> str:
    import os

    settings = getattr(request.app.state, "settings", None)
    return str(settings.data_provider) if settings is not None else os.getenv("FINBOARD_DATA_PROVIDER", "tushare")


async def _describe_inputs(req: BacktestRunRequest, request: Request, session: AsyncSession) -> dict[str, Any]:
    try:
        return await describe_backtest_inputs(session, req.model_dump(mode="json"), _provider_name(request))
    except (ValueError, ArithmeticError) as exc:
        raise HTTPException(422, detail={"code": "exploratory_preflight_invalid", "message": str(exc)}) from exc


@router.post("/preflight")
async def preview_backtest(
    req: BacktestRunRequest, request: Request, session: AsyncSession = Depends(get_db_session)
) -> dict[str, Any]:
    return await _describe_inputs(req, request, session)


@router.post("/run", response_model=JobOut, status_code=202)
async def run_backtest(
    req: BacktestRunRequest,
    response: Response,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    expected_preview_checksum: str | None = Query(default=None, pattern=r"^[0-9a-f]{64}$"),
) -> JobOut:
    """登记回测任务,立即返回 202 + job_id(issue #144)。

    实际执行(策略构造 + BacktestEngine.run + 完整结果落库)由 worker 消费
    kind=backtest_run 任务。回测完成后 JobOut.result_ref = str(run_id);
    前端轮询 /api/jobs/{job_id} 拿到 run_id 后查 /api/backtest/history/{run_id}。
    """
    import hashlib

    from finboard_api.job_helpers import enqueue_job

    provider_name = _provider_name(request)
    if expected_preview_checksum:
        preview = await _describe_inputs(req, request, session)
        if preview["preview_checksum"] != expected_preview_checksum:
            raise HTTPException(
                409, detail={"code": "exploratory_preflight_drift", "message": "Backtest inputs changed. Preview them again."}
            )
        request_dict = preview["request"]
    else:
        # Legacy direct clients retain the original data-availability gate and payload.
        unpublished = await ResearchDatasetRepository(session).selection_inputs_gate(req.selection.to_domain())
        if unpublished:
            raise HTTPException(
                status_code=422,
                detail=(
                    "research_db 选股必需数据集批次未发布,拒绝入队(issue #255): "
                    f"{'、'.join(unpublished)}。请先执行 data_sync 摄取并完成批次"
                    "发布,或改用 inputs_mode=bars/snapshot。"
                ),
            )
        request_dict = req.model_dump(mode="json")
    payload: dict[str, Any] = {
        "request": request_dict,
        "provider_name": provider_name,
    }
    params_digest = hashlib.sha256(
        json.dumps(request_dict, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:24]
    idempotency_key = f"backtest:{req.strategy}:{params_digest}"
    try:
        job = await enqueue_job(
            session,
            response,
            kind="backtest_run",
            queue="data",
            idempotency_key=idempotency_key,
            payload=payload,
            requested_by="api:backtest_run",
        )
        await session.commit()
    except BackgroundJobPersistenceConflictError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return job



# --------------------------------------------------------------------------- History
@router.get("/history", response_model=list[BacktestHistoryItemOut])
async def list_history(
    limit: int = 50,
    session: AsyncSession = Depends(get_db_session),
) -> list[BacktestHistoryItemOut]:
    """列出最近回测记录(摘要)。"""
    from finboard_persistence import BacktestRunRepository

    repo = BacktestRunRepository(session)
    rows = await repo.list_recent(limit=limit)
    await session.commit()
    return [
        BacktestHistoryItemOut(
            id=r.id,
            strategy=r.strategy,
            symbols=r.symbols,
            start=r.start,
            end=r.end,
            capital=r.capital,
            adjust=r.adjust,
            metrics=r.metrics,
            factor_version=r.factor_version,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.get("/history/{run_id}", response_model=BacktestHistoryDetailOut)
async def get_history(
    run_id: int,
    equity_mode: str = Query(default="full"),
    max_points: int = Query(default=200, ge=2, le=5000),
    fills_limit: int | None = Query(default=None, ge=0),
    fills_offset: int = Query(default=0, ge=0),
    selection_snapshots: str = Query(default="full"),
    include_performance: bool = False,
    session: AsyncSession = Depends(get_db_session),
) -> BacktestHistoryDetailOut:
    """获取单次回测的完整详情。

    裁剪参数与 MCP ``finboard_backtest_history_get`` 同契约(issue #206/#258
    REST parity):``equity_mode``/``max_points`` 控制 equity 曲线降采样,
    ``fills_limit``/``fills_offset`` 分页 fills,``selection_snapshots``
    (none|summary|full)裁剪逐决策选股快照(带 selection 的 run 该字段是
    单次响应 MB 级的主膨胀点;summary 为决策时点+状态+计数投影)。
    include_performance 可选返回从完整历史曲线计算的同期对照。结果不受降采样影响。
    REST 默认全量(网页控制台渲染完整曲线/快照,行为与裁剪参数引入前一致),
    MCP 默认最瘦;落库始终全量,导出文件不受影响。
    """
    from finboard_mcp.downsample import (
        apply_equity_mode,
        apply_selection_mode,
        clamp_max_points,
        resolve_equity_mode,
        resolve_selection_mode,
    )
    from finboard_persistence import BacktestRunRepository

    try:
        resolved_equity_mode = resolve_equity_mode(equity_mode)
        resolved_selection_mode = resolve_selection_mode(selection_snapshots)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    repo = BacktestRunRepository(session)
    r = await repo.get(run_id)
    if r is None:
        raise HTTPException(status_code=404, detail="回测记录不存在")
    await session.commit()

    all_equity = list(r.equity_curve) if r.equity_curve else []
    all_fills = list(r.fills) if r.fills else []
    all_selection = list(r.selection_snapshots) if r.selection_snapshots else []
    page_fills = (
        all_fills
        if fills_limit is None
        else all_fills[fills_offset : fills_offset + fills_limit]
    )
    trimmed_selection = apply_selection_mode(
        all_selection, selection_mode=resolved_selection_mode
    )
    if resolved_selection_mode == "summary":
        snapshots_out: list[FactorSnapshotOut | FactorSnapshotSummaryOut] = [
            FactorSnapshotSummaryOut.model_validate(s) for s in trimmed_selection
        ]
    else:
        snapshots_out = [FactorSnapshotOut.model_validate(s) for s in trimmed_selection]

    return BacktestHistoryDetailOut(
        performance=backtest_performance(r) if include_performance else None,
        id=r.id,
        strategy=r.strategy,
        symbols=r.symbols,
        start=r.start,
        end=r.end,
        capital=r.capital,
        adjust=r.adjust,
        params=r.params,
        selection=FactorSelectionParams.model_validate(r.selection),
        metrics=r.metrics,
        equity_curve=[
            EquityPointOut(**(backtest_chart_point(p) if include_performance else p))
            for p in apply_equity_mode(
                all_equity,
                equity_mode=resolved_equity_mode,
                max_points=clamp_max_points(max_points),
            )
        ],
        equity_point_count=len(all_equity),
        fills=[BacktestFillOut(**f) for f in page_fills],
        fills_total=len(all_fills),
        fills_offset=fills_offset,
        summary=r.summary,
        selection_snapshots=snapshots_out,
        selection_snapshot_count=len(all_selection),
        dataset_versions=cast(dict[str, list[str]], r.dataset_versions),
        factor_version=r.factor_version,
        matching_model=r.matching_model if r.matching_model is not None else {},
        asset_rules=r.asset_rules,
        fee_assumptions=r.fee_assumptions if r.fee_assumptions is not None else {},
        benchmark_config=r.benchmark_config if r.benchmark_config is not None else {},
        created_at=r.created_at,
    )


@router.get("/history/{run_id}/report/export")
async def export_history_report(
    run_id: int,
    format: str = Query(default="csv", pattern="^(csv|markdown)$"),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    """把回测历史报告导出为 CSV / Markdown 下载(#157,#141 的 Web 闭环)。

    复用 ``finboard_mcp.reporting`` 的聚合与渲染(MCP ``finboard_report_export``
    同一逻辑);与 MCP 不同,这里直接以 HTTP 响应返回内容,不落盘。
    """
    import asyncio

    from finboard_mcp import reporting
    from finboard_persistence import BacktestRunRepository

    repo = BacktestRunRepository(session)
    r = await repo.get(run_id)
    if r is None:
        raise HTTPException(status_code=404, detail="回测记录不存在")
    report = reporting.aggregate_backtest_report(r, fills_limit=None)
    content = await asyncio.to_thread(reporting.render_report, "backtest", report, format)
    filename = f"finboard_backtest_{run_id}.{ 'md' if format == 'markdown' else format }"
    media_type = "text/csv; charset=utf-8" if format == "csv" else "text/markdown; charset=utf-8"
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.delete("/history/{run_id}", status_code=204)
async def delete_history(
    run_id: int,
    session: AsyncSession = Depends(get_db_session),
) -> None:
    """删除单次回测记录。"""
    from finboard_persistence import BacktestRunRepository

    repo = BacktestRunRepository(session)
    ok = await repo.delete(run_id)
    if not ok:
        raise HTTPException(status_code=404, detail="回测记录不存在")
    await session.commit()
