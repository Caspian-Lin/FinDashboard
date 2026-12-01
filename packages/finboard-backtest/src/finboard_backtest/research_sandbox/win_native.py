"""通过受控 Windows AppContainer 启动器执行已经冻结的研究输入。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
import uuid
from contextlib import suppress
from functools import cached_property
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from finboard_backtest.research_sandbox.errors import (
    OUTPUT_CONTRACT_VIOLATION,
    SANDBOX_UNAVAILABLE,
    SandboxError,
)
from finboard_backtest.research_sandbox.runner import SandboxRunResult, SandboxRunSpec

_PYTHON = "runtime/python/python.exe"
_LAUNCHER = "runtime/finboard-research-sandbox.exe"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_REPORT_LIMIT = 768 * 1024
_LAUNCHER_GRACE_SECONDS = 15
_IS_WINDOWS = sys.platform == "win32"
_WINDOWS_ENVIRONMENT = ("SystemRoot", "SystemDrive", "WINDIR", "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP")
_OUTPUTS = ("error.json", "metrics.json", "scores.parquet", "factor_series.json", "targets.parquet")


class _LauncherReport(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    oom_killed: bool
    duration_seconds: float
    usage: dict[str, Any]


def _verified_runtime(root: Path, python: Path) -> str:
    try:
        marker = json.loads((root / "native-runtime.json").read_bytes())
        files = marker["files"]
        if marker["schema_version"] != 1 or marker["backend"] != "windows-native" or not isinstance(files, dict):
            raise ValueError("invalid runtime manifest")
        shared = {
            path: digest for path, digest in files.items()
            if path.startswith("runtime/python/") or path == _LAUNCHER
        }
        if not all(isinstance(digest, str) and _SHA256.fullmatch(digest) for digest in shared.values()):
            raise ValueError("invalid runtime digest")
        launcher = (root / _LAUNCHER).resolve(strict=True)
        if not launcher.is_relative_to(root):
            raise ValueError("launcher outside installation")
        if python == root / _PYTHON and not python.resolve(strict=True).is_relative_to(root):
            raise ValueError("bundled interpreter outside installation")
        for relative, path in ((_PYTHON, python), (_LAUNCHER, launcher)):
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != shared[relative]:
                    raise ValueError("runtime executable digest mismatch")
        payload = json.dumps(shared, sort_keys=True, separators=(",", ":")).encode()
        return f"sha256:{hashlib.sha256(payload).hexdigest()}"
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise SandboxError(SANDBOX_UNAVAILABLE, "Windows 原生研究沙箱运行时缺失或校验失败") from exc


async def _stop_launcher(
    process: subprocess.Popen[bytes], communication: asyncio.Task[tuple[bytes, bytes | None]],
) -> None:
    # 关闭进程会释放它持有的 Job, Job 中的研究子进程一并结束。
    with suppress(ProcessLookupError):
        if process.poll() is None:
            process.kill()
    await asyncio.gather(communication, return_exceptions=True)


def _publish_outputs(staging: Path, destination: Path) -> None:
    valid = set()
    for name in _OUTPUTS:
        try:
            entry = (staging / name).lstat()
        except FileNotFoundError:
            continue
        if (
            not stat.S_ISREG(entry.st_mode)
            or entry.st_nlink != 1
            or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise SandboxError(OUTPUT_CONTRACT_VIOLATION, f"原生沙箱输出必须是独立的普通文件: {name}")
        valid.add(name)
    for name in _OUTPUTS:
        target = destination / name
        if name in valid:
            (staging / name).replace(target)
        else:
            target.unlink(missing_ok=True)


class WinNativeSandboxDriver:
    def __init__(self, root: str | None, profile_ledger: str | None, python: str | None = None) -> None:
        if not _IS_WINDOWS or not root or not Path(root).is_absolute():
            raise SandboxError(SANDBOX_UNAVAILABLE, "Windows 原生研究沙箱需要有效的 Windows 安装目录")
        if not profile_ledger or not Path(profile_ledger).is_absolute():
            raise SandboxError(SANDBOX_UNAVAILABLE, "Windows 原生研究沙箱需要当前实例的私有清理目录")
        self._root = Path(root).resolve()
        self._profile_ledger = Path(profile_ledger)
        self._python = Path(python) if python else self._root / _PYTHON
        if not self._python.is_absolute():
            raise SandboxError(SANDBOX_UNAVAILABLE, "Windows 原生研究沙箱需要有效的 Python 路径")

    @cached_property
    def _digest(self) -> str:
        return _verified_runtime(self._root, self._python)

    async def image_digest(self, image: str) -> str:
        # 保留已有运行记录的 image_digest 字段, 值由安装包的原生运行时决定。
        return await asyncio.to_thread(lambda: self._digest)

    async def run(self, spec: SandboxRunSpec) -> SandboxRunResult:
        digest = await self.image_digest(spec.image)
        try:
            spec.out_dir.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".win-native-", dir=spec.out_dir.parent) as directory:
                staging = await asyncio.to_thread(Path(directory).resolve, strict=True)
                result = await self._launch(spec, digest=digest, staging=staging)
                _publish_outputs(staging, spec.out_dir)
                return result
        except OSError as exc:
            raise SandboxError(SANDBOX_UNAVAILABLE, "Windows 原生研究沙箱输出目录不可用") from exc

    async def _launch(self, spec: SandboxRunSpec, *, digest: str, staging: Path) -> SandboxRunResult:
        launcher = str(self._root / _LAUNCHER)
        run_id = f"win-native-{uuid.uuid4().hex}"
        try:
            payload = json.dumps({
                "python": str(self._python),
                "runtime_root": str(self._python.parent),
                "profile_ledger": str(self._profile_ledger),
                # 原生端需要看到原始路径上的重解析点。
                "code_dir": str(spec.code_dir.absolute()),
                "data_dir": str(spec.data_dir.absolute()),
                "out_dir": str(staging),
                "mode": spec.mode,
                "timeout_seconds": spec.timeout_seconds,
                "memory_mb": spec.memory_mb,
                "cpus": spec.cpus,
                "pids_limit": spec.pids_limit,
            }).encode()
            started = time.monotonic()
            # The Windows selector loop has no subprocess transport. Create the launcher
            # before yielding so a cancelled task always owns a handle it can close.
            process = subprocess.Popen(  # noqa: ASYNC220
                [launcher],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                env={key: os.environ[key] for key in _WINDOWS_ENVIRONMENT if key in os.environ},
            )
        except OSError as exc:
            raise SandboxError(SANDBOX_UNAVAILABLE, "无法启动 Windows 原生研究沙箱") from exc

        communication = asyncio.create_task(asyncio.to_thread(process.communicate, payload))
        try:
            async with asyncio.timeout(spec.timeout_seconds + _LAUNCHER_GRACE_SECONDS):
                response, _ = await asyncio.shield(communication)
        except TimeoutError:
            await _stop_launcher(process, communication)
            return SandboxRunResult(
                container_id=run_id, image_digest=digest, exit_code=None, stdout="", stderr="",
                timed_out=True, oom_killed=False,
                duration_seconds=round(time.monotonic() - started, 3), command=[launcher],
            )
        except asyncio.CancelledError:
            await _stop_launcher(process, communication)
            raise
        except OSError as exc:
            await _stop_launcher(process, communication)
            raise SandboxError(SANDBOX_UNAVAILABLE, "Windows 原生研究沙箱未能完成通信") from exc
        if process.returncode != 0 or len(response) > _REPORT_LIMIT:
            raise SandboxError(SANDBOX_UNAVAILABLE, "Windows 原生研究沙箱未能建立隔离")
        try:
            report = _LauncherReport.model_validate_json(response)
        except ValidationError as exc:
            raise SandboxError(SANDBOX_UNAVAILABLE, "Windows 原生研究沙箱返回了无效报告") from exc
        return SandboxRunResult(
            container_id=run_id, image_digest=digest, exit_code=report.exit_code,
            stdout=report.stdout, stderr=report.stderr, timed_out=report.timed_out,
            oom_killed=report.oom_killed, duration_seconds=report.duration_seconds,
            usage=report.usage, command=[launcher],
        )
