"""Exercise the Windows launcher with a private copy of Python and synthetic inputs."""

import argparse
import ctypes
import ipaddress
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import winreg
from contextlib import suppress
from pathlib import Path
from typing import TypedDict, cast

PARENT_PROBE = r"""
import json
import subprocess
import sys
from pathlib import Path

request = sys.stdin.buffer.read()
out = Path(json.loads(request)["out_dir"])
with subprocess.Popen([sys.argv[1]], stdin=subprocess.PIPE) as launcher:
    (out.parent / "launcher-pid.txt").write_text(str(launcher.pid))
    launcher.stdin.write(request)
    launcher.stdin.close()
    raise SystemExit(launcher.wait())
"""

PROBE = r"""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import winreg
from pathlib import Path

parser = argparse.ArgumentParser()
for name in ("code-dir", "data-dir", "out-dir", "mode"):
    parser.add_argument("--" + name)
args = parser.parse_args()
code, data, out = map(Path, (args.code_dir, args.data_dir, args.out_dir))
plan = json.loads((code / "plan.json").read_text(encoding="utf-8"))
action = plan["action"]

if action == "isolation":
    def blocked(operation):
        try:
            operation()
        except PermissionError:
            return True
        return False

    def connect(address):
        with socket.create_connection(address, timeout=1):
            return None

    def private_registry_hidden(path):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, access=winreg.KEY_QUERY_VALUE):
                return False
        except (FileNotFoundError, PermissionError):
            return True

    side_by_side = r"Software\Microsoft\Windows\CurrentVersion\SideBySide"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, side_by_side, access=winreg.KEY_READ):
        system_registry_readable = True
    nested_code = code / "settings" / "research" / "note.txt"
    nested_data = data / "market" / "daily" / "bars.txt"
    local_app_data = Path(os.environ.get("LOCALAPPDATA", ""))
    result = {
        "mode": args.mode,
        "read_data": nested_data.read_text() == "synthetic bars",
        "read_code": nested_code.read_text() == "synthetic code settings",
        "code_write_denied": blocked(lambda: (code / "unexpected.txt").write_text("x")),
        "nested_code_write_denied": blocked(lambda: nested_code.write_text("x")),
        "data_write_denied": blocked(lambda: nested_data.write_text("x")),
        "runtime_write_denied": blocked(lambda: (Path(sys.executable).parent / "unexpected.txt").write_text("x")),
        "private_reads_denied": all(blocked(lambda: Path(path).read_bytes()) for path in plan["private"]),
        "network_denied": all(blocked(lambda: connect(address)) for address in plan["addresses"]),
        "caller_environment_denied": "FINBOARD_SANDBOX_SMOKE_SECRET" not in os.environ,
        "profile_isolated": local_app_data.is_absolute() and local_app_data != Path(plan["host_local_app_data"]),
        "system_registry_readable": system_registry_readable,
        "system_registry_write_denied": blocked(lambda: winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, side_by_side, access=winreg.KEY_SET_VALUE,
        ).Close()),
        "private_registry_hidden": private_registry_hidden(plan["private_registry"]),
    }
    with tempfile.TemporaryFile() as handle:
        handle.write(b"synthetic temporary output")
    (out / "proof.json").write_text(json.dumps(result), encoding="utf-8")
elif action == "oom":
    never_written = bytearray(256 * 1024 * 1024)
    time.sleep(2)
    (out / "unexpected.txt").write_text(str(len(never_written)))
elif action == "burn":
    (out / "pid.txt").write_text(str(os.getpid()))
    while True:
        pass
elif action == "pids":
    child = None
    try:
        child = subprocess.Popen([sys.executable, "-I", "-B", "-c", "import time; time.sleep(3)"])
    except OSError as error:
        if error.winerror not in (5, 1816):
            raise
        print("blocked")
    else:
        try:
            print("allowed")
        finally:
            child.kill()
            child.wait()
elif action == "logs":
    print("z" * (200 * 1024))
    print("e" * (200 * 1024), file=sys.stderr)
else:
    raise ValueError("unknown synthetic test")
"""

