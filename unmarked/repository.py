from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import JSON, bindparam, delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from unmarked.admin_auth import require_owner
from unmarked.config import Config
from unmarked.errors import Code, Failure
from unmarked.models import (
    Alias,
    Audit,
    Broadcast,
    Cache,
    History,
    Job,
    Platform,
    Setting,
    User,
    UserSetting,
)
from unmarked.urls import Link, Mode
from unmarked.urls import digest as digest

ACTIVE = ("queued", "running", "waiting")
TERMINAL = ("success", "failed", "cancelled")

TOUCH_ACCOUNT = text("""
WITH account AS (
    INSERT INTO users (id, username) VALUES (:id, :username)
    ON CONFLICT (id) DO UPDATE SET username = EXCLUDED.username, active_at = now()
    WHERE users.username IS DISTINCT FROM EXCLUDED.username
       OR users.active_at < now() - interval '30 seconds'
    RETURNING id
), preference AS (
    INSERT INTO user_settings (user_id, language, manual)
    SELECT :id, :language, false FROM (SELECT count(*) FROM account) AS ready
    ON CONFLICT (user_id) DO UPDATE SET language = EXCLUDED.language
    WHERE NOT user_settings.manual AND user_settings.language IS DISTINCT FROM EXCLUDED.language
    RETURNING language
)
SELECT coalesce((SELECT language FROM preference),
                (SELECT language FROM user_settings WHERE user_id = :id), :language)
""")

FINISH_CACHED = text("""
WITH finished AS (
    UPDATE download_jobs
    SET state = 'success', lease_owner = NULL, lease_until = NULL, finished_at = now(),
        url = '', metadata_json = 'null', delivered = :delivered
    WHERE id = :id AND state = 'running' AND lease_owner = :owner
    RETURNING id, user_id, platform
), logged AS (
    INSERT INTO download_history (job_id, user_id, platform, outcome, cache_hit, diagnostics)
    SELECT id, user_id, platform, 'success', true, :diagnostics FROM finished
)
SELECT id FROM finished
""").bindparams(bindparam("delivered", type_=JSON), bindparam("diagnostics", type_=JSON))


VERIFIED_CACHE = text("""
SELECT a.media_id, least(a.expires_at, a.verified_until), c.files
FROM media_aliases a
JOIN media_cache c ON c.key = encode(sha256(:prefix || convert_to(a.media_id, 'UTF8') || :suffix), 'hex')
WHERE a.key = :source AND a.expires_at > now() AND a.verified_until > now() AND c.expires_at > now()
""")


def queue_paused():
    return select(Setting.name).where(Setting.name == "queue_pause").exists()


def now() -> datetime:
    return datetime.now(UTC)


