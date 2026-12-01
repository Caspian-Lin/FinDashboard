"""首发迁移的离线 DDL 只包含现行结构。"""

import re
import subprocess
import sys

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Table

from finboard_persistence.models import (
    ResearchBalanceSheetModel,
    ResearchCashflowStatementModel,
    ResearchDividendModel,
    ResearchFinancialIndicatorModel,
    ResearchIncomeStatementModel,
)


@pytest.fixture(scope="module")
def release_upgrade_sql() -> str:
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "alembic", "upgrade", "head", "--sql"],
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    ).stdout


def test_release_schema_builds_current_tables_without_preview_backfill(
    release_upgrade_sql: str,
) -> None:
    history = ScriptDirectory.from_config(Config("alembic.ini"))
    assert [revision.revision for revision in history.walk_revisions()] == ["d32a17e8b649"]

    sql = release_upgrade_sql
    for table in ("orders", "positions", "research_topics", "research_factor_series", "mcp_clients"):
        assert f"CREATE TABLE public.{table} (" in sql
    assert "uq_background_jobs_idempotency_active" in sql
    assert "artifact_relpath character varying(260) NOT NULL" in sql
    assert "opencode_" not in sql
    assert "\nUPDATE " not in sql
    assert "\nDROP " not in sql


@pytest.mark.parametrize("table", [
    ResearchBalanceSheetModel.__table__,
    ResearchCashflowStatementModel.__table__,
    ResearchDividendModel.__table__,
    ResearchFinancialIndicatorModel.__table__,
    ResearchIncomeStatementModel.__table__,
], ids=lambda table: table.name)
def test_release_schema_research_table_columns_match_models(
    release_upgrade_sql: str, table: Table,
) -> None:
    declaration = re.search(
        rf"^CREATE TABLE public\.{re.escape(table.name)} \(\n(.*?)^\);",
        release_upgrade_sql,
        re.MULTILINE | re.DOTALL,
    )
    assert declaration is not None, table.name
    columns = set(re.findall(r"^    ([a-z][a-z_0-9]*) ", declaration[1], re.MULTILINE))
    assert columns == set(table.columns.keys())
