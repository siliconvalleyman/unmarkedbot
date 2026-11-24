from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from unmarked.config import Config
from unmarked.errors import Code, Failure
from unmarked.models import (
    Advertisement,
    Alias,
    Audit,
    Broadcast,
    Cache,
    History,
    Job,
    Platform,
    Referral,
    ReferralMedia,
    Setting,
    Subscription,
    Usage,
    User,
    UserSetting,
)
from unmarked.urls import Link, Mode

ACTIVE = ("queued", "running", "waiting")
TERMINAL = ("success", "failed", "cancelled")


def now() -> datetime:
    return datetime.now(UTC)


def digest(*parts: str) -> str:
    return sha256("\x00".join(parts).encode()).hexdigest()


class Repository:
    def __init__(self, config: Config):
        self.config = config
        self.engine = create_async_engine(config.database_url, pool_pre_ping=True)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def touch(self, user_id: int, username: str | None, language: str, inviter: int | None) -> str:
        async with self.sessions.begin() as db:
            stmt = insert(User).values(id=user_id, username=username)
            created = await db.scalar(stmt.on_conflict_do_nothing().returning(User.id))
            if created is None:
                await db.execute(
                    stmt.on_conflict_do_update(
                        index_elements=[User.id], set_={"username": username, "active_at": now()}
                    )
                )
            elif (
                inviter and inviter != user_id and (owner := await db.get(User, inviter)) and not owner.banned
            ):
                db.add(Referral(invited_id=user_id, inviter_id=inviter))
            lang = insert(UserSetting).values(user_id=user_id, language=language, manual=False)
            await db.execute(
                lang.on_conflict_do_update(
                    index_elements=[UserSetting.user_id],
                    set_={"language": language},
                    where=UserSetting.manual.is_(False),
                )
            )
            return (
                await db.scalar(select(UserSetting.language).where(UserSetting.user_id == user_id))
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

    async def entitlement(self, db: AsyncSession, user: User) -> datetime | None:
        paid = await db.scalar(
            select(func.max(Subscription.expires_at)).where(Subscription.user_id == user.id)
        )
        return max((item for item in (paid, user.granted_until) if item and item > now()), default=None)

    async def profile(self, user_id: int):
        async with self.sessions() as db:
            user = await db.get_one(User, user_id)
            premium = await self.entitlement(db, user)
            usage = await db.get(Usage, (user_id, now().date()))
            limit = int(await self.get_setting("premium_daily" if premium else "free_daily", db))
            return premium, usage.used if usage else 0, limit, user.credits

    async def referral_stats(self, user_id: int) -> tuple[int, int]:
        async with self.sessions() as db:
            total, paid = (
                await db.execute(
                    select(
                        func.count(),
                        func.count(Referral.rewarded_at),
                    ).where(Referral.inviter_id == user_id)
                )
            ).one()
            return int(total), int(paid)

    async def allowed(self, db: AsyncSession, user: User, platform: str) -> None:
        if user.banned:
            raise Failure(Code.BANNED)
        if await self.get_setting("maintenance", db) and user.id not in self.config.admins:
            raise Failure(Code.MAINTENANCE)
        entry = await db.get(Platform, platform)
        if entry and not entry.enabled:
            raise Failure(Code.DISABLED)

    async def submit(
        self, user_id: int, link: Link, status_message: int | None, output: str | None = None
    ) -> Job:
        async with self.sessions.begin() as db:
            user = await db.get_one(User, user_id, with_for_update=True)
            await self.allowed(db, user, link.platform)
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
            premium = bool(await self.entitlement(db, user))
            day = now().date()
            usage = await db.get(Usage, (user_id, day), with_for_update=True)
            if usage is None:
                usage = Usage(user_id=user_id, day=day, used=0)
                db.add(usage)
            daily = int(await self.get_setting("premium_daily" if premium else "free_daily", db))
            credit = usage.used >= daily
            if credit:
                if not user.credits:
                    raise Failure(Code.LIMIT)
                user.credits -= 1
            else:
                usage.used += 1
            job = Job(
                id=uuid4().hex,
                user_id=user_id,
                url=link.url,
                platform=link.platform,
                output=output,
                state="queued",
                premium=premium,
                limit=self.config.file_bytes(premium),
                status_message=status_message,
                reserved_day=day,
                reserved_credit=credit,
            )
            db.add(job)
            return job

    async def job(self, job_id: str, user_id: int | None = None) -> Job:
        async with self.sessions() as db:
            job = await db.get(Job, job_id)
            if not job or user_id is not None and job.user_id != user_id:
                raise Failure(Code.EXPIRED)
            return job

    async def choose(self, job_id: str, user_id: int, output: str, message_id: int) -> Job:
        async with self.sessions.begin() as db:
            job = await db.get(Job, job_id, with_for_update=True)
            if not job or job.user_id != user_id or job.state != "waiting" or job.available_at <= now():
                raise Failure(Code.EXPIRED)
            choices = (job.metadata_json or {}).get("choices", [])
            if output not in {choice["key"] for choice in choices}:
                raise Failure(Code.FORMAT)
            user = await db.get_one(User, user_id)
            await self.allowed(db, user, job.platform)
            premium = bool(await self.entitlement(db, user))
            job.limit = min(job.limit, self.config.file_bytes(premium))
            job.premium = premium
            if any(choice["key"] == output and (choice["size"] or 0) > job.limit for choice in choices):
                raise Failure(Code.SIZE)
            job.output = output
            job.status_message = message_id
            job.state = "queued"
            job.available_at = now()
            job.attempt = 0
            return job

    async def claim(self, job_id: str, owner: str) -> Job | None:
        async with self.sessions.begin() as db:
            job = await db.get(Job, job_id, with_for_update=True)
            if not job or job.state not in ("queued", "running"):
                return None
            if job.state == "queued" and job.available_at > now():
                return None
            if job.state == "running" and job.lease_until and job.lease_until > now():
                return None
            job.state = "running"
            job.attempt += 1
            job.lease_owner = owner
            job.lease_until = now() + timedelta(seconds=self.config.lease_seconds)
            return job

    async def owned(self, db: AsyncSession, job_id: str, owner: str) -> Job:
        job = await db.get(Job, job_id, with_for_update=True)
        if not job or job.lease_owner != owner or job.state != "running":
            raise Failure(Code.SERVICE)
        return job

    async def heartbeat(self, job_id: str, owner: str) -> bool:
        async with self.sessions.begin() as db:
            job = await self.owned(db, job_id, owner)
            if job.cancel_requested:
                return False
            job.lease_until = now() + timedelta(seconds=self.config.lease_seconds)
            return True

    async def active_jobs(self) -> list[tuple[str, bool]]:
        async with self.sessions() as db:
            rows = await db.execute(
                select(Job.id, Job.premium)
                .where(
                    or_(
                        (Job.state == "queued") & (Job.available_at <= now()),
                        (Job.state == "running") & (Job.lease_until <= now()),
                    )
                )
                .order_by(Job.available_at)
                .limit(256)
            )
            return [(row.id, row.premium) for row in rows]

    async def wait_for_selection(self, job_id: str, owner: str, metadata: dict, message_id: int) -> None:
        async with self.sessions.begin() as db:
            job = await self.owned(db, job_id, owner)
            if job.cancel_requested:
                raise Failure(Code.CANCELLED)
            job.state = "waiting"
            job.menu_message = message_id
            job.metadata_json = metadata
            job.available_at = now() + timedelta(minutes=self.config.menu_minutes)
            job.lease_owner = job.lease_until = None

    async def media_checkpoint(self, job_id: str, owner: str, items: list[dict]) -> None:
        async with self.sessions.begin() as db:
            job = await self.owned(db, job_id, owner)
            job.delivered = items

    async def retry(self, job_id: str, owner: str, seconds: int) -> bool:
        async with self.sessions.begin() as db:
            job = await self.owned(db, job_id, owner)
            if job.cancel_requested:
                return False
            job.state = "queued"
            job.available_at = now() + timedelta(seconds=seconds)
            job.lease_owner = job.lease_until = None
            return True

    async def _release(self, db: AsyncSession, job: Job) -> None:
        if job.reserved_day is None:
            return
        if job.reserved_credit:
            user = await db.get_one(User, job.user_id, with_for_update=True)
            user.credits += 1
        else:
            usage = await db.get(Usage, (job.user_id, job.reserved_day), with_for_update=True)
            if usage:
                usage.used = max(0, usage.used - 1)
        job.reserved_day = None

    async def _terminal(
        self,
        db: AsyncSession,
        job: Job,
        state: str,
        error: Code | None,
        cached: bool = False,
    ) -> None:
        job.state = state
        job.lease_owner = job.lease_until = None
        job.finished_at = now()
        job.url = ""
        job.metadata_json = None
        if state != "success" and not job.delivered:
            await self._release(db, job)
        db.add(
            History(
                job_id=job.id,
                user_id=job.user_id,
                platform=job.platform,
                outcome=state,
                error=error.value if error else None,
                cache_hit=cached,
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
    ) -> None:
        async with self.sessions.begin() as db:
            job = await self.owned(db, job_id, owner)
            if job.cancel_requested and error is not None:
                error = Code.CANCELLED
            state = "success" if error is None else "cancelled" if error == Code.CANCELLED else "failed"
            await self._terminal(db, job, state, error, cached)
            if error is None and media_id:
                await self._qualify(db, job.user_id, media_id)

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

    async def _qualify(self, db: AsyncSession, invited_id: int, media_id: str) -> None:
        referral = await db.get(Referral, invited_id, with_for_update=True)
        if not referral or referral.rewarded_at:
            return
        recent = await db.scalar(
            insert(ReferralMedia)
            .values(invited_id=invited_id, media_id=media_id)
            .on_conflict_do_nothing()
            .returning(ReferralMedia.media_id)
        )
        if recent is None:
            return
        referral.successes += 1
        if referral.successes >= self.config.referral_downloads:
            inviter = await db.get_one(User, referral.inviter_id, with_for_update=True)
            invited = await db.get_one(User, invited_id)
            if not inviter.banned and not invited.banned:
                inviter.credits += self.config.referral_credits
                referral.rewarded_at = now()

    async def known_media(self, source: str) -> str | None:
        async with self.sessions() as db:
            row = await db.get(Alias, digest(source))
            return row.media_id if row and row.expires_at > now() else None

    async def remember_media(self, source: str, media_id: str) -> None:
        async with self.sessions.begin() as db:
            expires = now() + timedelta(days=self.config.cache_days)
            stmt = insert(Alias).values(key=digest(source), media_id=media_id, expires_at=expires)
            await db.execute(
                stmt.on_conflict_do_update(
                    index_elements=[Alias.key], set_={"media_id": media_id, "expires_at": expires}
                )
            )

    async def cache(self, key: str, limit: int) -> list[dict] | None:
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
                    and 0 < item["size"] <= limit
                    for item in row.files
                )
            ):
                return row.files
            return None

    async def store_cache(self, key: str, files: list[dict]) -> None:
        async with self.sessions.begin() as db:
            expires = now() + timedelta(days=self.config.cache_days)
            stmt = insert(Cache).values(key=key, files=files, expires_at=expires)
            await db.execute(
                stmt.on_conflict_do_update(
                    index_elements=[Cache.key], set_={"files": files, "expires_at": expires}
                )
            )

    async def invalidate_cache(self, key: str) -> None:
        async with self.sessions.begin() as db:
            await db.execute(delete(Cache).where(Cache.key == key))

    async def advertisement(self, language: str) -> str | None:
        async with self.sessions() as db:
            for code in dict.fromkeys((language, "ru")):
                text = await db.scalar(select(Advertisement.text).where(Advertisement.language == code))
                if text:
                    return text
            return None

    async def housekeeping(self) -> list[Job]:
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
            await db.execute(delete(Job).where(Job.finished_at < threshold))
            await db.execute(
                delete(Usage)
                .where(Usage.day < date.today() - timedelta(days=7))
                .where(
                    ~select(Job.id)
                    .where(Job.user_id == Usage.user_id, Job.reserved_day == Usage.day, Job.state.in_(ACTIVE))
                    .exists()
                )
            )
            for table in (Audit, Broadcast):
                stmt = delete(table).where(table.created_at < threshold)
                if table is Broadcast:
                    stmt = stmt.where(Broadcast.state.in_(("done", "draft")))
                await db.execute(stmt)
            await db.execute(delete(Cache).where(Cache.expires_at <= now()))
            await db.execute(delete(Alias).where(Alias.expires_at <= now()))
            return expired
