from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import pytest
from scripts import verify_research_upgrade as check

_TOPIC = "/api/research/topics/RT-old"
_LINK = _TOPIC + "/runs/RR-first"
_RUN = "/api/research/runs/RR-first"
_DATA = "/api/data/catalog/releases/source-v1"
_HEALTH = "/api/research-edition/health"


def _records() -> dict[str, dict[str, Any]]:
    checksums = {"manifest_checksum": "a" * 64, "result_checksum": "b" * 64}
    return {
        _HEALTH: {
            "edition": "research",
            "status": "ready",
            "runtime": {
                "backend": "windows-native",
                "channel": "release",
                "version": "0.2.1-alpha.1",
            },
        },
        _TOPIC: {"topic_id": "RT-old", "revision": 1, "title": "private"},
        _LINK: {
            "topic_id": "RT-old",
            "run_id": "RR-first",
            "goal_version": "v1",
            "run_status": "completed",
            **checksums,
        },
        _RUN: {
            "run_id": "RR-first",
            "status": "completed",
            "result": {"strategy_return": 0},
            "manifest": {"dataset_releases": [{"artifact_id": "source-v1", "checksum": "c" * 64}]},
            **checksums,
        },
        _DATA: {"release_id": "source-v1", "release_checksum": "c" * 64},
    }


def test_fingerprint_survives_version_and_port_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    responses = _records()
    read = Mock(side_effect=lambda port, path: responses[path])
    monkeypatch.setattr(check, "_read", read)
    before = check.verify(8200, "RT-old", "RR-first")
    assert len(before) == 64
    assert [call.args[1] for call in read.call_args_list] == [_HEALTH, _TOPIC, _LINK, _RUN, _DATA]
    responses[_HEALTH]["runtime"]["version"] = "0.2.1-alpha.2"
    assert check.verify(8300, "RT-old", "RR-first", before) == before
    responses[_TOPIC]["revision"] = 2
    with pytest.raises(check.VerificationError, match="Reference changed"):
        check.verify(8300, "RT-old", "RR-first", before)


@pytest.mark.parametrize(
    ("path", "changes"),
    [
        (_HEALTH, {"edition": "full"}),
        (_TOPIC, {"topic_id": "RT-other"}),
        (_LINK, {"run_id": "RR-other"}),
        (_LINK, {"run_status": "running"}),
        (_LINK, {"goal_version": None}),
        (_LINK, {"result_checksum": None}),
        (_RUN, {"result": None}),
        (_RUN, {"result_checksum": "f" * 64}),
        (_RUN, {"manifest": {"dataset_releases": [{"artifact_id": "../private"}]}}),
        (_DATA, {"release_checksum": "f" * 64}),
    ],
)
def test_unverified_reference_stops_at_source(path: str, changes: dict[str, Any]) -> None:
    responses = _records()
    responses[path].update(changes)
    reader = Mock(side_effect=responses.__getitem__)
    with pytest.raises(check.VerificationError) as exc:
        check._reference(reader, "RT-old", "RR-first")
    assert "private" not in str(exc.value)
    assert reader.call_args.args == (path,)


def test_channels_and_all_releases_are_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    responses = _records()
    second = "/api/data/catalog/releases/history-v2"
    releases = responses[_RUN]["manifest"]["dataset_releases"]
    releases.append({"artifact_id": "history-v2", "checksum": "d" * 64})
    responses[second] = {"release_id": "history-v2", "release_checksum": "d" * 64}
    read = Mock(side_effect=lambda port, path: responses[path])
    monkeypatch.setattr(check, "_read", read)
    before = check.verify(8200, "RT-old", "RR-first")
    assert read.call_args.args == (8200, second)

    responses[_HEALTH]["runtime"]["channel"] = "preview"
    with pytest.raises(check.VerificationError, match="Reference changed"):
        check.verify(8200, "RT-old", "RR-first", before)
    responses[_HEALTH]["runtime"]["channel"] = "release"
    responses[second]["release_checksum"] = "e" * 64
    with pytest.raises(check.VerificationError, match="Frozen release"):
        check.verify(8200, "RT-old", "RR-first", before)
    responses[second]["release_checksum"] = "d" * 64
    releases.append(releases[0])
    with pytest.raises(check.VerificationError, match="ambiguous release"):
        check.verify(8200, "RT-old", "RR-first", before)


def test_large_or_malformed_responses_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = Mock()
    monkeypatch.setattr(check, "HTTPConnection", factory)
    monkeypatch.setattr(check, "_MAX_BODY", 12)
    conn = factory.return_value
    response = conn.getresponse.return_value
    response.status = 200
    response.read.return_value = b'{"x":"12345"}'
    with pytest.raises(check.VerificationError, match="exceeds"):
        check._read(1234, _HEALTH)
    response.read.assert_called_once_with(13)
    response.read.return_value = b'{"private":'
    with pytest.raises(check.VerificationError, match="Local read failed") as exc:
        check._read(1234, _HEALTH)
    assert "private" not in str(exc.value)
    assert conn.close.call_count == 2


def test_loopback_only_no_redirect_no_response_dump(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = Mock()
    monkeypatch.setattr(check, "HTTPConnection", factory)
    with pytest.raises(check.VerificationError):
        check.verify(1234, "RT-old", "RR-first/../other")
    factory.assert_not_called()
    conn = factory.return_value
    response = conn.getresponse.return_value
    response.status = 302
    with pytest.raises(check.VerificationError, match="HTTP 302"):
        check.verify(1234, "RT-old", "RR-first")
    factory.assert_called_once_with("127.0.0.1", 1234, timeout=30)
    conn.request.assert_called_once_with("GET", _HEALTH, headers={"Accept": "application/json"})
    response.read.assert_not_called()
    conn.close.assert_called_once()
