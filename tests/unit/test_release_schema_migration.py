"""首发迁移的离线 DDL 只包含现行结构。"""

import subprocess
import sys

from alembic.config import Config
from alembic.script import ScriptDirectory


def test_release_schema_builds_current_tables_without_preview_backfill() -> None:
    history = ScriptDirectory.from_config(Config("alembic.ini"))
    assert [revision.revision for revision in history.walk_revisions()] == ["d32a17e8b649"]

    sql = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "alembic", "upgrade", "head", "--sql"],
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    ).stdout
    for table in ("orders", "positions", "research_topics", "research_factor_series", "mcp_clients"):
        assert f"CREATE TABLE public.{table} (" in sql
    assert "uq_background_jobs_idempotency_active" in sql
    assert "artifact_relpath character varying(260) NOT NULL" in sql
    assert "opencode_" not in sql
    assert "\nUPDATE " not in sql
    assert "\nDROP " not in sql
