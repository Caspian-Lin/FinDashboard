"""Read or seed a frozen research run through the installed desktop MCP bridge."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, cast

from scripts import smoke_research_distribution as research
from scripts.smoke_research_desktop import import_included_sample
from scripts.smoke_research_native import NativeProbe

_CLIENT = "msi-upgrade-e2e"
_TOPIC = "Native MSI upgrade verification"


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
        subprocess.run([
            *self.shell, str(edition / "finboard.ps1"), "desktop-client-config", "--name", _CLIENT,
        ], env={**env, "FINBOARD_DESKTOP_NATIVE_STATE": str(self.state)},
            cwd=edition, capture_output=True, check=True, timeout=60)


def complete_sample(base: str, bridge: Bridge) -> tuple[str, str]:
    release = import_included_sample(base)
    research.strategy(base)
    topic = bridge.tool("finboard_topic_write", {
        "operation": "create",
        "payload": {
            "title": _TOPIC, "question": "Does an MSI upgrade preserve this frozen instance?",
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


def snapshot(base: str, bridge: Bridge, topic_id: str, run_id: str) -> dict[str, Any]:
    assert re.fullmatch(r"RT-[0-9a-f]+", topic_id)
    assert re.fullmatch(r"RR-[0-9a-f]+", run_id)
    topic = research.request(base, f"/api/research/topics/{topic_id}")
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
        "artifact_count": len(artifacts), **checksums,
    }


def research_evidence(base: str, bridge: Bridge, previous: dict[str, Any] | None) -> dict[str, Any]:
    hello = bridge.request("initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "native-upgrade-e2e", "version": "1"},
    })
    assert hello["serverInfo"]["name"] == "finboard"
    if runtime := research.request(base, "/api/research-edition/health").get("runtime"):
        assert runtime["backend"] == "windows-native"
        assert hello["serverInfo"]["version"] == runtime["version"]
    topic_id, run_id = (
        (previous["topic_id"], previous["run_id"]) if previous else complete_sample(base, bridge)
    )
    actual = snapshot(base, bridge, topic_id, run_id)
    if previous and previous != actual:
        changed = [key for key in actual if actual[key] != previous.get(key)]
        raise RuntimeError(f"MSI upgrade changed frozen research evidence: {', '.join(changed)}")
    return actual


def validate_installed_instance(edition: Path, state: Path) -> Path:
    manifest = edition / "native-runtime.json"
    package = json.loads(manifest.read_text(encoding="utf-8"))
    instance = {"preview": "ResearchDesktopPreview", "release": "ResearchDesktop"}[package["channel"]]
    expected = Path(os.environ["LOCALAPPDATA"]) / "FinDashboard" / instance / "state"
    if state.resolve() != expected.absolute() or package["backend"] != "windows-native":
        raise ValueError("Expected the disposable user's default native instance")
    return manifest


def prepare_running_client(edition: Path, bridge: Bridge, port: int) -> None:
    state = bridge.state
    validate_installed_instance(edition, state)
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


def installed_backend(
    edition: Path, evidence: Path, state: Path, port: int, previous: dict[str, Any] | None,
) -> dict[str, Any]:
    manifest = validate_installed_instance(edition, state)
    bridge = Bridge(state)
    password_path = state / "private" / "postgres-password"
    database_version = state / "postgres-data" / "PG_VERSION"
    password = None
    if previous is None:
        if state.parent.exists():
            raise ValueError("The backend seed requires a new isolated instance")
    else:
        if database_version.read_text(encoding="ascii").strip() != "16":
            raise ValueError("The upgraded MSI must retain the original PostgreSQL cluster")
        if hashlib.sha256(bridge.credential_path().read_bytes()).hexdigest() != previous["dpapi_record_sha256"]:
            raise ValueError("The MSI upgrade changed the original sealed MCP record")
        password = password_path.read_text(encoding="ascii").strip()
        if not re.fullmatch(r"[0-9a-f]{64}", password):
            raise ValueError("The upgraded MSI must retain the original PostgreSQL secret")

    evidence.mkdir()
    probe = NativeProbe(edition, evidence, state=state, port=port, password=password)
    try:
        if previous is None:
            password_path.parent.mkdir()
            password_path.write_text(probe.password, encoding="ascii")
            probe.init()
        else:
            probe.commands("up", "-d")
        runtime = research.request(probe.base, "/api/research-edition/health").get("runtime")
        state_record = {"schema_version": 1, "port": port, "phase": "ready"}
        if runtime is not None:
            state_record["runtime"] = runtime
        (state / "state.json").write_text(json.dumps(state_record), encoding="ascii")
        if previous is None:
            bridge.prepare_client(edition, probe.env)
        snapshot = research_evidence(probe.base, bridge, previous["research"] if previous else None)
        dpapi_record_sha256 = hashlib.sha256(bridge.credential_path().read_bytes()).hexdigest()
        if previous and dpapi_record_sha256 != previous["dpapi_record_sha256"]:
            raise ValueError("Verification rewrote the original sealed MCP record")
    finally:
        probe.stop()
    for stopped_port in (probe.port, probe.db_port):
        with socket.socket() as connection:
            connection.settimeout(0.5)
            if connection.connect_ex(("127.0.0.1", stopped_port)) == 0:
                raise RuntimeError("The old backend did not stop before Windows Installer continued")
    return {
        "research": snapshot, "dpapi_record_sha256": dpapi_record_sha256,
        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "stopped": True,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--previous-evidence", type=Path)
    parser.add_argument("--installed-edition", type=Path)
    parser.add_argument("--evidence-directory", type=Path)
    parser.add_argument("--prepare-client-edition", type=Path)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("expected the isolated desktop's loopback port")
    if bool(args.installed_edition) != bool(args.evidence_directory):
        parser.error("installed backend verification requires the edition and a new evidence directory")
    if args.prepare_client_edition and (args.installed_edition or args.previous_evidence):
        parser.error("preparing a running MCP client requires a clean install")
    previous = json.loads(args.previous_evidence.read_text(encoding="utf-8-sig")) if args.previous_evidence else None
    if args.installed_edition:
        result = installed_backend(args.installed_edition, args.evidence_directory, args.state, args.port, previous)
    else:
        bridge = Bridge(args.state)
        if args.prepare_client_edition:
            prepare_running_client(args.prepare_client_edition, bridge, args.port)
        result = research_evidence(f"http://127.0.0.1:{args.port}", bridge, previous["research"] if previous else None)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
