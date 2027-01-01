"""The native launcher's pool threshold must not change general research defaults."""

import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from scripts import native_research_entrypoint as entrypoint

from finboard_app import research_distribution
from finboard_app.config import Settings, load_settings
from finboard_backtest.research_run.signal_engine import _resolve_period_feature_process_config

_THRESHOLD = "FINBOARD_RESEARCH_PRICE_FEATURE_PROCESS_MIN_SYMBOLS"
_WORKERS = "FINBOARD_RESEARCH_PRICE_FEATURE_PROCESS_WORKERS"


@pytest.mark.parametrize(
    ("role", "minimum", "workers", "expected"),
    [
        ("worker", None, None, (4, 32)),
        ("worker", "0", None, (4, 0)),
        ("worker", "81", "2", (2, 81)),
        ("worker", None, "0", (0, 32)),
        ("operator", None, None, (4, 0)),
    ],
)
def test_native_pool_threshold(
    role: str,
    minimum: str | None,
    workers: str | None,
    expected: tuple[int, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    argv = ["native_entrypoint.py", role]
    if role == "operator":
        argv.append("import")
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(entrypoint, "_configure_runtime", lambda: {})
    received: list[tuple[int, int]] = []

    def settings() -> Settings:
        return load_settings(env_file=str(tmp_path / "unused.env"))

    def capture() -> None:
        received.append(_resolve_period_feature_process_config(settings))

    monkeypatch.setattr(research_distribution, "main", capture)
    with patch.dict(os.environ):
        os.environ.pop(_THRESHOLD, None)
        os.environ.pop(_WORKERS, None)
        assert _resolve_period_feature_process_config(settings) == (4, 0)
        if minimum is not None:
            os.environ[_THRESHOLD] = minimum
        if workers is not None:
            os.environ[_WORKERS] = workers
        entrypoint.main()
        assert received == [expected]
