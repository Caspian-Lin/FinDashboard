from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from finboard_backtest.research_sandbox import win_native
from finboard_backtest.research_sandbox.errors import SANDBOX_UNAVAILABLE, SandboxError
from finboard_backtest.research_sandbox.runner import (
    ResearchSandboxRunner,
    SandboxRunSpec,
    build_sandbox_driver,
)


def _runtime(root: Path) -> None:
    files = {}
    for path in ("runtime/python/python.exe", "runtime/finboard-research-sandbox.exe"):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.encode())
        files[path] = hashlib.sha256(target.read_bytes()).hexdigest()
    (root / "native-runtime.json").write_text(
        json.dumps({"backend": "windows-native", "schema_version": 1, "files": files}),
        encoding="utf-8",
    )


def test_driver_selection_preserves_docker_default_and_rejects_unavailable_backend() -> None:
    assert isinstance(build_sandbox_driver(SimpleNamespace()), ResearchSandboxRunner)
    with pytest.raises(SandboxError, match="linux_native") as error:
        build_sandbox_driver(SimpleNamespace(research_sandbox_driver="linux_native"))
    assert error.value.code == SANDBOX_UNAVAILABLE


async def test_native_runtime_rejects_changed_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _runtime(tmp_path)
    monkeypatch.setattr(win_native, "_IS_WINDOWS", True)
    driver = build_sandbox_driver(SimpleNamespace(
        research_sandbox_driver="win_native", research_sandbox_native_root=str(tmp_path),
        research_sandbox_native_profile_ledger=str(tmp_path / "profiles"),
    ))
    (tmp_path / "runtime/finboard-research-sandbox.exe").write_bytes(b"unexpected bytes")
    with pytest.raises(SandboxError, match="校验失败") as error:
        await driver.image_digest("legacy")
    assert error.value.code == SANDBOX_UNAVAILABLE


@pytest.mark.parametrize("msix", [False, True])
async def test_driver_uses_the_launcher_with_only_explicit_paths_and_no_host_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, msix: bool,
) -> None:
    root = tmp_path / "edition"
    _runtime(root)
    source = root / "runtime/python/python.exe"
    python = source
    if msix:
        python = tmp_path / "sandbox-python/python.exe"
        python.parent.mkdir()
        python.write_bytes(source.read_bytes())
    workspace = tmp_path / "outside edition"
    for name in ("code", "data"):
        (workspace / name).mkdir(parents=True)
    spec = SandboxRunSpec(
        image="legacy",
        code_dir=workspace / "code",
        data_dir=workspace / "data",
        out_dir=workspace / "out",
        mode="factor_series",
    )

    class Process:
        returncode = 0

        def communicate(self, body: bytes) -> tuple[bytes, bytes]:
            request = json.loads(body)
            output = Path(request.pop("out_dir"))
            assert output.parent == spec.out_dir.parent.resolve()
            assert not any(output.iterdir())
            (output / "metrics.json").write_text("{}", encoding="utf-8")
            assert request == {
                "python": str(python),
                "runtime_root": str(python.parent),
                "profile_ledger": str(tmp_path / "profiles"),
                "code_dir": str(spec.code_dir.resolve()),
                "data_dir": str(spec.data_dir.resolve()),
                "mode": "factor_series",
                "timeout_seconds": spec.timeout_seconds,
                "memory_mb": spec.memory_mb,
                "cpus": spec.cpus,
                "pids_limit": spec.pids_limit,
            }
            return json.dumps({
                "exit_code": 0, "stdout": "ok", "stderr": "", "duration_seconds": 1.25,
                "timed_out": False, "oom_killed": False, "usage": {"max_mem_mb": 64},
            }).encode(), b""

    def launch(argv: list[str], **kwargs: Any) -> Process:
        assert argv == [str(root / "runtime/finboard-research-sandbox.exe")]
        assert "FINBOARD_DB_URL" not in kwargs["env"]
        assert "FINBOARD_TUSHARE_TOKEN" not in kwargs["env"]
        return Process()

    monkeypatch.setattr(win_native, "_IS_WINDOWS", True)
    monkeypatch.setenv("FINBOARD_DB_URL", "private-db-url")
    monkeypatch.setenv("FINBOARD_TUSHARE_TOKEN", "private-token")
    monkeypatch.setattr(subprocess, "Popen", launch)
    driver = build_sandbox_driver(SimpleNamespace(
        research_sandbox_driver="win_native", research_sandbox_native_root=str(root),
        research_sandbox_native_profile_ledger=str(tmp_path / "profiles"),
        research_sandbox_native_python=str(python) if msix else None,
    ))
    spec.out_dir.mkdir()
    (spec.out_dir / "factor_series.json").write_text("stale", encoding="utf-8")
    result = await driver.run(spec)
    assert result.stdout == "ok"
    assert result.usage == {"max_mem_mb": 64}
    assert result.image_digest == await driver.image_digest(spec.image)
    assert (spec.out_dir / "metrics.json").read_text(encoding="utf-8") == "{}"
    assert not (spec.out_dir / "factor_series.json").exists()


async def test_native_cancellation_kills_launcher_and_waits_for_pipe_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "edition"
    _runtime(root)
    started = threading.Event()
    killed = threading.Event()
    communication_closed = threading.Event()

    class Process:
        def poll(self) -> int | None:
            return 1 if killed.is_set() else None

        def kill(self) -> None:
            killed.set()

        def communicate(self, _body: bytes) -> tuple[bytes, None]:
            started.set()
            assert killed.wait(10)
            communication_closed.set()
            return b"", None

    monkeypatch.setattr(win_native, "_IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: Process())
    driver = win_native.WinNativeSandboxDriver(str(root), str(tmp_path / "profiles"))
    spec = SandboxRunSpec(
        image="legacy", code_dir=tmp_path / "code", data_dir=tmp_path / "data",
        out_dir=tmp_path / "out", mode="factor_series",
    )
    running = asyncio.create_task(driver.run(spec))
    assert await asyncio.to_thread(started.wait, 5)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert communication_closed.is_set()
    assert not await asyncio.to_thread(lambda: list(tmp_path.glob(".win-native-*")))
