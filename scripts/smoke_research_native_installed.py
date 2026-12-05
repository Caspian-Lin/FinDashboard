"""Verify code registration and a frozen research run through the installed MCP bridge."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, cast

from scripts import smoke_research_distribution as research

_CLIENT = "native-clean-e2e"
_TOPIC = "Native research clean installation verification"
_FACTOR = "installed_smoke_factor"
_FACTOR_FILES = {
    "manifest.toml": '[manifest]\nentry = "factor.compute"\n',
    "factor.py": "def compute(data):\n    return data\n",
}


class Bridge:
    def __init__(self, state: Path) -> None:
        self.state = state
        powershell = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        self.shell = [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]
        self.command = [
            *self.shell, str(state / "mcp-bridge.ps1"), "-InstallRoot", str(state),
            "-Client", f"generic-{_CLIENT}",
        ]

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        result = subprocess.run(
            self.command, input=(json.dumps(message) + "\n").encode(),
            timeout=60, check=True, capture_output=True,
        )
        response = json.loads(result.stdout)
        if "error" in response:
            raise RuntimeError(f"Installed MCP bridge rejected {method}: {response['error']['code']}")
        return cast(dict[str, Any], response["result"])

    def tool(self, name: str, arguments: dict[str, Any]) -> Any:
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        envelope = result.get("structuredContent") or json.loads(result["content"][0]["text"])
        if envelope["status"] != "ok":
            raise RuntimeError(f"{name}: {envelope.get('error', {}).get('kind', 'unknown')}")
        return envelope["data"]

    def client_id(self) -> str:
        client_id = json.loads(self.credential_path().read_text(encoding="utf-8-sig"))["client_id"]
        assert re.fullmatch(r"MC-[0-9a-f]{12}", client_id)
        return cast(str, client_id)

    def credential_path(self) -> Path:
        return self.state / "generic-clients" / f"client-{_CLIENT}.json"

    def prepare_client(self, edition: Path, env: dict[str, str]) -> None:
        operator_env = {**env, "FINBOARD_DESKTOP_NATIVE_STATE": str(self.state)}
        if (self.state / "private/service-runtime/python/python.exe").is_file():
            operator_env["FINBOARD_RESEARCH_INSTALLED_EDITION"] = str(edition)
        result = subprocess.run([
            *self.shell, str(edition / "finboard.ps1"), "desktop-client-config", "--name", _CLIENT,
        ], env=operator_env, cwd=edition, capture_output=True, check=False, timeout=60)
        if result.returncode:
            code = re.search(rb"\bdesktop_[a-z_]+(?=:)", result.stderr)
            reason = code[0].decode() if code else f"exit {result.returncode}"
            raise RuntimeError(f"The installed MCP client could not be configured ({reason})")


def complete_sample(base: str, bridge: Bridge) -> tuple[str, str]:
    release = research.import_included_sample(base)
    research.strategy(base)
    topic = bridge.tool("finboard_topic_write", {
        "operation": "create",
        "payload": {
            "title": _TOPIC, "question": "Does the installed MCP bridge complete the offline sample?",
            "goal": {
                "version": "v1", "criteria": "keep the completed deterministic sample",
                "source": {"kind": "document", "ref_id": "ROADMAP.md"},
            },
        },
    })
    args = research.starter_run_request(topic["topic_id"], bridge.tool)
    receipt = bridge.tool("finboard_topic_run_start", args)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        job = research.request(base, f"/api/jobs/{receipt['job_id']}")
        if job["status"] == "succeeded":
            run = bridge.tool("finboard_run_get", {"run_id": receipt["run_id"], "view": "detail"})
            assert release["checksum"] in {
                item["checksum"] for item in run["manifest"]["dataset_releases"]
            }
            return topic["topic_id"], receipt["run_id"]
        if job["status"] in {"failed", "cancelled", "interrupted"}:
            raise RuntimeError(f"Frozen research job ended in {job['status']}")
        time.sleep(0.5)
    raise TimeoutError("Frozen research job did not finish")


def snapshot(bridge: Bridge, topic_id: str, run_id: str, code_commit: str) -> dict[str, Any]:
    assert re.fullmatch(r"RT-[0-9a-f]+", topic_id)
    assert re.fullmatch(r"RR-[0-9a-f]+", run_id)
    assert re.fullmatch(r"[0-9a-f]{40}", code_commit)
    code = bridge.tool("finboard_research_code_list", {
        "kind": "factor", "name": _FACTOR, "commit": code_commit, "include_files": True,
    })
    artifact, = code["artifacts"]
    assert artifact["commit"] == code_commit
    assert artifact["status"] == "draft"
    assert code["files"] == _FACTOR_FILES
    topic = bridge.tool("finboard_topic_read", {"topic_id": topic_id})
    assert topic["topic_id"] == topic_id
    assert topic["title"] == _TOPIC
    link = bridge.tool("finboard_topic_run_get", {"topic_id": topic_id, "run_id": run_id})
    assert run_id in json.dumps(link)
    run = bridge.tool("finboard_run_get", {"run_id": run_id, "view": "detail"})
    assert run["status"] == "completed"
    release, = run["manifest"]["dataset_releases"]
    artifacts = bridge.tool("finboard_run_artifacts", {"run_id": run_id})
    assert artifacts
    frozen_artifacts = [(item["sequence"], item["stage"], item["checksum"]) for item in artifacts]
    assert all(re.fullmatch(r"[0-9a-f]{64}", item[2]) for item in frozen_artifacts)
    checksums = {
        "release_checksum": release["checksum"],
        "manifest_checksum": run["manifest_checksum"],
        "result_checksum": run["result_checksum"],
        "artifact_checksums_sha256": hashlib.sha256(
            json.dumps(frozen_artifacts, separators=(",", ":")).encode(),
        ).hexdigest(),
    }
    assert all(re.fullmatch(r"[0-9a-f]{64}", value) for value in checksums.values())
    return {
        "topic_id": topic_id, "run_id": run_id, "mcp_client_id": bridge.client_id(),
        "artifact_count": len(artifacts), "code_commit": code_commit, **checksums,
    }


def research_evidence(
    base: str, bridge: Bridge, version: str, before_restart: dict[str, Any] | None,
    *, replaced_client: bool = False,
) -> dict[str, Any]:
    hello = bridge.request("initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "native-clean-e2e", "version": "1"},
    })
    runtime = research.request(base, "/api/research-edition/health")["runtime"]
    assert runtime["backend"] == "windows-native"
    assert hello["serverInfo"]["name"] == "finboard"
    assert hello["serverInfo"]["version"] == runtime["version"] == version
    if before_restart is None:
        code = bridge.tool("finboard_research_code_submit", {
            "kind": "factor", "name": _FACTOR, "files": _FACTOR_FILES,
        })
        topic_id, run_id = complete_sample(base, bridge)
        return snapshot(bridge, topic_id, run_id, code["commit"])
    after = snapshot(
        bridge, before_restart["topic_id"], before_restart["run_id"], before_restart["code_commit"],
    )
    if replaced_client:
        if after["mcp_client_id"] == before_restart["mcp_client_id"]:
            raise RuntimeError("Preserved reinstall did not replace the detached smoke client")
        before_restart = {**before_restart, "mcp_client_id": after["mcp_client_id"]}
    if after != before_restart:
        mismatched = sorted(
            key for key in after.keys() | before_restart.keys() if after.get(key) != before_restart.get(key)
        )
        raise RuntimeError(f"Research evidence changed across the restart: {', '.join(mismatched)}")
    return after


def validate_installed_instance(edition: Path, state: Path) -> str:
    manifest = edition / "native-runtime.json"
    package = json.loads(manifest.read_text(encoding="utf-8"))
    instance = {"preview": "ResearchDesktopPreview", "release": "ResearchDesktop"}[package["channel"]]
    expected = Path(os.environ["LOCALAPPDATA"]) / "FinDashboard" / instance / "state"
    if state.resolve() != expected.absolute() or package["backend"] != "windows-native":
        raise ValueError("Expected the disposable user's default native instance")
    return str(package["version"])


def prepare_running_client(edition: Path, bridge: Bridge, port: int) -> None:
    state = bridge.state
    if bridge.credential_path().exists():
        raise ValueError("The clean install probe must create a new MCP client")
    postgres = state / "postgres-data" / "postmaster.pid"
    database_port = int(postgres.read_text(encoding="utf-8").splitlines()[3])
    password = (state / "private" / "postgres-password").read_text(encoding="ascii").strip()
    if not 1024 <= database_port <= 65535 or not re.fullmatch(r"[0-9a-f]{64}", password):
        raise ValueError("The manager did not initialize its private PostgreSQL cluster")
    bridge.prepare_client(edition, {
        **os.environ, "FINBOARD_RESEARCH_STATE_DIR": str(state), "FINBOARD_PORT": str(port),
        "FINBOARD_DB_URL": f"postgresql+psycopg://finboard:{password}@127.0.0.1:{database_port}/postgres",
    })


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--edition", type=Path, required=True)
    previous = parser.add_mutually_exclusive_group()
    previous.add_argument("--before-restart", type=Path)
    previous.add_argument("--before-reinstall", type=Path)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("expected the isolated desktop's loopback port")
    version = validate_installed_instance(args.edition, args.state)
    bridge = Bridge(args.state)
    before_restart = None
    previous_evidence = args.before_restart or args.before_reinstall
    if previous_evidence:
        before_restart = json.loads(previous_evidence.read_text(encoding="utf-8-sig"))["research"]
    if not args.before_restart:
        prepare_running_client(args.edition, bridge, args.port)
    result = research_evidence(
        f"http://127.0.0.1:{args.port}", bridge, version, before_restart,
        replaced_client=args.before_reinstall is not None,
    )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
