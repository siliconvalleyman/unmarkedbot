"""Keep queue and execution deadlines across retries and process restarts."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("download_jobs", sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("download_jobs", sa.Column("queued_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_jobs_deadline", "download_jobs", ["state", "deadline_at"])


def downgrade():
    op.drop_index("ix_jobs_deadline", table_name="download_jobs")
    op.drop_column("download_jobs", "queued_at")
    op.drop_column("download_jobs", "deadline_at")