INSTALLED_FACTOR = """
import sys
from pathlib import Path


def compute(ctx):
    for file in ctx.params["private_paths"]:
        try:
            Path(file).read_bytes()
        except (PermissionError, FileNotFoundError):
            continue
        raise RuntimeError("The installed sandbox could read a private runtime file")

    marker = Path(sys.executable).parent / "finboard-sandbox-write-probe"
    try:
        with marker.open("x"):
            pass
    except PermissionError:
        return {symbol: 0.5 for symbol in ctx.symbols}
    marker.unlink()
    raise RuntimeError("The installed sandbox could write to its shared runtime")
"""


class SandboxRequest(TypedDict):
    python: str
    runtime_root: str
    code_dir: str
    data_dir: str
    out_dir: str
    profile_ledger: str
    mode: str
    timeout_seconds: float
    memory_mb: int
    cpus: float
    pids_limit: int


class SandboxUsage(TypedDict):
    cpu_seconds: float
    processes: int
    stdout_truncated: bool
    stderr_truncated: bool


class SandboxReport(TypedDict):
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    oom_killed: bool
    usage: SandboxUsage


class ReclaimReport(TypedDict):
    removed: int
    active: int


def clone_python(source: Path, public: Path) -> None:
    public.mkdir()
    shutil.copy2(source, public / "python.exe")
    for name in ("DLLs", "Lib"):
        directory = source.parent / name
        if directory.is_dir():
            shutil.copytree(
                directory,
                public / name,
                ignore=shutil.ignore_patterns("__pycache__", "site-packages", "test", "tests"),
            )
    for pattern in ("python*.dll", "python*.zip", "vcruntime*.dll"):
        for path in source.parent.glob(pattern):
            shutil.copy2(path, public / path.name)
    package = public / "Lib" / "site-packages" / "finboard_research_kit"
    package.mkdir(parents=True)
    (package / "harness.py").write_text(PROBE, encoding="utf-8")
    grant_read_execute(public, "S-1-15-2-2")


def grant_read_execute(folder: Path, sid: str) -> None:
    icacls = Path(os.environ["SYSTEMROOT"]) / "System32" / "icacls.exe"
    subprocess.run(
        [str(icacls), str(folder), "/grant:r", f"*{sid}:(OI)(CI)(RX)"],
        check=True, capture_output=True,
    )


