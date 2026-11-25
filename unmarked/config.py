from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MB = 1_000_000


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    bot_token: str = Field(default="", repr=False)
    bot_api_url: str = ""
    webhook_url: str = ""
    webhook_secret: str = Field(default="", repr=False, pattern=r"^[A-Za-z0-9_-]*$")
    webhook_port: int = Field(8080, ge=1, le=65535)
    database_url: str = Field(
        default="postgresql+asyncpg://unmarked:unmarked@127.0.0.1:5432/unmarked", repr=False
    )
    redis_url: str = Field(default="redis://127.0.0.1:6379/0", repr=False)
    admin_ids: str = ""
    support_contact: str = ""
    free_daily: int = Field(5, ge=0, le=10000)
    premium_daily: int = Field(50, ge=1, le=10000)
    free_file_mb: int = Field(25, ge=1, le=2000)
    premium_file_mb: int = Field(49, ge=1, le=2000)
    premium_stars: int = Field(150, ge=1, le=10000)
    referral_credits: int = Field(3, ge=0, le=10000)
    referral_downloads: int = Field(2, ge=1, le=10000)
    user_per_minute: int = Field(8, ge=1)
    platform_per_minute: int = Field(60, ge=1)
    max_links: int = Field(5, ge=1, le=20)
    max_attachments: int = Field(10, ge=1, le=30)
    worker_concurrency: int = Field(3, ge=1, le=32)
    delivery_concurrency: int = Field(16, ge=1, le=64)
    update_concurrency: int = Field(16, ge=1, le=64)
    max_queued_jobs: int = Field(4096, ge=1, le=100_000)
    database_pool_size: int = Field(8, ge=1, le=32)
    database_pool_overflow: int = Field(4, ge=0, le=32)
    processor_concurrency: int = Field(3, ge=1, le=32)
    fragment_concurrency: int = Field(3, ge=1, le=8)
    processor_bandwidth_mbps: int = Field(0, ge=0, le=10_000)
    cache_access_seconds: int = Field(300, ge=15, le=900)
    media_sends_per_second: int = Field(25, ge=1, le=1000)
    download_timeout: int = Field(360, ge=15, le=3600)
    inspection_timeout: int = Field(45, ge=10, le=180)
    media_tool_timeout: int = Field(150, ge=15, le=1800)
    telegram_timeout: int = Field(180, ge=10, le=1800)
    telegram_control_timeout: int = Field(8, ge=2, le=30)
    update_timeout: int = Field(30, ge=5, le=180)
    job_timeout: int = Field(600, ge=30, le=7200)
    max_attempts: int = Field(3, ge=1, le=10)
    menu_minutes: int = Field(20, ge=1)
    retention_days: int = Field(30, ge=1)
    cache_days: int = Field(30, ge=1)
    disk_reserve_mb: int = Field(512, ge=0)
    spool_budget_mb: int = Field(8192, ge=128)
    spool: Path = Path("spool")
    processor_url: str = "http://127.0.0.1:8090"
    processor_host: str = "127.0.0.1"
    processor_port: int = Field(8090, ge=1, le=65535)
    proxy_url: str = "http://127.0.0.1:3128"
    proxy_host: str = "127.0.0.1"
    proxy_port: int = Field(3128, ge=1, le=65535)
    generic_hosts: str = ""
    broadcast_per_second: int = Field(20, ge=1, le=25)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @model_validator(mode="after")
    def validate_configuration(self):
        if self.free_file_mb > self.premium_file_mb or self.free_daily > self.premium_daily:
            raise ValueError("FREE limits must be at or below PREMIUM limits")
        if self.webhook_url and (
            not self.webhook_url.startswith("https://") or len(self.webhook_secret) < 24
        ):
            raise ValueError("WEBHOOK_URL needs HTTPS and WEBHOOK_SECRET needs at least 24 characters")
        if any(not item.isdecimal() or int(item) < 1 for item in self.admin_ids.replace(",", " ").split()):
            raise ValueError("ADMIN_IDS must contain positive Telegram numeric user IDs")
        return self

    @property
    def admins(self) -> set[int]:
        return {int(item) for item in self.admin_ids.replace(",", " ").split()}

    @property
    def extra_hosts(self) -> tuple[str, ...]:
        return tuple(part.lower().strip() for part in self.generic_hosts.split(",") if part.strip())

    def file_bytes(self, premium: bool) -> int:
        limit = self.premium_file_mb if premium else self.free_file_mb
        return min(limit, 2000 if self.bot_api_url else 50) * MB

    @property
    def lease_seconds(self) -> int:
        return 90
