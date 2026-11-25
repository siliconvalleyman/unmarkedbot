"""Store sanitized download diagnostics and compact historical aggregates."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("download_history", sa.Column("diagnostics", sa.JSON()))
    op.create_index("ix_history_platform_created", "download_history", ["platform", "created_at"])
    op.create_table(
        "download_daily",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("platform", sa.String(24), primary_key=True),
        sa.Column("outcome", sa.String(16), primary_key=True),
        sa.Column("error", sa.String(24), primary_key=True),
        sa.Column("media", sa.String(24), primary_key=True),
        sa.Column("cached", sa.Boolean(), primary_key=True),
        sa.Column("requests", sa.BigInteger(), nullable=False),
        sa.Column("duration_sum", sa.Float(), nullable=False),
        sa.Column("duration_count", sa.BigInteger(), nullable=False),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("download_daily")
    op.drop_index("ix_history_platform_created", table_name="download_history")
    op.drop_column("download_history", "diagnostics")