class Repository:
    def __init__(self, config: Config):
        self.config = config
        self.engine = create_async_engine(
            config.database_url,
            pool_pre_ping=True,
            pool_timeout=4,
            connect_args={"timeout": 5, "command_timeout": 12, "server_settings": {"lock_timeout": "5000"}},
            pool_size=config.database_pool_size,
            max_overflow=config.database_pool_overflow,
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def touch(self, user_id: int, username: str | None, language: str) -> str:
        async with self.sessions.begin() as db:
            return (
                await db.scalar(TOUCH_ACCOUNT, {"id": user_id, "username": username, "language": language})
            ) or language

    async def set_language(self, user_id: int, language: str) -> None:
        async with self.sessions.begin() as db:
            item = await db.get_one(UserSetting, user_id)
            item.language = language
            item.manual = True

    async def language(self, user_id: int) -> str:
        async with self.sessions() as db:
            return (
                await db.scalar(select(UserSetting.language).where(UserSetting.user_id == user_id))
            ) or "ru"

    async def get_setting(self, name: str, db: AsyncSession | None = None):
        if db is None:
            async with self.sessions() as session:
                return await self.get_setting(name, session)
        setting = await db.get(Setting, name)
        return setting.value if setting else getattr(self.config, name, False)

    async def allowed(self, db: AsyncSession, user: User, platform: str) -> None:
        if user.banned:
            raise Failure(Code.BANNED)
        if await self.get_setting("maintenance", db):
            raise Failure(Code.MAINTENANCE)
        entry = await db.get(Platform, platform)
        if entry and not entry.enabled:
            raise Failure(Code.DISABLED)

    def download_access(self, user_id: int, platform: str):
        maintenance = select(Setting.value).where(Setting.name == "maintenance")
        enabled = select(Platform.enabled).where(Platform.name == platform)
        return (
            select(
                User,
                UserSetting.language,
                maintenance.scalar_subquery(),
                enabled.scalar_subquery(),
            )
            .outerjoin(UserSetting, UserSetting.user_id == User.id)
            .where(User.id == user_id)
        )

    def check_download_access(self, user: User, maintenance, enabled) -> None:
        if user.banned:
            raise Failure(Code.BANNED)
        if maintenance:
            raise Failure(Code.MAINTENANCE)
        if enabled is False:
            raise Failure(Code.DISABLED)

    async def worker_access(self, user_id: int, platform: str) -> tuple[str, Code | None]:
        async with self.sessions() as db:
            user, lang, _, enabled = (await db.execute(self.download_access(user_id, platform))).one()
        try:
            self.check_download_access(user, None, enabled)
        except Failure as exc:
            return lang or "ru", exc.code
        return lang or "ru", None

    async def submit(
        self,
        user_id: int,
        link: Link,
        status_message: int | None,
        output: str | None = None,
        *,
        job_id: str | None = None,
        presentation: dict[str, str | bool | float] | None = None,
        audit: Audit | None = None,
    ) -> Job:
        if audit is not None:
            require_owner(self.config, audit.admin_id)
        async with self.sessions.begin() as db:
            user, _, maintenance, enabled = (
                await db.execute(self.download_access(user_id, link.platform).with_for_update(of=User))
            ).one()
            self.check_download_access(user, maintenance, enabled)
            if audit is not None and job_id and await db.scalar(select(Job.id).where(Job.id == job_id)):
                raise Failure(Code.EXPIRED)
            output = output or ("inspect" if link.mode == Mode.FORMATS else link.mode.value)
            duplicate = await db.scalar(
                select(Job.id)
                .where(
                    Job.user_id == user_id,
                    Job.url == link.url,
                    Job.state.in_(ACTIVE),
                    or_(Job.output == output, (Job.output != "mp3") & (output == "inspect")),
                )
                .limit(1)
            )
            if duplicate:
                raise Failure(Code.DUPE)
            queued = now()
            job = Job(
                id=job_id or uuid4().hex,
                user_id=user_id,
                url=link.url,
                platform=link.platform,
                output=output,
                state="queued",
                status_message=status_message,
                metadata_json=presentation,
                available_at=queued,
                queued_at=queued,
                deadline_at=queued + timedelta(seconds=self.config.job_timeout),
            )
            db.add(job)
            if audit is not None:
                db.add(audit)
            return job

    async def job(self, job_id: str, user_id: int | None = None) -> Job:
        async with self.sessions() as db:
            job = await db.get(Job, job_id)
            if not job or user_id is not None and job.user_id != user_id:
                raise Failure(Code.EXPIRED)
            return job

    async def retarget(self, job_id: str, owner: str, link: Link, output: str) -> Job:
        async with self.sessions.begin() as db:
            job = await self.owned(db, job_id, owner)
            if job.cancel_requested:
                raise Failure(Code.CANCELLED)
            job.url, job.platform, job.output = link.url, link.platform, output
            return job

    async def choose(
        self, job_id: str, user_id: int, output: str, message_id: int, *, caption: bool = False
    ) -> Job:
        async with self.sessions.begin() as db:
            job = await db.get(Job, job_id, with_for_update=True)
            if not job or job.user_id != user_id or job.state != "waiting" or job.available_at <= now():
                raise Failure(Code.EXPIRED)
            choices = (job.metadata_json or {}).get("choices", [])
            if output not in {choice["key"] for choice in choices}:
                raise Failure(Code.FORMAT)
            user = await db.get_one(User, user_id)
            await self.allowed(db, user, job.platform)
            job.output = output
            job.status_message = message_id
            job.metadata_json = {
                **(job.metadata_json or {}),
                "caption": caption,
                "received_at": now().timestamp(),
            }
            job.state = "queued"
            job.available_at = now()
            job.queued_at = job.available_at
            job.deadline_at = job.available_at + timedelta(seconds=self.config.job_timeout)
            job.attempt = 0
            return job

    def claim_statement(self, job_id: str, owner: str):
        current = now()
        return (
            update(Job)
            .where(
                Job.id == job_id,
                or_(
                    (Job.state == "queued") & (Job.available_at <= current) & ~queue_paused(),
                    (Job.state == "running") & or_(Job.lease_until.is_(None), Job.lease_until <= current),
                ),
            )
            .values(
                state="running",
                attempt=Job.attempt + 1,
                lease_owner=owner,
                lease_until=current + timedelta(seconds=self.config.lease_seconds),
                deadline_at=func.coalesce(
                    Job.deadline_at, current + timedelta(seconds=self.config.job_timeout)
                ),
            )
        )

    async def claim(self, job_id: str, owner: str) -> Job | None:
        async with self.sessions.begin() as db:
            return await db.scalar(self.claim_statement(job_id, owner).returning(Job))

    async def claim_for_delivery(self, job_id: str, owner: str) -> tuple[Job, str, Code | None] | None:
        language = select(UserSetting.language).where(UserSetting.user_id == Job.user_id).correlate(Job)
        banned = select(User.banned).where(User.id == Job.user_id).correlate(Job)
        enabled = select(Platform.enabled).where(Platform.name == Job.platform).correlate(Job)
        async with self.sessions.begin() as db:
            row = (
                await db.execute(
                    self.claim_statement(job_id, owner).returning(
                        Job, language.scalar_subquery(), banned.scalar_subquery(), enabled.scalar_subquery()
                    )
                )
            ).one_or_none()
        if row is None:
            return None
        job, lang, blocked, available = row
        denial = Code.BANNED if blocked else Code.DISABLED if available is False else None
        return job, lang or "ru", denial

    async def attach_status(self, job_id: str, message_id: int, *, owner: str | None = None) -> bool:
        condition = (
            (Job.state == "running") & (Job.lease_owner == owner) & Job.cancel_requested.is_(False)
            if owner is not None
            else (Job.state == "failed")
        )
        async with self.sessions.begin() as db:
            return bool(
                await db.scalar(
                    update(Job)
                    .where(Job.id == job_id, Job.status_message.is_(None), condition)
                    .values(status_message=message_id)
                    .returning(Job.id)
                )
            )

    async def owned(self, db: AsyncSession, job_id: str, owner: str) -> Job:
        job = await db.get(Job, job_id, with_for_update=True)
        if not job or job.lease_owner != owner or job.state != "running":
            raise Failure(Code.SERVICE)
        return job

    async def heartbeat(self, job_id: str, owner: str) -> bool:
        async with self.sessions.begin() as db:
            return bool(
                await db.scalar(
                    update(Job)
                    .where(
                        Job.id == job_id,
                        Job.state == "running",
                        Job.lease_owner == owner,
                        Job.cancel_requested.is_(False),
                    )
                    .values(lease_until=now() + timedelta(seconds=self.config.lease_seconds))
                    .returning(Job.id)
                )
            )

    async def active_jobs(self) -> dict[str, float]:
        async with self.sessions() as db:
            rows = await db.execute(
                select(Job.id, Job.available_at)
                .where(
                    or_(
                        (Job.state == "queued") & (Job.available_at <= now()) & ~queue_paused(),
                        (Job.state == "running") & or_(Job.lease_until.is_(None), Job.lease_until <= now()),
                    )
                )
                .order_by(Job.available_at)
                .limit(256)
            )
            return {row.id: row.available_at.timestamp() for row in rows}

    async def expire_queued_jobs(self) -> list[tuple[Job, str]]:
        async with self.sessions.begin() as db:
            rows = await db.execute(
                select(Job, UserSetting.language)
                .outerjoin(UserSetting, UserSetting.user_id == Job.user_id)
                .where(Job.state == "queued", Job.deadline_at <= now(), ~queue_paused())
                .order_by(Job.deadline_at)
                .limit(16)
                .with_for_update(of=Job, skip_locked=True)
            )
            expired = [(job, lang or "ru") for job, lang in rows]
            for job, _ in expired:
                await self._terminal(db, job, "failed", Code.TIMEOUT, diagnostics={"stage": "queue"})
            return expired

    async def wait_for_selection(
        self,
        job_id: str,
        owner: str,
        metadata: dict,
        message_id: int,
        *,
        verified_media: str | None = None,
    ) -> None:
        async with self.sessions.begin() as db:
            job = await self.owned(db, job_id, owner)
            if job.cancel_requested:
                raise Failure(Code.CANCELLED)
            if verified_media:
                await self._remember_media(db, job.url, verified_media)
            job.state = "waiting"
            job.menu_message = message_id
            job.metadata_json = metadata
            job.available_at = now() + timedelta(minutes=self.config.menu_minutes)
            job.lease_owner = job.lease_until = None

    async def media_checkpoint(self, job_id: str, owner: str, items: list[dict]) -> None:
        async with self.sessions.begin() as db:
            job = await self.owned(db, job_id, owner)
            job.delivered = items

    async def retry(
        self,
        job_id: str,
        owner: str,
        seconds: float,
        *,
        deferred: bool = False,
    ) -> datetime | None:
        async with self.sessions.begin() as db:
            job = await self.owned(db, job_id, owner)
            if job.cancel_requested:
                return None
            job.state = "queued"
            job.available_at = now() + timedelta(seconds=seconds)
            if job.deadline_at and job.available_at > job.deadline_at:
                job.available_at = job.deadline_at
            if deferred:
                job.attempt = max(0, job.attempt - 1)
            job.lease_owner = job.lease_until = None
            return job.available_at

    async def _terminal(
        self,
        db: AsyncSession,
        job: Job,
        state: str,
        error: Code | None,
        cached: bool = False,
        diagnostics: dict | None = None,
    ) -> None:
        job.state = state
        job.lease_owner = job.lease_until = None
        job.finished_at = now()
        job.url = ""
        job.metadata_json = None
        db.add(
            History(
                job_id=job.id,
                user_id=job.user_id,
                platform=job.platform,
                outcome=state,
                error=error.value if error else None,
                cache_hit=cached,
                diagnostics=diagnostics,
            )
        )

    async def finish(
        self,
        job_id: str,
        owner: str,
        error: Code | None = None,
        *,
        cached: bool = False,
        media_id: str | None = None,
        delivered: list[dict] | None = None,
        cache_key: str | None = None,
        diagnostics: dict | None = None,
    ) -> None:
        async with self.sessions.begin() as db:
            job = await self.owned(db, job_id, owner)
            if delivered is not None:
                job.delivered = delivered
            if cache_key and media_id and delivered:
                await self._store_cache(
                    db,
                    cache_key,
                    [{k: v for k, v in receipt.items() if k != "message_id"} for receipt in delivered],
                )
                await self._remember_media(db, job.url, media_id)
            if job.cancel_requested and error is not None:
                error = Code.CANCELLED
            state = "success" if error is None else "cancelled" if error == Code.CANCELLED else "failed"
            await self._terminal(db, job, state, error, cached, diagnostics)

    async def finish_cached(
        self, job_id: str, owner: str, delivered: list[dict], diagnostics: dict | None = None
    ) -> None:
        async with self.sessions.begin() as db:
            finished = await db.scalar(
                FINISH_CACHED,
                {"id": job_id, "owner": owner, "delivered": delivered, "diagnostics": diagnostics},
            )
            if finished is None:
                raise Failure(Code.SERVICE)

    async def cancel(self, user_id: int, job_id: str | None = None) -> list[Job]:
        async with self.sessions.begin() as db:
            stmt = select(Job).where(Job.user_id == user_id, Job.state.in_(ACTIVE)).order_by(Job.id)
            if job_id:
                stmt = stmt.where(Job.id == job_id)
            jobs = list(await db.scalars(stmt.with_for_update()))
            for job in jobs:
                if job.state == "running":
                    job.cancel_requested = True
                else:
                    await self._terminal(db, job, "cancelled", Code.CANCELLED)
            return jobs

    async def verified_media(self, source: str) -> tuple[str, datetime] | None:
        async with self.sessions() as db:
            row = await db.get(Alias, digest(source))
            if row and row.verified_until and min(row.expires_at, row.verified_until) > now():
                return row.media_id, min(row.expires_at, row.verified_until)
            return None

    async def known_media(self, source: str) -> str | None:
        verified = await self.verified_media(source)
        return verified[0] if verified else None

    async def remember_media(self, source: str, media_id: str) -> None:
        async with self.sessions.begin() as db:
            await self._remember_media(db, source, media_id)

    async def _remember_media(self, db: AsyncSession, source: str, media_id: str) -> None:
        current = now()
        values = {
            "media_id": media_id,
            "expires_at": current + timedelta(days=self.config.cache_days),
            "verified_until": current + timedelta(seconds=self.config.cache_access_seconds),
        }
        stmt = insert(Alias).values(key=digest(source), **values)
        await db.execute(stmt.on_conflict_do_update(index_elements=[Alias.key], set_=values))

    async def verified_cache(self, source: str, prefix: bytes, suffix: bytes):
        async with self.sessions() as db:
            return (
                await db.execute(
                    VERIFIED_CACHE, {"source": digest(source), "prefix": prefix, "suffix": suffix}
                )
            ).one_or_none()

    async def cache(self, key: str) -> list[dict] | None:
        async with self.sessions() as db:
            row = await db.get(Cache, key)
            if (
                row
                and row.expires_at > now()
                and row.files
                and all(
                    isinstance(item, dict)
                    and isinstance(item.get("id"), str)
                    and item["id"]
                    and item.get("kind") in ("photo", "video", "audio", "document")
                    and isinstance(item.get("size"), int)
                    and item["size"] > 0
                    for item in row.files
                )
            ):
                return row.files
            return None

    async def store_cache(self, key: str, files: list[dict]) -> None:
        async with self.sessions.begin() as db:
            await self._store_cache(db, key, files)

    async def _store_cache(self, db: AsyncSession, key: str, files: list[dict]) -> None:
        expires = now() + timedelta(days=self.config.cache_days)
        stmt = insert(Cache).values(key=key, files=files, expires_at=expires)
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=[Cache.key], set_={"files": files, "expires_at": expires}
            )
        )

    async def invalidate_cache(self, key: str, expected: list[dict] | None = None) -> None:
        async with self.sessions.begin() as db:
            row = await db.get(Cache, key, with_for_update=True)
            if row and (expected is None or row.files == expected):
                await db.delete(row)

    async def housekeeping(self) -> list[Job]:
        from unmarked.analytics import ARCHIVE, ARCHIVED_DAY, COMPACT

        async with self.sessions.begin() as db:
            expired = list(
                await db.scalars(
                    select(Job)
                    .where(Job.state == "waiting", Job.available_at <= now())
                    .limit(100)
                    .with_for_update(skip_locked=True)
                )
            )
            for job in expired:
                await self._terminal(db, job, "cancelled", Code.EXPIRED)
            threshold = now() - timedelta(days=self.config.retention_days)
            await db.execute(ARCHIVE, {"threshold": threshold})
            await db.execute(
                COMPACT, {"threshold": now().date() - timedelta(days=400), "archived_day": ARCHIVED_DAY}
            )
            for table in (Audit, Broadcast):
                stmt = delete(table).where(table.created_at < threshold)
                if table is Broadcast:
                    stmt = stmt.where(Broadcast.state.in_(("done", "draft")))
                await db.execute(stmt)
            await db.execute(delete(Cache).where(Cache.expires_at <= now()))
            await db.execute(delete(Alias).where(Alias.expires_at <= now()))
            return expired
