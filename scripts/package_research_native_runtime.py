"""准备 Windows x64 MSI 使用的原生研究运行时。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from urllib.request import urlopen
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Source:
    version: str
    archive: str
    url: str
    sha256: str


# https://github.com/astral-sh/python-build-standalone/releases/tag/20261124
PYTHON = Source(
    "3.12.16",
    "cpython-3.12.16+20261124-x86_64-pc-windows-msvc-install_only_stripped.tar.gz",
    "https://github.com/astral-sh/python-build-standalone/releases/download/20261124/"
    "cpython-3.12.16%2B20261124-x86_64-pc-windows-msvc-install_only_stripped.tar.gz",
    "96694b50dcfde13d56e40346ddaa552a9cd650290e9b933cecf83c1d82226960",
)
# https://www.enterprisedb.com/download-postgresql-binaries
POSTGRES = Source(
    "16.16-2",
    "postgresql-16.16-2-windows-x64-binaries.zip",
    "https://get.enterprisedb.com/postgresql/postgresql-16.16-2-windows-x64-binaries.zip",
    "add1de261b150e6923266abee293f05050795e73f5356158aee4221a2170c073",
)
# https://github.com/git-for-windows/git/releases/tag/v2.56.1.windows.1
MINGIT = Source(
    "2.56.1",
    "MinGit-2.56.1-64-bit.zip",
    "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.1/"
    "MinGit-2.56.1-64-bit.zip",
    "4a92850b6e917da4fd010669b614b55dccf5b0ec333a534cc4be4700dfefdafd",
)
PG_PROGRAMS = {
    "createdb.exe", "initdb.exe", "pg_ctl.exe", "pg_dump.exe", "pg_isready.exe",
    "pg_restore.exe", "postgres.exe", "psql.exe",
}
SHARED_PACKAGES = {
    "_polars_runtime_32", "dateutil", "finboard_research_kit", "numpy", "pandas", "polars",
    "polars_runtime_32", "pyarrow", "python_dateutil", "pytz", "six", "threadpoolctl", "tzdata",
}
APP_PACKAGES = (
    "finboard-api", "finboard-app", "finboard-backtest", "finboard-broker", "finboard-core",
    "finboard-data", "finboard-mcp", "finboard-persistence", "finboard-reconcile",
    "finboard-risk", "finboard-scheduler", "finboard-shared", "finboard-simulation",
)


def _digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _fetch(source: Source, cache: Path, *, offline: bool) -> Path:
    output = cache / source.archive
    if output.exists():
        if _digest(output) != source.sha256:
            raise ValueError(f"Cached SHA-256 mismatch: {source.archive}")
        return output
    if offline:
        raise FileNotFoundError(f"Missing pinned archive in offline cache: {source.archive}")
    cache.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {source.archive}", flush=True)
    with tempfile.NamedTemporaryFile(dir=cache, prefix=".download-", delete=False) as download:
        temporary = Path(download.name)
    try:
        with urlopen(source.url, timeout=90) as response, temporary.open("wb") as stream:
            shutil.copyfileobj(response, stream, length=1024 * 1024)
        if _digest(temporary) != source.sha256:
            raise ValueError(f"Download SHA-256 mismatch: {source.archive}")
        temporary.replace(output)
        return output
    finally:
        temporary.unlink(missing_ok=True)


def _stage_python(source: Path, runtime: Path) -> None:
    with tarfile.open(source, "r:gz") as archive:
        for member in archive:
            path = PurePosixPath(member.name)
            if path.parts[0] != "python":
                raise ValueError("Unexpected Python archive layout")
            if path.parts[1:2] in {("Scripts",), ("include",), ("libs",)} or path.parts[1:3] in {
                ("Lib", "site-packages"), ("Lib", "test"), ("Lib", "ensurepip"),
            }:
                continue
            archive.extract(member, runtime, filter="data")


def _stage_postgres(source: Path, runtime: Path) -> None:
    target = runtime / "postgres"
    with zipfile.ZipFile(source) as archive:
        for entry in archive.infolist():
            path = PurePosixPath(entry.filename)
            if entry.is_dir() or path.parts[0] != "pgsql":
                continue
            suffix = path.suffix.lower()
            name = path.name.lower()
            group = path.parts[1]
            include = (
                (group in {"lib", "share"} and suffix not in {".pdb", ".lib"})
                or (group == "bin" and (
                    name in PG_PROGRAMS
                    or (suffix == ".dll" and not name.startswith(("wx", "testplug")))
                ))
                or (len(path.parts) == 2 and name in {"server_license.txt", "commandlinetools_3rd_party_licenses.txt"})
            )
            if not include:
                continue
            # The official archive is pinned. Enforce the source layout before rewriting its root.
            if ".." in path.parts or "\\" in entry.filename or ":" in entry.filename:
                raise ValueError("Unexpected PostgreSQL archive layout")
            destination = target.joinpath(*path.parts[1:])
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as stream, destination.open("xb") as out:
                shutil.copyfileobj(stream, out)
    for name in PG_PROGRAMS:
        if not (target / "bin" / name).is_file():
            raise ValueError(f"PostgreSQL archive is missing {name}")
    # App-local Visual C++ runtime supplied by the standalone Python distribution.
    for dll in (runtime / "python").glob("vcruntime*.dll"):
        if not (target / "bin" / dll.name).exists():
            shutil.copyfile(dll, target / "bin" / dll.name)
    # PostgreSQL's ICU imports the C++ runtime under its original name. Reuse the
    # bytes already supplied by the locked Windows PyArrow wheel inside this package.
    msvcp = target / "bin" / "msvcp140.dll"
    if not msvcp.is_file():
        pyarrow_libs = runtime / "python" / "Lib" / "site-packages" / "pyarrow.libs"
        redistributable = list(pyarrow_libs.glob("msvcp140-*.dll"))
        if len(redistributable) != 1:
            raise ValueError("Expected one app-local msvcp140 DLL from the locked Windows PyArrow wheel")
        shutil.copyfile(redistributable[0], msvcp)


def _is_shared(name: str) -> bool:
    return any(name == module or name.startswith((f"{module}.", f"{module}-")) for module in SHARED_PACKAGES)


def _stage_packages(runtime: Path, workspace: Path, *, offline: bool) -> Path:
    python = runtime / "python" / "python.exe"
    environment = workspace / "dependencies"
    tmp = workspace / "temp"
    tmp.mkdir()
    env = {
        **os.environ, "TEMP": str(tmp), "TMP": str(tmp),
        "UV_PROJECT_ENVIRONMENT": str(environment), "UV_LINK_MODE": "copy",
        "UV_CONCURRENT_BUILDS": "1",
    }
    args = [
        "uv", "sync", "--locked", "--no-dev", "--no-install-workspace", "--no-python-downloads",
        "--python", str(python), "--package", "findashboard", "--package", "finboard-api",
        "--package", "finboard-research-kit",
    ]
    if offline:
        args.append("--offline")
    subprocess.run(args, cwd=ROOT, env=env, check=True)
    shared = runtime / "python" / "Lib" / "site-packages"
    private = runtime / "app"
    shared.mkdir(parents=True)
    private.mkdir()
    for item in sorted((environment / "Lib" / "site-packages").iterdir()):
        if item.name in {"__pycache__", "_virtualenv.py", "_virtualenv.pth", ".lock"}:
            continue
        if item.suffix == ".pth" and item.name != "pywin32.pth":
            raise ValueError(f"Package uses an unsupported path hook: {item.name}")
        target = (shared if _is_shared(item.name.lower()) else private) / item.name
        if item.is_dir():
            shutil.copytree(
                item, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pdb", "tests"),
            )
        else:
            shutil.copyfile(item, target)
    for name in (*APP_PACKAGES, "finboard-research-kit"):
        module = name.replace("-", "_")
        destination = shared if _is_shared(module) else private
        shutil.copytree(
            ROOT / "packages" / name / "src" / module, destination / module,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    return python


def _build_web(*, offline: bool) -> Path:
    web = ROOT / "web"
    npm = shutil.which("npm.cmd") or "npm.cmd"
    args = [npm, "ci", "--no-audit", "--no-fund"]
    if offline:
        args.append("--offline")
    subprocess.run(args, cwd=web, check=True)
    subprocess.run(
        [npm, "run", "build"], cwd=web, check=True,
        env={**os.environ, "VITE_FINBOARD_RESEARCH_EDITION": "true"},
    )
    return web / "dist"


def _build_starter(python: Path, runtime: Path, destination: Path) -> None:
    subprocess.run([
        str(python), "-I", "-B", "-c",
        "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
        "sys.argv.pop(0); runpy.run_path(sys.argv[0],run_name='__main__')",
        str(runtime / "app"), str(ROOT / "scripts" / "build_research_starter.py"), str(destination),
    ], check=True)


def _write_manifest(edition: Path, *, preview: bool, revision: str, version: str) -> dict[str, object]:
    paths = sorted(path for path in edition.rglob("*") if path.is_file())
    with ThreadPoolExecutor(max_workers=8) as workers:
        files = {
            path.relative_to(edition).as_posix(): digest
            for path, digest in zip(paths, workers.map(_digest, paths), strict=True)
        }
    manifest: dict[str, object] = {
        "schema_version": 1,
        "backend": "windows-native",
        "channel": "preview" if preview else "release",
        "version": version,
        "source_revision": revision,
        "sources": {"python": asdict(PYTHON), "postgres": asdict(POSTGRES), "git": asdict(MINGIT)},
        "lock_sha256": _digest(ROOT / "uv.lock"),
        "files": files,
    }
    (edition / "native-runtime.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def _write_native_acl(edition: Path, destination: Path) -> None:
    wix = ElementTree.Element("Wix", {"xmlns": "http://schemas.microsoft.com/wix/2006/wi"})
    fragment = ElementTree.SubElement(wix, "Fragment")
    install_dir = ElementTree.SubElement(fragment, "DirectoryRef", Id="INSTALLDIR")
    edition_dir = ElementTree.SubElement(install_dir, "Directory", Id="FinboardNativeEditionAclDir", Name="edition")
    runtime = edition / "runtime"
    runtime_dir = ElementTree.SubElement(edition_dir, "Directory", Id="FinboardNativeRuntimeAclDir", Name="runtime")
    directories = {runtime: runtime_dir}
    private_acl = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)"
    shared_acl = private_acl + "(A;OICI;0x1200a9;;;S-1-15-2-2)"
    rules = []

    # Windows Installer can create nested resource directories before locking their parents.
    # Protect every installed directory so files inherit directly from a protected parent.
    for name in ("python", "app", "postgres", "git", "migrations"):
        subtree = runtime / name
        installed_dirs = {
            parent for file in subtree.rglob("*") if file.is_file()
            for parent in file.parents if parent.is_relative_to(subtree)
        }
        for path in sorted(installed_dirs):
            key = path.relative_to(runtime).as_posix().casefold()
            digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
            directory_id = f"FinboardNativeDir{digest}"
            directories[path] = ElementTree.SubElement(
                directories[path.parent], "Directory", Id=directory_id, Name=path.name,
            )
            rules.append((directory_id, f"FinboardNativeAcl{digest}", shared_acl if name == "python" else private_acl))

    component = ElementTree.SubElement(
        directories[runtime / "python"], "Component", Id="FinboardNativePythonAcl",
        Guid="EABE9DEE-22B4-42BC-A1E6-9426DF5C13B3", Win64="yes", KeyPath="yes",
    )
    for directory_id, permission_id, acl in rules:
        folder = ElementTree.SubElement(component, "CreateFolder", Directory=directory_id)
        ElementTree.SubElement(folder, "PermissionEx", Id=permission_id, Sddl=acl)
    ElementTree.indent(wix)
    ElementTree.ElementTree(wix).write(destination, encoding="utf-8", xml_declaration=True)


def package(args: argparse.Namespace) -> None:
    if sys.platform != "win32" or platform.machine().upper() != "AMD64":
        raise RuntimeError("The native desktop runtime must be built on Windows x64")
    version = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", args.version)
    if version is None or any(int(part) > limit for part, limit in zip(version.groups(), (255, 255, 65535), strict=True)):
        raise ValueError("MSI version exceeds Windows Installer limits")
    output = args.output.resolve()
    config = args.config.resolve()
    if output.exists() or config.is_relative_to(output):
        raise ValueError("Choose a new edition directory and put Tauri configuration outside it")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    inputs = [_fetch(source, args.cache.resolve(), offline=args.offline) for source in (PYTHON, POSTGRES, MINGIT)]
    web = (args.web_dist or _build_web(offline=args.offline)).resolve(strict=True)
    if not (web / "index.html").is_file():
        raise ValueError("Invalid compiled study Web directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    config.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".desktop-native-") as directory:
        workspace = Path(directory)
        edition = workspace / "edition"
        runtime = edition / "runtime"
        runtime.mkdir(parents=True)
        _stage_python(inputs[0], runtime)
        python = _stage_packages(runtime, workspace, offline=args.offline)
        _stage_postgres(inputs[1], runtime)
        with zipfile.ZipFile(inputs[2]) as git:
            git.extractall(runtime / "git")
        shutil.copyfile(ROOT / "scripts" / "native_research_entrypoint.py", runtime / "app" / "native_entrypoint.py")
        # Alembic reads its INI using the Windows locale, including comment lines.
        ini = (ROOT / "alembic.ini").read_text(encoding="utf-8").splitlines(keepends=True)
        (runtime / "alembic.ini").write_text(
            "".join(line for line in ini if not line.lstrip().startswith(("#", ";"))),
            encoding="ascii",
        )
        shutil.copytree(ROOT / "migrations", runtime / "migrations", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "docs" / "research", runtime / "docs" / "research")
        subprocess.run([
            sys.executable, str(ROOT / "scripts" / "build_research_doc_index.py"),
            str(runtime / "docs" / "research"), str(runtime / "docs" / "source-index.json"), revision,
        ], check=True)
        shutil.copytree(web, runtime / "web")
        shutil.copytree(ROOT / ".agents" / "skills" / "finboard-research", edition / "finboard-research")
        for name in ("finboard.ps1", "desktop-host.ps1", "desktop-harnesses.ps1", "installer-clients.ps1", "mcp-bridge.ps1"):
            shutil.copyfile(ROOT / "docker" / "research" / name, edition / name)
        if args.sandbox_launcher:
            shutil.copyfile(args.sandbox_launcher, runtime / "finboard-research-sandbox.exe")
        if args.starter:
            shutil.copyfile(args.starter, edition / "starter.zip")
        else:
            _build_starter(python, runtime, edition / "starter.zip")
        manifest = _write_manifest(edition, preview=args.preview, revision=revision, version=args.version)
        edition.rename(output)

    # Each native channel has its own Windows Installer identity, independent of the pre-release Docker packages.
    upgrade_code = "2a3fcfdb-4d6a-446a-91a8-5032848c691d" if args.preview else "c5e348c3-3925-4833-9d49-93700464841b"
    wix: dict[str, object] = {"template": "windows/native-msi.wxs", "upgradeCode": upgrade_code}
    bundle: dict[str, object] = {
        "resources": {Path(os.path.relpath(output, config.parent)).as_posix(): "edition/"},
        "windows": {"wix": wix},
    }
    bundle_config: dict[str, object] = {"version": args.version, "bundle": bundle}
    if args.preview:
        bundle_config.update(productName="FinDashboard Research Preview", identifier="com.findashboard.research.preview")
    if args.sandbox_launcher:
        acl_fragment = config.with_name("native-python-acl.wxs")
        _write_native_acl(output, acl_fragment)
        wix.update(fragmentPaths=[acl_fragment.name], componentRefs=["FinboardNativePythonAcl"])
    config.write_text(json.dumps(bundle_config, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: manifest[key] for key in ("backend", "source_revision", "sources", "lock_sha256")}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="新的 MSI edition 资源目录")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--cache", type=Path, default=ROOT / ".tmp" / "desktop-native-inputs")
    parser.add_argument("--offline", action="store_true", help="只使用已有归档及 uv/npm 缓存")
    parser.add_argument("--web-dist", type=Path)
    parser.add_argument("--starter", type=Path)
    parser.add_argument("--sandbox-launcher", type=Path)
    package(parser.parse_args())


if __name__ == "__main__":
    main()
