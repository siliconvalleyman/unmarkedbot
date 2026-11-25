from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

TIMESTAMP = DateTime(timezone=True)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    username: Mapped[str | None] = mapped_column(String(32), index=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now(), index=True)
    active_at: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now(), index=True)
    banned: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    credits: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    granted_until: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    __table_args__ = (CheckConstraint("credits >= 0"),)


class UserSetting(Base):
    __tablename__ = "user_settings"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    language: Mapped[str] = mapped_column(String(2))
    manual: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class Usage(Base):
    __tablename__ = "usage_limits"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True, index=True)
    used: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    __table_args__ = (CheckConstraint("used >= 0"),)


class Job(Base):
    __tablename__ = "download_jobs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(Text)
    platform: Mapped[str] = mapped_column(String(24))
    output: Mapped[str] = mapped_column(String(12))
    state: Mapped[str] = mapped_column(String(16))
    premium: Mapped[bool] = mapped_column(Boolean)
    limit: Mapped[int] = mapped_column(BigInteger)
    status_message: Mapped[int | None] = mapped_column(BigInteger)
    menu_message: Mapped[int | None] = mapped_column(BigInteger)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    delivered: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    reserved_day: Mapped[date | None] = mapped_column(Date)
    reserved_credit: Mapped[bool] = mapped_column(Boolean, default=False)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    lease_owner: Mapped[str | None] = mapped_column(String(32))
    lease_until: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    available_at: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now())
    deadline_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    queued_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, index=True)
    __table_args__ = (
        Index("ix_jobs_dispatch", "state", "available_at"),
        Index("ix_jobs_lease", "state", "lease_until"),
        Index("ix_jobs_deadline", "state", "deadline_at"),
        Index("ix_jobs_duplicate", "user_id", "state"),
    )


class History(Base):
    __tablename__ = "download_history"
    job_id: Mapped[str] = mapped_column(ForeignKey("download_jobs.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    platform: Mapped[str] = mapped_column(String(24), index=True)
    outcome: Mapped[str] = mapped_column(String(16))
    error: Mapped[str | None] = mapped_column(String(24))
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now(), index=True)


class Cache(Base):
    __tablename__ = "media_cache"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    files: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMP, index=True)


class Alias(Base):
    __tablename__ = "media_aliases"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    media_id: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMP, index=True)
    verified_until: Mapped[datetime | None] = mapped_column(TIMESTAMP)


class Invoice(Base):
    __tablename__ = "invoices"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    approved_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    checkout_id: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now(), index=True)
    __table_args__ = (CheckConstraint("amount BETWEEN 1 AND 10000"),)


class Subscription(Base):
    __tablename__ = "subscriptions"
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    initial_charge: Mapped[str] = mapped_column(String(255), unique=True)
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMP, index=True)
    auto_renew: Mapped[bool] = mapped_column(Boolean, default=True)


class Payment(Base):
    __tablename__ = "payments"
    charge_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.id"), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMP)
    recurring: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now(), index=True)
    refunded_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    __table_args__ = (CheckConstraint("amount BETWEEN 1 AND 10000"),)


class Referral(Base):
    __tablename__ = "referrals"
    invited_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    inviter_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    successes: Mapped[int] = mapped_column(Integer, default=0)
    rewarded_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now())
    __table_args__ = (CheckConstraint("invited_id <> inviter_id"),)


class ReferralMedia(Base):
    __tablename__ = "referral_media"
    invited_id: Mapped[int] = mapped_column(
        ForeignKey("referrals.invited_id", ondelete="CASCADE"), primary_key=True
    )
    media_id: Mapped[str] = mapped_column(String(64), primary_key=True)


class Advertisement(Base):
    __tablename__ = "advertisements"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    language: Mapped[str] = mapped_column(String(2), unique=True)
    text: Mapped[str] = mapped_column(String(350))


class Platform(Base):
    __tablename__ = "platform_configuration"
    name: Mapped[str] = mapped_column(String(24), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean)


class Setting(Base):
    __tablename__ = "application_settings"
    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)


class Audit(Base):
    __tablename__ = "admin_audit_logs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    admin_id: Mapped[int] = mapped_column(BigInteger, index=True)
    action: Mapped[str] = mapped_column(String(32))
    target: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now(), index=True)


class Broadcast(Base):
    __tablename__ = "broadcasts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    admin_id: Mapped[int] = mapped_column(BigInteger)
    message: Mapped[str] = mapped_column(String(4096))
    state: Mapped[str] = mapped_column(String(16), index=True)
    cursor: Mapped[int] = mapped_column(BigInteger, default=0)
    last_user: Mapped[int] = mapped_column(BigInteger, default=0)
    delivered: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    lease_owner: Mapped[str | None] = mapped_column(String(32))
    lease_until: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, server_default=func.now(), index=True)
    __table_args__ = (UniqueConstraint("id", "admin_id"),)
