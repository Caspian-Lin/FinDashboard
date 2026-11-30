"""Windows 研究版的私有运行时入口。"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import site
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit


def _configure_runtime() -> None:
    app = Path(__file__).resolve().parent
    runtime = app.parent
    sys.path.insert(0, str(app))
    site.addsitedir(str(app))
    sys.dont_write_bytecode = True
    state = Path(os.environ["FINBOARD_RESEARCH_STATE_DIR"]).resolve(strict=True)
    os.chdir(state)
    database = urlsplit(os.environ["FINBOARD_DB_URL"])
    if database.scheme != "postgresql+psycopg" or database.hostname != "127.0.0.1" or not database.port:
        raise ValueError("native_database_must_use_loopback")

    os.environ["FINBOARD_ENV"] = "prod"
    os.environ["FINBOARD_MCP_TRANSPORT"] = "streamable-http"
    os.environ.setdefault("FINBOARD_WORKER_POLL_INTERVAL_SECONDS", "0.5")
    os.environ.setdefault("FINBOARD_RESEARCH_WEB_ROOT", str(runtime / "web"))
    os.environ.setdefault("FINBOARD_RESEARCH_STARTER_BUNDLE", str(runtime.parent / "starter.zip"))
    os.environ.setdefault("FINBOARD_RESEARCH_ALEMBIC_ROOT", str(runtime))
    os.environ.setdefault("FINBOARD_RESEARCH_DOCS_DIR", str(runtime / "docs" / "research"))
    os.environ.setdefault("FINBOARD_RESEARCH_DOCS_SOURCE_INDEX", str(runtime / "docs" / "source-index.json"))
    os.environ.setdefault("FINBOARD_RESEARCH_SANDBOX_ENABLED", "false")
    os.environ.setdefault("FINBOARD_RESEARCH_SANDBOX_NATIVE_PROFILE_LEDGER", str(state.parent / "sandbox-profiles"))
    temporary = state / "tmp"
    temporary.mkdir(exist_ok=True)
    os.environ["TMP"] = os.environ["TEMP"] = str(temporary)

    git = runtime / "git" / "cmd"
    os.environ["PATH"] = os.pathsep.join((str(git), os.environ.get("PATH", "")))
    token = state / "private" / "tushare"
    if token.is_file():
        os.environ["FINBOARD_TUSHARE_TOKEN"] = token.read_text(encoding="utf-8").strip()

    if sys.platform == "win32":
        # psycopg 的异步连接依赖 Windows SelectorEventLoop。
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def _gateway() -> None:
    import uvicorn

    port = int(os.environ["FINBOARD_PORT"])
    if not 1024 <= port <= 65535:
        raise ValueError("native_gateway_invalid_port")
    server = uvicorn.Server(uvicorn.Config(
        "finboard_api.research_distribution:create_app",
        factory=True, host="127.0.0.1", port=port, proxy_headers=False,
    ))
    # Server.run() 会在 Windows 上选择 Proactor, 此处沿用 psycopg 所需的事件循环。
    asyncio.run(server.serve())
    if not server.started:
        raise SystemExit(1)


def _migrate() -> None:
    from alembic import command
    from alembic.config import Config

    root = Path(os.environ["FINBOARD_RESEARCH_ALEMBIC_ROOT"]).resolve(strict=True)
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations").replace("%", "%%"))
    command.upgrade(config, "head")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=("gateway", "worker", "migrate", "migrate-gateway", "operator"))
    parser.add_argument("operator_command", nargs="?")
    args = parser.parse_args()
    if (args.role == "operator") != (args.operator_command is not None):
        parser.error("operator requires exactly one command")

    stage = "migrate" if args.role == "migrate-gateway" else None
    try:
        _configure_runtime()
        match args.role:
            case "gateway":
                _gateway()
            case "migrate":
                _migrate()
            case "migrate-gateway":
                started = time.monotonic()
                _migrate()
                print(json.dumps({
                    "event": "native_migrations_ready",
                    "elapsed_ms": round((time.monotonic() - started) * 1000, 3),
                }), flush=True)
                stage = "gateway"
                _gateway()
            case "worker" | "operator":
                from finboard_app import research_distribution

                sys.argv[1:] = ["worker" if args.role == "worker" else args.operator_command]
                research_distribution.main()
    except (Exception, SystemExit) as exc:
        if stage is None and isinstance(exc, SystemExit):
            raise
        error = {"error": type(exc).__name__, "role": args.role}
        if stage is not None:
            error["stage"] = stage
        print(json.dumps(error), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
