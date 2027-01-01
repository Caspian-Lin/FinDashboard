"""Windows 研究版的私有运行时入口。"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import site
import stat
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit


def _configure_runtime() -> dict[str, str]:
    app = Path(__file__).resolve().parent
    edition = Path(os.environ.get("FINBOARD_RESEARCH_INSTALLED_EDITION") or app.parent.parent)
    runtime = edition / "runtime"
    manifest = json.loads((edition / "native-runtime.json").read_text(encoding="utf-8"))
    identity: dict[str, str] = {
        key: manifest[key] for key in ("backend", "channel", "version", "source_revision")
    }
    sys.path.insert(0, str(app))
    site.addsitedir(str(app))
    sys.dont_write_bytecode = True
    state = Path(os.environ["FINBOARD_RESEARCH_STATE_DIR"]).resolve(strict=True)
    os.chdir(state)
    database = urlsplit(os.environ["FINBOARD_DB_URL"])
    if database.scheme != "postgresql+psycopg" or database.hostname != "127.0.0.1" or not database.port:
        raise ValueError("native_database_must_use_loopback")

    os.environ["FINBOARD_ENV"] = "prod"
    os.environ["FINBOARD_CODE_VERSION"] = identity["source_revision"]
    os.environ["FINBOARD_MCP_TRANSPORT"] = "streamable-http"
    os.environ.setdefault("FINBOARD_WORKER_POLL_INTERVAL_SECONDS", "0.5")
    os.environ.setdefault("FINBOARD_RESEARCH_WEB_ROOT", str(runtime / "web"))
    os.environ.setdefault("FINBOARD_RESEARCH_STARTER_BUNDLE", str(edition / "starter.zip"))
    os.environ.setdefault("FINBOARD_RESEARCH_ALEMBIC_ROOT", str(runtime))
    os.environ.setdefault("FINBOARD_RESEARCH_DOCS_DIR", str(runtime / "docs" / "research"))
    os.environ.setdefault("FINBOARD_RESEARCH_DOCS_SOURCE_INDEX", str(runtime / "docs" / "source-index.json"))
    os.environ.setdefault("FINBOARD_RESEARCH_SANDBOX_ENABLED", "false")
    os.environ.setdefault("FINBOARD_RESEARCH_SANDBOX_NATIVE_PROFILE_LEDGER", str(state.parent / "sandbox-profiles"))
    temporary = state / "tmp"
    temporary.mkdir(exist_ok=True)
    os.environ["TMP"] = os.environ["TEMP"] = str(temporary)

    # In MSIX the service and its executables run under the private service runtime.
    git = app.parent / "git" / "cmd"
    os.environ["PATH"] = os.pathsep.join((str(git), os.environ.get("PATH", "")))
    token = state / "private" / "tushare"
    if token.is_file():
        os.environ["FINBOARD_TUSHARE_TOKEN"] = token.read_text(encoding="utf-8").strip()

    if sys.platform == "win32":
        # psycopg 的异步连接依赖 Windows SelectorEventLoop。
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    return identity


def _gateway(identity: dict[str, str]) -> None:
    import uvicorn

    from finboard_api.research_distribution import create_app

    port = int(os.environ["FINBOARD_PORT"])
    if not 1024 <= port <= 65535:
        raise ValueError("native_gateway_invalid_port")
    server = uvicorn.Server(uvicorn.Config(
        lambda: create_app(runtime_identity=identity),
        factory=True, host="127.0.0.1", port=port, proxy_headers=False,
    ))
    # Server.run() 会在 Windows 上选择 Proactor, 此处沿用 psycopg 所需的事件循环。
    asyncio.run(server.serve())
    if not server.started:
        raise SystemExit(1)


def _migrate(channel: str) -> None:
    from alembic import command
    from alembic.config import Config

    root = Path(os.environ["FINBOARD_RESEARCH_ALEMBIC_ROOT"]).resolve(strict=True)
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations").replace("%", "%%"))
    config.attributes["finboard_native_preview"] = channel == "preview"
    command.upgrade(config, "head")


def _revoke_detached_clients() -> None:
    pending = Path("pending-client-revokes")
    try:
        directory = pending.lstat()
    except FileNotFoundError:
        return
    if (
        not stat.S_ISDIR(directory.st_mode)
        or getattr(directory, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("invalid_pending_client_revokes")
    markers = sorted(pending.iterdir())
    if not markers:
        return
    for marker in markers:
        info = marker.lstat()
        if (
            not re.fullmatch(r"MC-[0-9a-f]{12}", marker.name)
            or not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("invalid_pending_client_revokes")

    asyncio.run(_revoke_clients([marker.name for marker in markers]))
    for marker in markers:
        marker.unlink()


async def _revoke_clients(client_ids: list[str]) -> None:
    from finboard_persistence import create_async_engine, session_factory
    from finboard_persistence.mcp_client_repo import McpClientRepository

    engine = create_async_engine(os.environ["FINBOARD_DB_URL"])
    sessions = session_factory(engine)
    try:
        async with sessions.begin() as session:
            repository = McpClientRepository(session)
            for client_id in client_ids:
                await repository.revoke(client_id)
    finally:
        await engine.dispose()


async def _recover_background_jobs() -> None:
    from finboard_app.release_bundle_jobs import recover_private_worker_state
    from finboard_persistence import create_async_engine, session_factory

    engine = create_async_engine(os.environ["FINBOARD_DB_URL"])
    try:
        state = Path(os.environ["FINBOARD_RESEARCH_STATE_DIR"])
        await recover_private_worker_state(
            session_factory(engine), state_dir=await asyncio.to_thread(state.resolve),
        )
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=("gateway", "worker", "migrate", "migrate-gateway", "operator"))
    parser.add_argument("operator_command", nargs="?")
    args = parser.parse_args()
    if (args.role == "operator") != (args.operator_command is not None):
        parser.error("operator requires exactly one command")

    stage = "migrate" if args.role == "migrate-gateway" else None
    try:
        if stage == "migrate":
            print('{"event":"native_gateway_entrypoint"}', flush=True)
        identity = _configure_runtime()
        match args.role:
            case "gateway":
                _gateway(identity)
            case "migrate":
                _migrate(identity["channel"])
            case "migrate-gateway":
                print('{"event":"native_gateway_configured"}', flush=True)
                started = time.monotonic()
                _migrate(identity["channel"])
                print('{"event":"native_gateway_schema_ready"}', flush=True)
                _revoke_detached_clients()
                asyncio.run(_recover_background_jobs())
                print(json.dumps({
                    "event": "native_migrations_ready",
                    "elapsed_ms": round((time.monotonic() - started) * 1000, 3),
                }), flush=True)
                stage = "gateway"
                _gateway(identity)
            case "worker" | "operator":
                if args.role == "worker":
                    # Match the research Compose threshold. Spawning a feature pool
                    # costs more than loading a small release, including the starter.
                    os.environ.setdefault("FINBOARD_RESEARCH_PRICE_FEATURE_PROCESS_MIN_SYMBOLS", "32")
                from finboard_app import research_distribution

                if args.role == "worker":
                    print(json.dumps({"event": "native_worker_build", **identity}), flush=True)
                sys.argv[1:] = ["worker" if args.role == "worker" else args.operator_command]
                research_distribution.main()
    except (Exception, SystemExit) as exc:
        if stage is None and isinstance(exc, SystemExit):
            raise
        error = {"error": type(exc).__name__, "role": args.role}
        if stage is not None:
            error["stage"] = stage
        if str(exc) == "native_preview_inline_factor_series":
            error["code"] = "native_preview_inline_factor_series"
        print(json.dumps(error), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
