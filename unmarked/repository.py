from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import JSON, bindparam, case, delete, func, or_, select, text, update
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
    INSERT INTO download_history (job_id, user_id, platform, outcome, cache_hit)
    SELECT id, user_id, platform, 'success', true FROM finished
)
SELECT user_id, (SELECT rewarded_at IS NULL FROM referrals WHERE invited_id = user_id) AS needs_reward,
       (SELECT ads.text FROM advertisements AS ads WHERE ads.language IN (:language, 'ru') AND ads.text <> ''
        ORDER BY (ads.language = :language) DESC LIMIT 1) AS ad
FROM finished
""").bindparams(bindparam("delivered", type_=JSON))


def now() -> datetime:
    return datetime.now(UTC)


def digest(*parts: str) -> str:
    return sha256("\x00".join(parts).encode()).hexdigest()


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

    async def touch(self, user_id: int, username: str | None, language: str, inviter: int | None) -> str:
        async with self.sessions.begin() as db:
            if inviter is None or inviter == user_id:
                return (
                    await db.scalar(
                        TOUCH_ACCOUNT, {"id": user_id, "username": username, "language": language}
                    )
                    or language
                )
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

    def download_access(self, user_id: int, platform: str):
        paid = (
            select(func.max(Subscription.expires_at)).where(Subscription.user_id == User.id).correlate(User)
        )
        maintenance = select(Setting.value).where(Setting.name == "maintenance")
        enabled = select(Platform.enabled).where(Platform.name == platform)
        active = func.greatest(User.granted_until, paid.scalar_subquery()) > func.now()
        daily = select(Setting.value).where(
            Setting.name == case((active, "premium_daily"), else_="free_daily")
        )
        return (
            select(
                User,
                UserSetting.language,
                active,
                maintenance.scalar_subquery(),
                enabled.scalar_subquery(),
                daily.correlate(User).scalar_subquery(),
            )
            .outerjoin(UserSetting, UserSetting.user_id == User.id)
            .where(User.id == user_id)
        )

    def check_download_access(self, user: User, maintenance, enabled) -> None:
        if user.banned:
            raise Failure(Code.BANNED)
        if maintenance and user.id not in self.config.admins:
            raise Failure(Code.MAINTENANCE)
        if enabled is False:
            raise Failure(Code.DISABLED)

    async def worker_access(self, user_id: int, platform: str) -> tuple[str, bool, Code | None]:
        async with self.sessions() as db:
            user, lang, premium, maintenance, enabled, _ = (
                await db.execute(self.download_access(user_id, platform))
            ).one()
        try:
            self.check_download_access(user, maintenance, enabled)
        except Failure as exc:
            return lang or "ru", bool(premium), exc.code
        return lang or "ru", bool(premium), None

    async def submit(
        self,
        user_id: int,
        link: Link,
        status_message: int | None,
        output: str | None = None,
        *,
        job_id: str | None = None,
        presentation: dict[str, str | bool] | None = None,
    ) -> Job:
        async with self.sessions.begin() as db:
            user, _, premium, maintenance, enabled, configured_daily = (
                await db.execute(self.download_access(user_id, link.platform).with_for_update(of=User))
            ).one()
            self.check_download_access(user, maintenance, enabled)
            premium = bool(premium)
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
            day = now().date()
            default_daily = self.config.premium_daily if premium else self.config.free_daily
            daily = int(configured_daily) if configured_daily is not None else default_daily
            debit = None
            if daily > 0:
                usage = insert(Usage).values(user_id=user_id, day=day, used=1)
                debit = await db.scalar(
                    usage.on_conflict_do_update(
                        index_elements=[Usage.user_id, Usage.day],
                        set_={"used": Usage.used + 1},
                        where=Usage.used < daily,
                    ).returning(Usage.used)
                )
            credit = debit is None
            if credit:
                if not user.credits:
                    raise Failure(Code.LIMIT)
                user.credits -= 1
            queued = now()
            job = Job(
                id=job_id or uuid4().hex,
                user_id=user_id,
                url=link.url,
                platform=link.platform,
                output=output,
                state="queued",
                premium=premium,
                limit=self.config.file_bytes(premium),
                status_message=status_message,
                metadata_json=presentation,
                reserved_day=day,
                reserved_credit=credit,
                queued_at=queued,
                deadline_at=queued + timedelta(seconds=self.config.job_timeout),
            )
            db.add(job)
            return job

    async def job(self, job_id: str, user_id: int | None = None) -> Job:
        async with self.sessions() as db:
            job = await db.get(Job, job_id)
            if not job or user_id is not None and job.user_id != user_id:
                raise Failure(Code.EXPIRED)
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
            premium = bool(await self.entitlement(db, user))
            job.limit = min(job.limit, self.config.file_bytes(premium))
            job.premium = premium
            if any(choice["key"] == output and (choice["size"] or 0) > job.limit for choice in choices):
                raise Failure(Code.SIZE)
            job.output = output
            job.status_message = message_id
            job.metadata_json = {**(job.metadata_json or {}), "caption": caption}
            job.state = "queued"
            job.available_at = now()
            job.queued_at = job.available_at
            job.deadline_at = job.available_at + timedelta(seconds=self.config.job_timeout)
            job.attempt = 0
            return job

    async def claim(self, job_id: str, owner: str) -> Job | None:
        current = now()
        async with self.sessions.begin() as db:
            return await db.scalar(
                update(Job)
                .where(
                    Job.id == job_id,
                    or_(
                        (Job.state == "queued") & (Job.available_at <= current),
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
                .returning(Job)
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

    async def expire_queued_jobs(self) -> list[tuple[Job, str]]:
        async with self.sessions.begin() as db:
            rows = await db.execute(
                select(Job, UserSetting.language)
                .outerjoin(UserSetting, UserSetting.user_id == Job.user_id)
                .where(Job.state == "queued", Job.deadline_at <= now())
                .order_by(Job.deadline_at)
                .limit(16)
                .with_for_update(of=Job, skip_locked=True)
            )
            expired = [(job, lang or "ru") for job, lang in rows]
            for job, _ in expired:
                await self._terminal(db, job, "failed", Code.TIMEOUT)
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
        delivered: list[dict] | None = None,
        cache_key: str | None = None,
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
            await self._terminal(db, job, state, error, cached)
            if error is None and media_id:
                await self._qualify(db, job.user_id, media_id)

    async def finish_cached(
        self,
        job_id: str,
        owner: str,
        media_id: str,
        delivered: list[dict],
        language: str,
    ) -> str | None:
        async with self.sessions.begin() as db:
            row = (
                await db.execute(
                    FINISH_CACHED,
                    {
                        "id": job_id,
                        "owner": owner,
                        "delivered": delivered,
                        "language": language,
                    },
                )
            ).one_or_none()
            if row is None:
                raise Failure(Code.SERVICE)
            if row.needs_reward:
                await self._qualify(db, row.user_id, media_id)
            return row.ad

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

    async def advertisement(self, language: str) -> str | None:
        async with self.sessions() as db:
            return await db.scalar(
                select(Advertisement.text)
                .where(
                    Advertisement.language.in_((language, "ru")),
                    Advertisement.text != "",
                )
                .order_by((Advertisement.language == language).desc())
                .limit(1)
            )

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
