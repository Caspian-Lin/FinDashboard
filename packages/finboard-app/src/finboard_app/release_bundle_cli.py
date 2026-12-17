"""本机冻结发布包命令。"""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer

from finboard_app.config import load_settings
from finboard_app.release_bundle import (
    bundle_file_checksum,
    export_registered_bundle,
    import_registered_bundle,
    preview_registered_bundle,
    release_root,
)
from finboard_app.research_audit import ResearchAuditEvent, ResearchAuditRecorder
from finboard_app.research_operation import OperationSource, ResearchOperationContext
from finboard_backtest.research_run import ResearchActorType
from finboard_data.futures_bundle import build_futures_bundle
from finboard_data.futures_replay import futures_replay_events
from finboard_data.release_bundle import ReleaseBundleError
from finboard_data.releases import DatasetReleaseError, FrozenReleaseProvider
from finboard_persistence import create_async_engine, session_factory

bundle_cli = typer.Typer(help="导入或导出不可变的研究数据发布")
_CLI_CONTEXT = ResearchOperationContext("user:cli", ResearchActorType.HUMAN, OperationSource.SYSTEM)


def _output(value: object) -> None:
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2))


@bundle_cli.command("build-futures")
def build_futures_command(
    output: Annotated[Path, typer.Argument(help="输出 ZIP 路径")],
    contracts: Annotated[Path, typer.Option("--contracts", help="合约 JSONL")],
    daily: Annotated[Path, typer.Option("--daily", help="逐日行情和规则 JSONL")],
    calendar: Annotated[Path, typer.Option("--calendar", help="交易所日历 JSONL")],
    source: Annotated[str, typer.Option("--source", help="执行日表行情供应源 ID")],
    release_prefix: Annotated[str, typer.Option("--release-prefix", help="新发布 ID 前缀")],
    start: Annotated[datetime, typer.Option("--start", formats=["%Y-%m-%d"])],
    end: Annotated[datetime, typer.Option("--end", formats=["%Y-%m-%d"])],
    intraday: Annotated[Path | None, typer.Option("--intraday", help="分钟或一档快照 JSONL")] = None,
    intraday_source: Annotated[str | None, typer.Option("--intraday-source", help="盘中样本供应源 ID")] = None,
) -> None:
    """验证本地期货文件并离线构包。用 bundle preview/import 登记。"""
    try:
        result = build_futures_bundle(
            output, contracts_file=contracts, daily_file=daily, calendar_file=calendar,
            release_prefix=release_prefix, source=source, start=start.date(), end=end.date(),
            intraday_file=intraday, intraday_source=intraday_source,
        )
    except (ValueError, OSError) as exc:
        typer.echo(f"期货数据构包失败: {exc}", err=True)
        raise typer.Exit(1) from exc
    _output(result.summary())



@bundle_cli.command("export-futures-replay")
def export_futures_replay_command(
    execution_release: Annotated[str, typer.Option("--execution-release")],
    intraday_release: Annotated[str, typer.Option("--intraday-release")],
    symbols: Annotated[list[str], typer.Option("--symbol")],
    start: Annotated[datetime, typer.Option("--start", formats=["%Y-%m-%d"])],
    end: Annotated[datetime, typer.Option("--end", formats=["%Y-%m-%d"])],
) -> None:
    """导出有真实可见时点的历史分钟和结算事件。输出 JSONL。"""
    try:
        root = release_root()
        rows, snapshots = asyncio.run(futures_replay_events(
            FrozenReleaseProvider(release_root=root, release_id=execution_release),
            FrozenReleaseProvider(release_root=root, release_id=intraday_release),
            symbols, start.date(), end.date(),
        ))
    except (ValueError, DatasetReleaseError, OSError) as exc:
        typer.echo(f"期货回放导出失败: {exc}", err=True)
        raise typer.Exit(1) from exc
    for event in rows:
        typer.echo(json.dumps(event, ensure_ascii=False))
    if snapshots:
        typer.echo(f"冻结一档快照 {snapshots} 条。保留作查询。回放成交只使用完整分钟。", err=True)


@bundle_cli.command("export")
def export_command(
    release: Annotated[list[str], typer.Option("--release", help="冻结发布 ID, 可重复")],
    output: Annotated[Path, typer.Argument(help="输出 ZIP 路径")],
) -> None:
    """导出已登记发布和对应日历。请遵循原数据来源的再分发条款。"""
    async def run() -> None:
        engine = create_async_engine(load_settings().db_url)
        sessions = session_factory(engine)
        recorder = ResearchAuditRecorder(session_maker=sessions)
        created = False
        try:
            async with sessions.begin() as session:
                bundle = await export_registered_bundle(
                    session, release, output, root=release_root(),
                )
                created = True
                checksum = await asyncio.to_thread(bundle_file_checksum, output)
                await recorder.record(session, ResearchAuditEvent(
                    operation="bundle.export", outcome="succeeded", context=_CLI_CONTEXT,
                    entity_type="release_bundle", params_summary={"release_count": len(bundle.releases)},
                    correlation={"file_checksum": checksum},
                ))
        except BaseException as exc:
            if created:
                with suppress(OSError):
                    await asyncio.to_thread(output.unlink, missing_ok=True)
            if isinstance(exc, Exception):
                await recorder.record_detached(ResearchAuditEvent(
                    operation="bundle.export", outcome="failed", context=_CLI_CONTEXT,
                    entity_type="release_bundle", result_code="bundle_export_failed",
                    params_summary={"release_count": len(release)},
                ))
            raise
        finally:
            await engine.dispose()
        _output({**bundle.summary(), "checksum": checksum})

    try:
        asyncio.run(run())
    except (ReleaseBundleError, DatasetReleaseError, OSError) as exc:
        typer.echo(f"导出失败: {exc}", err=True)
        raise typer.Exit(1) from exc


@bundle_cli.command("preview")
def preview_command(path: Path) -> None:
    """核对清单、占用和已有发布冲突。"""
    async def run() -> None:
        engine = create_async_engine(load_settings().db_url)
        try:
            async with session_factory(engine)() as session:
                _output(await preview_registered_bundle(session, path, root=release_root()))
        finally:
            await engine.dispose()

    try:
        asyncio.run(run())
    except (ReleaseBundleError, DatasetReleaseError, OSError) as exc:
        typer.echo(f"预览失败: {exc}", err=True)
        raise typer.Exit(1) from exc


@bundle_cli.command("import")
def import_command(path: Path) -> None:
    """显式导入已确认的冻结发布包。"""
    async def run() -> None:
        engine = create_async_engine(load_settings().db_url)
        sessions = session_factory(engine)
        try:
            bundle = await import_registered_bundle(
                sessions, path, root=release_root(), context=_CLI_CONTEXT,
            )
            _output(bundle.summary())
        except Exception as exc:
            await ResearchAuditRecorder(session_maker=sessions).record_detached(ResearchAuditEvent(
                operation="bundle.import", outcome="failed" if isinstance(exc, OSError) else "rejected",
                context=_CLI_CONTEXT, entity_type="release_bundle", result_code="bundle_import_failed",
            ))
            raise
        finally:
            await engine.dispose()

    try:
        asyncio.run(run())
    except (ValueError, DatasetReleaseError, OSError) as exc:
        typer.echo(f"导入失败: {exc}", err=True)
        raise typer.Exit(1) from exc
