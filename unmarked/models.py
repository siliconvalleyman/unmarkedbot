from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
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


class UserSetting(Base):
    __tablename__ = "user_settings"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    language: Mapped[str] = mapped_column(String(2))
    manual: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class Job(Base):
    __tablename__ = "download_jobs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(Text)
    platform: Mapped[str] = mapped_column(String(24))
    output: Mapped[str] = mapped_column(String(12))
    state: Mapped[str] = mapped_column(String(16))
    status_message: Mapped[int | None] = mapped_column(BigInteger)
    menu_message: Mapped[int | None] = mapped_column(BigInteger)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    delivered: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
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
    diagnostics: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    __table_args__ = (Index("ix_history_platform_created", "platform", "created_at"),)


class DownloadDaily(Base):
    __tablename__ = "download_daily"
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    platform: Mapped[str] = mapped_column(String(24), primary_key=True)
    outcome: Mapped[str] = mapped_column(String(16), primary_key=True)
    error: Mapped[str] = mapped_column(String(24), primary_key=True)
    media: Mapped[str] = mapped_column(String(24), primary_key=True)
    cached: Mapped[bool] = mapped_column(Boolean, primary_key=True)
    requests: Mapped[int] = mapped_column(BigInteger)
    duration_sum: Mapped[float] = mapped_column(Float)
    duration_count: Mapped[int] = mapped_column(BigInteger)
    last_at: Mapped[datetime] = mapped_column(TIMESTAMP)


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