def prepare(base: Path, public: Path, name: str, **plan: object) -> tuple[Path, SandboxRequest]:
    stage = base / name
    nested_code = stage / "code" / "settings" / "research"
    nested_data = stage / "data" / "market" / "daily"
    for leaf in (nested_code, nested_data, stage / "out"):
        leaf.mkdir(parents=True)
    (stage / "code" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (nested_code / "note.txt").write_text("synthetic code settings", encoding="utf-8")
    (nested_data / "bars.txt").write_text("synthetic bars", encoding="utf-8")
    return stage / "out", {
        "python": str(public / "python.exe"),
        "runtime_root": str(public),
        "code_dir": str(stage / "code"),
        "data_dir": str(stage / "data"),
        "out_dir": str(stage / "out"),
        "profile_ledger": str(base / "sandbox-profiles"),
        "mode": "factor_series",
        "timeout_seconds": 10,
        "memory_mb": 128,
        "cpus": 1.0,
        "pids_limit": 1,
    }


def run(launcher: Path, request: SandboxRequest) -> SandboxReport:
    env = dict(launcher_environment(), FINBOARD_SANDBOX_SMOKE_SECRET="synthetic canary only")
    result = subprocess.run(
        [str(launcher)],
        input=json.dumps(request).encode("ascii"),
        capture_output=True,
        timeout=request["timeout_seconds"] + 30,
        env=env,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace").strip())
    return cast(SandboxReport, json.loads(result.stdout))


def check_installed_runtime(launcher: Path, base: Path, public: Path, private: list[Path]) -> None:
    if not private or any(not path.is_file() for path in private):
        raise RuntimeError("Expected existing private files for the installed sandbox probe")
    out, request = prepare(base, public, "installed")
    code_dir = Path(request["code_dir"])
    data_dir = Path(request["data_dir"])
    (code_dir / "manifest.toml").write_text('entry = "factor.compute"\n', encoding="utf-8")
    (code_dir / "factor.py").write_text(INSTALLED_FACTOR, encoding="utf-8")
    (code_dir / "params.json").write_text(
        json.dumps({"private_paths": [str(path) for path in private]}), encoding="utf-8",
    )
    (data_dir / "mount_manifest.json").write_text(
        json.dumps({"decision_at": "2026-01-05T15:00:00+08:00", "symbols": ["FBDEMO01.SH"]}),
        encoding="utf-8",
    )
    # The synthetic factor uses only its inputs from the manifest. Bars are loaded lazily.
    (data_dir / "bars.parquet").touch()
    request["mode"] = "factor"
    request["memory_mb"] = 768
    request["timeout_seconds"] = 30
    report = run(launcher, request)
    if report["exit_code"] != 0:
        error_path = out / "error.json"
        reason = json.loads(error_path.read_text(encoding="utf-8"))["message"] if error_path.is_file() else report
        raise RuntimeError(f"The installed sandbox factor failed: {reason}")
    assert (out / "scores.parquet").is_file()
    assert reclaim(launcher, request["profile_ledger"])["active"] == 0
    print("The installed research sandbox ran its real factor entry point and kept private files isolated")


def launcher_environment() -> dict[str, str]:
    keys = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "APPDATA", "LOCALAPPDATA",
            "USERPROFILE", "TEMP", "TMP", "COMSPEC")
    return {key: os.environ[key] for key in keys if key in os.environ}


def reclaim(launcher: Path, profile_ledger: str) -> ReclaimReport:
    result = subprocess.run(
        [str(launcher), "--reclaim-profiles"],
        input=json.dumps({"profile_ledger": profile_ledger}).encode("ascii"),
        capture_output=True,
        timeout=10,
        check=True,
        env=launcher_environment(),
    )
    return cast(ReclaimReport, json.loads(result.stdout))


def check_cancellation(
    launcher: Path,
    out: Path,
    request: SandboxRequest,
    *,
    caller_exit: bool,
) -> None:
    if sys.platform != "win32":
        raise RuntimeError("Windows is required")
    command = [str(launcher)]
    if caller_exit:
        command = [sys.executable, "-I", "-B", "-c", PARENT_PROBE, str(launcher)]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, env=launcher_environment())
    child = None
    native = None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
    kernel.WaitForSingleObject.restype = ctypes.c_ulong
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    try:
        assert process.stdin is not None
        process.stdin.write(json.dumps(request).encode("ascii"))
        process.stdin.close()
        deadline = time.monotonic() + 10
        while not (out / "pid.txt").exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("launcher exited before the cancellation probe started")
            time.sleep(0.05)
        child = kernel.OpenProcess(0x00100000, False, int((out / "pid.txt").read_text()))
        if not child:
            raise ctypes.WinError(ctypes.get_last_error())
        if caller_exit:
            native_pid = int((out.parent / "launcher-pid.txt").read_text())
            native = kernel.OpenProcess(0x00100000, False, native_pid)
            if not native:
                raise ctypes.WinError(ctypes.get_last_error())
        alive = reclaim(launcher, request["profile_ledger"])
        assert alive["active"] == 1, alive
        process.kill()
        process.wait(timeout=5)
        assert kernel.WaitForSingleObject(child, 5000) == 0, "sandbox child survived cancellation"
        if native:
            assert kernel.WaitForSingleObject(native, 5000) == 0, "launcher survived caller exit"
    finally:
        if child:
            kernel.CloseHandle(child)
        if native:
            kernel.CloseHandle(native)
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        recovered = reclaim(launcher, request["profile_ledger"])
        assert recovered["active"] == 0, recovered
    if not caller_exit:
        assert recovered["removed"] == 1, recovered


