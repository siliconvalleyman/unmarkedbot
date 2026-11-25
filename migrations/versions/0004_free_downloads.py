"""Retire paid access and keep download jobs, settings and media cache."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    # Telegram renewals live outside PostgreSQL. Retain the records until renewals
    # are disabled in Telegram and reconciled here.
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM subscriptions WHERE auto_renew) THEN
                RAISE EXCEPTION 'Disable and reconcile active Telegram renewals before migration 0004.';
            END IF;
        END $$
    """)
    op.execute(
        "DELETE FROM application_settings WHERE name IN ('free_daily', 'premium_daily', 'premium_stars')"
    )
    for table in (
        "subscriptions",
        "payments",
        "invoices",
        "referral_media",
        "referrals",
        "usage_limits",
        "advertisements",
    ):
        op.drop_table(table)
    for name in ("premium", "limit", "reserved_day", "reserved_credit"):
        op.drop_column("download_jobs", name)
    op.drop_column("users", "granted_until")
    op.drop_column("users", "credits")


def downgrade():
    # Restore the legacy schema with defaults. Retired account and billing data
    # can only be recovered from the pre-migration backup.
    op.add_column("users", sa.Column("credits", sa.Integer(), nullable=False, server_default="0"))
    op.create_check_constraint(None, "users", "credits >= 0")
    op.add_column("users", sa.Column("granted_until", sa.DateTime(timezone=True)))
    op.add_column(
        "download_jobs", sa.Column("premium", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column(
        "download_jobs", sa.Column("limit", sa.BigInteger(), nullable=False, server_default="25000000")
    )
    op.add_column("download_jobs", sa.Column("reserved_day", sa.Date()))
    op.add_column(
        "download_jobs", sa.Column("reserved_credit", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    for name in ("premium", "limit", "reserved_credit"):
        op.alter_column("download_jobs", name, server_default=None)
    op.create_table(
        "advertisements",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("language", sa.String(length=2), nullable=False),
        sa.Column("text", sa.String(length=350), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("language"),
    )
    op.create_table(
        "invoices",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("checkout_id", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("amount BETWEEN 1 AND 10000"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_invoices_created_at"), "invoices", ["created_at"], unique=False)
    op.create_index(op.f("ix_invoices_user_id"), "invoices", ["user_id"], unique=False)
    op.create_table(
        "referrals",
        sa.Column("invited_id", sa.BigInteger(), nullable=False),
        sa.Column("inviter_id", sa.BigInteger(), nullable=False),
        sa.Column("successes", sa.Integer(), nullable=False),
        sa.Column("rewarded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("invited_id <> inviter_id"),
        sa.ForeignKeyConstraint(["invited_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["inviter_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("invited_id"),
    )
    op.create_index(op.f("ix_referrals_inviter_id"), "referrals", ["inviter_id"], unique=False)
    op.create_table(
        "usage_limits",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("used", sa.Integer(), server_default="0", nullable=False),
        sa.CheckConstraint("used >= 0"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "day"),
    )
    op.create_index(op.f("ix_usage_limits_day"), "usage_limits", ["day"], unique=False)
    op.create_table(
        "payments",
        sa.Column("charge_id", sa.String(length=255), nullable=False),
        sa.Column("invoice_id", sa.String(length=32), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recurring", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("refunded_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("amount BETWEEN 1 AND 10000"),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
        ),
        sa.PrimaryKeyConstraint("charge_id"),
    )
    op.create_index(op.f("ix_payments_created_at"), "payments", ["created_at"], unique=False)
    op.create_index(op.f("ix_payments_invoice_id"), "payments", ["invoice_id"], unique=False)
    op.create_table(
        "referral_media",
        sa.Column("invited_id", sa.BigInteger(), nullable=False),
        sa.Column("media_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["invited_id"], ["referrals.invited_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("invited_id", "media_id"),
    )
    op.create_table(
        "subscriptions",
        sa.Column("invoice_id", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("initial_charge", sa.String(length=255), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("auto_renew", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("invoice_id"),
        sa.UniqueConstraint("initial_charge"),
    )
    op.create_index(op.f("ix_subscriptions_expires_at"), "subscriptions", ["expires_at"], unique=False)
    op.create_index(op.f("ix_subscriptions_user_id"), "subscriptions", ["user_id"], unique=False)
