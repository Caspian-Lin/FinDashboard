"""Read back an existing topic, completed run and frozen releases on a local desktop."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Callable
from http.client import HTTPConnection, HTTPException
from typing import Any
from urllib.parse import quote

Payload = dict[str, Any]
_MAX_BODY = 32 * 1024 * 1024


class VerificationError(Exception):
    """Only use fixed diagnostics. Never print URLs, response bodies or research data."""


def _read(port: int, path: str) -> Payload:
    # Use a literal loopback connection. Never consult proxy settings or follow redirects.
    client = HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        client.request("GET", path, headers={"Accept": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            raise VerificationError(f"Read failed (HTTP {response.status}). Check access and IDs.")
        raw = response.read(_MAX_BODY + 1)
        if len(raw) > _MAX_BODY:
            raise VerificationError("Response exceeds 32 MiB. Use a smaller reference run.")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise VerificationError("Unexpected response type.")
        return data
    except (OSError, HTTPException, ValueError, RecursionError):
        raise VerificationError("Local read failed. Check the desktop service.") from None
    finally:
        client.close()


def _digest(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise VerificationError("Missing or invalid checksum.")
    return value


def _reference(read: Callable[[str], Payload], topic: str, run: str) -> Payload:
    if not re.fullmatch(r"RT-[a-zA-Z0-9_-]{1,29}", topic) or not re.fullmatch(
        r"RR-[a-zA-Z0-9_-]{1,93}", run
    ):
        raise VerificationError("Select a topic ID and a run ID.")
    health = read("/api/research-edition/health")
    runtime = health.get("runtime")
    if (
        health.get("status") != "ready"
        or health.get("edition") != "research"
        or not isinstance(runtime, dict)
        or runtime.get("backend") != "windows-native"
        or runtime.get("channel") not in ("preview", "release")
    ):
        raise VerificationError("Expected a ready Windows desktop research instance.")

    origin = f"/api/research/topics/{topic}"
    source = read(origin)
    revision = source.get("revision")
    if source.get("topic_id") != topic or type(revision) is not int or revision < 1:
        raise VerificationError("Topic or revision could not be verified.")
    link = read(f"{origin}/runs/{run}")
    goal = link.get("goal_version")
    if (
        link.get("topic_id") != topic
        or link.get("run_id") != run
        or link.get("run_status") != "completed"
        or not isinstance(goal, str)
        or not goal.strip()
    ):
        raise VerificationError("Expected a completed run in this topic.")
    checksums = {k: _digest(link.get(k)) for k in ("manifest_checksum", "result_checksum")}
    report = read(f"/api/research/runs/{run}")
    if (
        report.get("run_id") != run
        or report.get("status") != "completed"
        or not isinstance(report.get("result"), dict)
        or not report["result"]
    ):
        raise VerificationError("Expected the original completed report.")
    if any(report.get(k) != v for k, v in checksums.items()):
        raise VerificationError("Run checksums differ from the topic reference.")

    manifest = report.get("manifest")
    releases = manifest.get("dataset_releases") if isinstance(manifest, dict) else None
    if not isinstance(releases, list) or not releases:
        raise VerificationError("No frozen releases to verify.")
    verified: dict[str, str] = {}
    for entry in releases:
        key = entry.get("artifact_id") if isinstance(entry, dict) else None
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"[\w-][\w.:-]{0,127}", key)
            or key in verified
        ):
            raise VerificationError("Invalid or ambiguous release reference.")
        expected = _digest(entry.get("checksum"))
        release = read(f"/api/data/catalog/releases/{quote(key, safe='')}")
        if release.get("release_id") != key or release.get("release_checksum") != expected:
            raise VerificationError("Frozen release does not match the report.")
        verified[key] = expected

    return {
        "schema": 1,
        "channel": runtime["channel"],
        "topic": topic,
        "revision": revision,
        "goal": goal,
        "run": run,
        **checksums,
        "releases": verified,
    }


def verify(port: int, topic: str, run: str, expected: str | None = None) -> str:
    if not 1 <= port <= 65535:
        raise VerificationError("Invalid port.")
    if expected is not None:
        _digest(expected)
    record = _reference(lambda path: _read(port, path), topic, run)
    digest = hashlib.sha256(
        json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if expected is not None and digest != expected:
        raise VerificationError(
            "Reference changed. Keep the backup and review the original evidence."
        )
    return digest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--topic", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--expect", help="Fingerprint from before upgrade")
    args = parser.parse_args()
    try:
        print(verify(args.port, args.topic, args.run, args.expect))
    except VerificationError as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
