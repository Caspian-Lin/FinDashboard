"""Windows bridge rejects a wrong listener before forwarding the MCP request."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_BRIDGE = Path(__file__).resolve().parents[2] / "docker" / "research" / "mcp-bridge.ps1"


@pytest.mark.skipif(sys.platform != "win32", reason="The desktop bridge uses Windows DPAPI")
@pytest.mark.parametrize("runtime_version", ["250.0.18045", "0.2.0-alpha.3"])
def test_native_mcp_checks_listener_and_existing_session_stops_after_detach(
    tmp_path: Path, runtime_version: str
) -> None:
    identity = {
        "backend": "windows-native", "channel": "preview", "version": runtime_version,
        "source_revision": "e" * 40,
    }
    health: dict[str, object] = {
        "status": "ready", "edition": "research", "runtime": identity.copy(),
    }
    observed: list[tuple[str, str | None]] = []
    shell = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    powershell = [str(shell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]
    token = "bridge-test-token"
    credential = tmp_path / "codex.json"
    sealed = subprocess.check_output([
        *powershell, "-Command",
        "Add-Type -AssemblyName System.Security; "
        "$value = [Security.Cryptography.ProtectedData]::Protect("
        f"[Text.Encoding]::UTF8.GetBytes('{token}'), $null, 'CurrentUser'); "
        "[Console]::Write([Convert]::ToBase64String($value))",
    ], text=True, timeout=15)
    credential.write_text(json.dumps({"sealed": sealed, "client_id": "MC-test"}), encoding="utf-8")

    class Gateway(BaseHTTPRequestHandler):
        def reply(self, value: object) -> None:
            payload = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            observed.append((self.path, self.headers.get("Authorization")))
            if self.path.endswith("/mcp-status"):
                self.reply({
                    "connection": "reachable", "authorization": "authorized",
                    "scopes": ["research.read"], "runtime": health["runtime"],
                    "catalog": health["mcp_catalog"],
                })
            else:
                self.reply(health)

        def do_POST(self) -> None:
            observed.append((self.path, self.headers.get("Authorization")))
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            result = (
                {"instructions": "shared workflow " * 3000, "capabilities": {"tools": {"listChanged": False}}}
                if request["method"] == "initialize" else {}
            )
            self.reply({"jsonrpc": "2.0", "id": request["id"], "result": result})

    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as gateway, ThreadPoolExecutor(max_workers=2) as pool:
        listener = pool.submit(gateway.serve_forever)
        try:
            (tmp_path / "state.json").write_text(json.dumps({
                "schema_version": 1, "port": gateway.server_port, "phase": "ready", "runtime": identity,
            }), encoding="utf-8")
            with subprocess.Popen([
                *powershell, "-File", str(_BRIDGE), "-InstallRoot", str(tmp_path), "-Client", "codex",
            ], text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as bridge:
                def request(
                    sequence: int, method: str = "tools/list", *, expect_change: bool = False,
                ) -> dict[str, object]:
                    assert bridge.stdin is not None
                    assert bridge.stdout is not None
                    bridge.stdin.write(json.dumps({"jsonrpc": "2.0", "id": sequence, "method": method}) + "\n")
                    bridge.stdin.flush()
                    if expect_change:
                        change = json.loads(pool.submit(bridge.stdout.readline).result(timeout=15))
                        assert change["method"] == "notifications/tools/list_changed"
                    return dict(json.loads(pool.submit(bridge.stdout.readline).result(timeout=15)))

                health["runtime"] = {**identity, "version": "250.0.18036"}
                wrong_version = request(1)
                assert "runtime mismatch" in str(wrong_version["error"])

                del health["runtime"]
                docker = request(2)
                assert "runtime mismatch" in str(docker["error"])
                assert observed == [("/api/research-edition/health", None)] * 2

                health["runtime"] = identity.copy()
                assert request(3)["result"] == {}
                assert observed[-2:] == [("/api/research-edition/health", None), ("/mcp", f"Bearer {token}")]

                health["mcp_catalog"] = {"version": "f" * 64, "tool_count": 160, "description_bytes": 300}
                initialized = request(4, "initialize")["result"]
                assert isinstance(initialized, dict)
                assert "instructions" not in initialized
                assert initialized["capabilities"]["tools"]["listChanged"]
                assert initialized["_meta"]["finboard/catalog"] == health["mcp_catalog"]
                health["mcp_catalog"] = {"version": "e" * 64, "tool_count": 161}
                assert request(5, expect_change=True)["result"] == {}
                assert request(6)["result"] == {}
                status = subprocess.check_output([
                    *powershell, "-File", str(_BRIDGE), "-InstallRoot", str(tmp_path), "-Client", "codex", "-Status",
                ], timeout=15, text=True)
                assert token not in status
                result = json.loads(status)
                assert result["authorization"] == "authorized"
                assert result["runtime"] == identity
                assert result["catalog"] == health["mcp_catalog"]

                before_detach = len(observed)
                credential.unlink()
                detached = request(7)
                assert "removed or replaced" in str(detached["error"])
                assert len(observed) == before_detach

                assert bridge.stdin is not None
                bridge.stdin.close()
                assert bridge.wait(timeout=5) == 0
        finally:
            gateway.shutdown()
            listener.result(timeout=5)
