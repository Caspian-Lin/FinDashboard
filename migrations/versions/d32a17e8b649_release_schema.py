"""FinDashboard 的首发 PostgreSQL 结构。"""

from pathlib import Path

from alembic import op

revision = "d32a17e8b649"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    ddl = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    op.execute(ddl.strip().removesuffix(";"))


def downgrade() -> None:
    raise RuntimeError("首发建库基线无法降级。请保留现有数据库并按需创建独立数据库。")
