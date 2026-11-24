"""Record the expiry of successful anonymous source checks."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("media_aliases", sa.Column("verified_until", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("media_aliases", "verified_until")