def main() -> None:
    if sys.platform != "win32":
        raise SystemExit("Windows is required")
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--launcher", required=True, type=Path)
    cli.add_argument("--scratch", required=True, type=Path, help="existing writable NTFS directory")
    cli.add_argument("--python", type=Path, default=Path(sys.base_prefix) / "python.exe")
    cli.add_argument("--public-runtime", type=Path, help="use an installed host's prepared Python directory")
    cli.add_argument("--private-path", type=Path, action="append", default=[])
    cli.add_argument("--local-address", type=ipaddress.IPv4Address, help="optional host IPv4 interface")
    args = cli.parse_args()
    with tempfile.TemporaryDirectory(prefix="finboard-native-smoke-", dir=args.scratch.resolve()) as staging:
        base = Path(staging)
        launcher = args.launcher.resolve(strict=True)
        if args.public_runtime:
            check_installed_runtime(launcher, base, args.public_runtime.resolve(strict=True), args.private_path)
            return
        public = base / "public"
        clone_python(args.python.resolve(), public)
        private = base / "private"
        private.mkdir()
        for name in ("app.py", "postgres.dat", "tushare.txt", "mcp.txt"):
            (private / name).write_text("synthetic private data", encoding="utf-8")
        # A regular AppContainer can read an AAP grant. LPAC must exclude it.
        grant_read_execute(private, "S-1-15-2-1")
        host_ipv4s = ["127.0.0.1"]
        local_address = args.local_address
        if local_address is None:
            with suppress(socket.gaierror):
                addresses = map(ipaddress.IPv4Address, socket.gethostbyname_ex(socket.gethostname())[2])
                local_address = next((address for address in addresses if not address.is_loopback), None)
        if local_address and not local_address.is_loopback:
            host_ipv4s.append(str(local_address))
        listeners = [socket.socket() for _ in host_ipv4s]
        private_registry = rf"Software\FinDashboardNativeSandboxSmoke-{secrets.token_hex(12)}"
        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, private_registry, access=winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, "probe", 0, winreg.REG_SZ, "synthetic private data")
            for address, listener in zip(host_ipv4s, listeners, strict=True):
                listener.bind((address, 0))
                listener.listen()
            out, request = prepare(
                base, public, "isolation",
                action="isolation",
                private=[str(path) for path in (*private.iterdir(), *args.private_path)],
                addresses=[listener.getsockname() for listener in listeners],
                host_local_app_data=os.environ["LOCALAPPDATA"],
                private_registry=private_registry,
            )
            report = run(launcher, request)
            assert report["exit_code"] == 0, report
            evidence = json.loads((out / "proof.json").read_text(encoding="utf-8"))
            assert evidence.pop("mode") == "factor_series"
            assert all(evidence.values()), evidence
        finally:
            for listener in listeners:
                listener.close()
            with suppress(FileNotFoundError):
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, private_registry)

        out, request = prepare(base, public, "oom", action="oom")
        request["memory_mb"] = 64
        report = run(launcher, request)
        assert report["oom_killed"], report
        assert report["exit_code"] == 137, report
        assert not (out / "unexpected.txt").exists()

        _, request = prepare(base, public, "timeout", action="burn")
        request["timeout_seconds"] = 2.0
        request["cpus"] = 0.5
        report = run(launcher, request)
        assert report["timed_out"], report
        assert report["exit_code"] == 124, report
        assert 0.05 < report["usage"]["cpu_seconds"] <= 1.5, report

        _, request = prepare(base, public, "pids", action="pids")
        report = run(launcher, request)
        assert report["stdout"].strip() == "blocked", report
        assert report["usage"]["processes"] == 1, report

        _, request = prepare(base, public, "logs", action="logs")
        report = run(launcher, request)
        assert report["exit_code"] == 0
        assert len(report["stdout"]) <= 64 * 1024
        assert len(report["stderr"]) <= 64 * 1024
        assert report["usage"]["stdout_truncated"]
        assert report["usage"]["stderr_truncated"]

        for caller_exit in (False, True):
            out, request = prepare(base, public, f"cancel-{caller_exit}", action="burn")
            request["timeout_seconds"] = 30
            check_cancellation(launcher, out, request, caller_exit=caller_exit)
        profile_ledger = Path(request["profile_ledger"])
        unrelated = profile_ledger / ("fb-rs-" + "f" * 24 + "-" + "f" * 32 + ".json")
        unrelated.write_text("synthetic foreign record", encoding="utf-8")
        assert reclaim(launcher, str(profile_ledger)) == {"active": 0, "removed": 0}
        assert unrelated.exists()
    print("Windows LPAC permissions, loopback, resource limits, logs, and cancellation passed")


if __name__ == "__main__":
    main()
