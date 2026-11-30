"""Read or seed a frozen research run through the installed desktop MCP bridge."""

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
from scripts.smoke_research_desktop import import_included_sample

_CLIENT = "msi-upgrade-e2e"
_TOPIC = "Native MSI upgrade verification"


class Bridge:
    def __init__(self, state: Path) -> None:
        self.state = state
        powershell = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        self.command = [
            str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(state / "mcp-bridge.ps1"), "-InstallRoot", str(state),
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
        path = self.state / "generic-clients" / f"client-{_CLIENT}.json"
        client_id = json.loads(path.read_text(encoding="utf-8-sig"))["client_id"]
        assert re.fullmatch(r"MC-[0-9a-f]{12}", client_id)
        return cast(str, client_id)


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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--previous-evidence", type=Path)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("expected the isolated desktop's loopback port")
    base = f"http://127.0.0.1:{args.port}"
    bridge = Bridge(args.state)
    hello = bridge.request("initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "native-upgrade-e2e", "version": "1"},
    })
    assert hello["serverInfo"]["name"] == "finboard"
    previous = (
        json.loads(args.previous_evidence.read_text(encoding="utf-8-sig"))["research"]
        if args.previous_evidence else None
    )
    topic_id, run_id = (
        (previous["topic_id"], previous["run_id"]) if previous else complete_sample(base, bridge)
    )
    actual = snapshot(base, bridge, topic_id, run_id)
    if previous and previous != actual:
        changed = [key for key in actual if actual[key] != previous.get(key)]
        raise RuntimeError(f"MSI upgrade changed frozen research evidence: {', '.join(changed)}")
    print(json.dumps(actual))


if __name__ == "__main__":
    main()
