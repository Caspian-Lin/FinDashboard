"""Compare the launcher with CRT-free PE probes and a staged CPython runtime."""

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from smoke_windows import clone_python, grant_read_execute, prepare, run

_MARKER = "finboard startup reached"


def compare_startup(
    launcher: Path, python: Path, console: Path, windows: Path, scratch: Path,
    dll_probe: Path | None,
) -> None:
    with TemporaryDirectory(prefix="finboard-startup-", dir=scratch) as staging:
        base = Path(staging)
        public_python = base / "python"
        clone_python(python, public_python)
        package = public_python / "Lib" / "site-packages" / "finboard_research_kit"
        (package / "harness.py").write_text(f"print({_MARKER!r})\n", encoding="utf-8")

        runtimes = [("cpython", public_python)]
        for name, source in (("win32_console", console), ("win32_windows", windows)):
            public = base / name
            public.mkdir()
            shutil.copy2(source, public / "python.exe")
            grant_read_execute(public, "S-1-15-2-2")
            runtimes.append((name, public))

        for name, public in runtimes:
            for pids in (1, 4):
                _, request = prepare(base, public, f"run-{name}-{pids}")
                request["pids_limit"] = pids
                result: dict[str, object] = {
                    "drive": scratch.drive,
                    "runtime": name,
                    "pids_limit": pids,
                }
                try:
                    report = run(launcher, request)
                except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    detail = str(exc)
                    result["launcher_error"] = (
                        detail if detail.startswith("windows_native_sandbox_unavailable:")
                        else type(exc).__name__
                    )
                else:
                    result.update(
                        exit_code=f"0x{report['exit_code'] & 0xffffffff:08X}",
                        reached_entrypoint=report["stdout"].strip() == _MARKER,
                        emitted_stderr=bool(report["stderr"]),
                        processes=report["usage"]["processes"],
                        timed_out=report["timed_out"],
                        oom_killed=report["oom_killed"],
                    )
                print(json.dumps(result), flush=True)
        if dll_probe is not None:
            shutil.copyfile(dll_probe, public_python / "python.exe")
            _, request = prepare(base, public_python, "run-dll-probe")
            report = run(launcher, request)
            lines = [
                line for line in report["stdout"].splitlines()
                if re.fullmatch(r"[a-z0-9_.-]+ [a-z_]+=0x[0-9A-F]{8}", line)
            ]
            print(json.dumps({
                "drive": scratch.drive,
                "runtime": "cpython_dependencies",
                "exit_code": f"0x{report['exit_code'] & 0xffffffff:08X}",
                "dll_probe": lines,
            }), flush=True)


def main() -> None:
    if sys.platform != "win32":
        raise SystemExit("Windows is required")
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--launcher", required=True, type=Path)
    cli.add_argument("--python", required=True, type=Path)
    cli.add_argument("--console-probe", required=True, type=Path)
    cli.add_argument("--windows-probe", required=True, type=Path)
    cli.add_argument("--dll-probe", type=Path)
    cli.add_argument("--scratch", action="append", required=True, type=Path)
    args = cli.parse_args()
    for scratch in args.scratch:
        compare_startup(
            args.launcher.resolve(), args.python.resolve(),
            args.console_probe.resolve(), args.windows_probe.resolve(), scratch.resolve(),
            args.dll_probe.resolve() if args.dll_probe else None,
        )


if __name__ == "__main__":
    main()
