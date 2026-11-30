"""Exercise the Windows launcher with a private copy of Python and synthetic inputs."""

import argparse
import ctypes
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROBE = r"""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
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

    result = {
        "mode": args.mode,
        "read_data": (data / "bars.txt").read_text() == "synthetic bars",
        "code_write_denied": blocked(lambda: (code / "unexpected.txt").write_text("x")),
        "data_write_denied": blocked(lambda: (data / "bars.txt").write_text("x")),
        "runtime_write_denied": blocked(lambda: (Path(sys.executable).parent / "unexpected.txt").write_text("x")),
        "private_reads_denied": all(blocked(lambda: Path(path).read_bytes()) for path in plan["private"]),
        "network_denied": all(blocked(lambda: connect(address)) for address in plan["addresses"]),
        "caller_environment_denied": "FINBOARD_SANDBOX_SMOKE_SECRET" not in os.environ,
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
    icacls = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
    subprocess.run(
        [str(icacls), str(folder), "/grant:r", f"*{sid}:(OI)(CI)(RX)"],
        check=True, capture_output=True,
    )


def prepare(base: Path, public: Path, name: str, **plan: object) -> tuple[Path, dict]:
    stage = base / name
    for leaf in ("code", "data", "out"):
        (stage / leaf).mkdir(parents=True)
    (stage / "code" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (stage / "data" / "bars.txt").write_text("synthetic bars", encoding="utf-8")
    return stage / "out", {
        "python": str(public / "python.exe"),
        "runtime_root": str(public),
        "code_dir": str(stage / "code"),
        "data_dir": str(stage / "data"),
        "out_dir": str(stage / "out"),
        "mode": "factor_series",
        "timeout_seconds": 10,
        "memory_mb": 128,
        "cpus": 1.0,
        "pids_limit": 1,
    }


def run(launcher: Path, request: dict) -> dict:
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
    return json.loads(result.stdout)


def launcher_environment() -> dict[str, str]:
    keys = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "APPDATA", "LOCALAPPDATA",
            "USERPROFILE", "TEMP", "TMP", "COMSPEC")
    return {key: os.environ[key] for key in keys if key in os.environ}


def kill_launcher(launcher: Path, out: Path, request: dict) -> None:
    process = subprocess.Popen([str(launcher)], stdin=subprocess.PIPE, env=launcher_environment())
    child = None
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
        process.kill()
        process.wait(timeout=5)
        assert kernel.WaitForSingleObject(child, 5000) == 0, "sandbox child survived launcher exit"
    finally:
        if child:
            kernel.CloseHandle(child)
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        # A forced kill intentionally bypasses normal profile teardown. Remove
        # only the unique profile names recorded in this synthetic output.
        delete_profile = ctypes.WinDLL("userenv").DeleteAppContainerProfile
        delete_profile.argtypes = (ctypes.c_wchar_p,)
        delete_profile.restype = ctypes.c_long
        for entry in out.iterdir():
            if re.fullmatch(r"finboard-sandbox-[a-f0-9]{32}", entry.name):
                assert delete_profile(entry.name) == 0, "test AppContainer profile remained"


def main() -> None:
    if sys.platform != "win32":
        raise SystemExit("Windows is required")
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--launcher", required=True, type=Path)
    cli.add_argument("--scratch", required=True, type=Path, help="existing writable NTFS directory")
    cli.add_argument("--python", type=Path, default=Path(sys.base_prefix) / "python.exe")
    args = cli.parse_args()
    with tempfile.TemporaryDirectory(prefix="finboard-native-smoke-", dir=args.scratch.resolve()) as staging:
        base = Path(staging)
        public = base / "public"
        clone_python(args.python.resolve(), public)
        private = base / "private"
        private.mkdir()
        for name in ("app.py", "postgres.dat", "tushare.txt", "mcp.txt"):
            (private / name).write_text("synthetic private data", encoding="utf-8")
        # A regular AppContainer can read an AAP grant. LPAC must exclude it.
        grant_read_execute(private, "S-1-15-2-1")
        launcher = args.launcher.resolve()
        listener = socket.socket()
        with listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            out, request = prepare(
                base, public, "isolation",
                action="isolation",
                private=[str(path) for path in private.iterdir()],
                addresses=[listener.getsockname()],
            )
            report = run(launcher, request)
        assert report["exit_code"] == 0, report
        evidence = json.loads((out / "proof.json").read_text(encoding="utf-8"))
        assert evidence.pop("mode") == "factor_series"
        assert all(evidence.values()), evidence

        out, request = prepare(base, public, "oom", action="oom")
        request["memory_mb"] = 64
        report = run(launcher, request)
        assert report["oom_killed"] and report["exit_code"] == 137, report
        assert not (out / "unexpected.txt").exists()

        _, request = prepare(base, public, "timeout", action="burn")
        request.update(timeout_seconds=2.0, cpus=0.5)
        report = run(launcher, request)
        assert report["timed_out"] and report["exit_code"] == 124, report
        assert 0.05 < report["usage"]["cpu_seconds"] <= 1.5, report

        _, request = prepare(base, public, "pids", action="pids")
        report = run(launcher, request)
        assert report["stdout"].strip() == "blocked" and report["usage"]["processes"] == 1, report

        _, request = prepare(base, public, "logs", action="logs")
        report = run(launcher, request)
        assert report["exit_code"] == 0
        for stream in ("stdout", "stderr"):
            assert len(report[stream]) <= 64 * 1024
            assert report["usage"][stream + "_truncated"]

        out, request = prepare(base, public, "cancel", action="burn")
        request["timeout_seconds"] = 30
        kill_launcher(launcher, out, request)
    print("Windows LPAC permissions, loopback, resource limits, logs, and cancellation passed")


if __name__ == "__main__":
    main()
