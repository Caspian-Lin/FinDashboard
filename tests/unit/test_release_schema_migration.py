"""首发迁移的离线 DDL 只包含现行结构。"""

from io import StringIO

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory


def test_release_schema_builds_current_tables_without_preview_backfill() -> None:
    output = StringIO()
    config = Config("alembic.ini", output_buffer=output)
    history = ScriptDirectory.from_config(config)
    assert [revision.revision for revision in history.walk_revisions()] == ["d32a17e8b649"]

    command.upgrade(config, "head", sql=True)

    sql = output.getvalue()
    for table in ("orders", "positions", "research_topics", "research_factor_series", "mcp_clients"):
        assert f"CREATE TABLE public.{table} (" in sql
    assert "uq_background_jobs_idempotency_active" in sql
    assert "artifact_relpath character varying(260) NOT NULL" in sql
    assert "opencode_" not in sql
    assert "\nUPDATE " not in sql
    assert "\nDROP " not in sql
