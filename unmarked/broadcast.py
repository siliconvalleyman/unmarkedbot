import asyncio
import contextlib
from datetime import timedelta
from uuid import uuid4

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from redis.exceptions import RedisError
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError

from unmarked.admin_auth import require_owner
from unmarked.config import Config
from unmarked.errors import Failure, log
from unmarked.i18n import admin_text
from unmarked.models import Broadcast, User
from unmarked.queue import Queue
from unmarked.repository import Repository, now


class Broadcaster:
    def __init__(self, config: Config, repo: Repository, queue: Queue, bot: Bot, stop: asyncio.Event):
        self.config = config
        self.repo = repo
        self.queue = queue
        self.bot = bot
        self.stop = stop

    async def claim(self, owner: str):
        async with self.repo.sessions.begin() as db:
            item = await db.scalar(
                select(Broadcast)
                .where(
                    Broadcast.admin_id == self.config.admin_user_id,
                    Broadcast.state.in_(("queued", "running")),
                    or_(Broadcast.lease_until.is_(None), Broadcast.lease_until < now()),
                )
                .order_by(Broadcast.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if not item:
                return None
            item.state = "running"
            item.lease_owner = owner
            item.lease_until = self.deadline()
            return item

    def deadline(self):
        return now() + timedelta(seconds=max(120, self.config.telegram_timeout + 60))

    async def send(self, user: int, text: str, item_id: str, owner: str) -> bool:
        for attempt in range(3):
            try:
                await self.bot.send_message(user, text)
                return True
            except (TelegramBadRequest, TelegramForbiddenError):
                return False
            except TelegramRetryAfter as exc:
                seconds = min(exc.retry_after + 1, 3600)
                async with self.repo.sessions.begin() as db:
                    item = await db.get_one(Broadcast, item_id, with_for_update=True)
                    if item.lease_owner != owner:
                        raise RuntimeError("broadcast lease lost")
                    item.lease_until = self.deadline() + timedelta(seconds=seconds)
                try:
                    await asyncio.wait_for(self.stop.wait(), timeout=seconds)
                    raise asyncio.CancelledError()
                except TimeoutError:
                    pass
            except TelegramAPIError:
                await asyncio.sleep(2**attempt)
        return False

    async def deliver(self, item, owner: str):
        require_owner(self.config, item.admin_id)
        pause = 1 / self.config.broadcast_per_second
        while not self.stop.is_set():
            async with self.repo.sessions() as db:
                users = list(
                    await db.scalars(
                        select(User.id)
                        .where(
                            User.id > item.cursor,
                            User.id <= item.last_user,
                            User.banned.is_(False),
                        )
                        .order_by(User.id)
                        .limit(100)
                    )
                )
            if not users:
                async with self.repo.sessions.begin() as db:
                    current = await db.get_one(Broadcast, item.id, with_for_update=True)
                    if current.lease_owner != owner:
                        return
                    current.state = "done"
                    current.lease_until = None
                    current.lease_owner = None
                with contextlib.suppress(TelegramAPIError):
                    await self.bot.send_message(
                        item.admin_id,
                        admin_text("broadcast_done", delivered=item.delivered, failed=item.failed),
                    )
                return
            for user in users:
                if self.stop.is_set():
                    return
                success = await self.send(user, item.message, item.id, owner)
                async with self.repo.sessions.begin() as db:
                    current = await db.get_one(Broadcast, item.id, with_for_update=True)
                    if current.lease_owner != owner:
                        return
                    current.cursor = user
                    current.delivered += int(success)
                    current.failed += int(not success)
                    current.lease_until = self.deadline()
                    item.cursor, item.delivered, item.failed = user, current.delivered, current.failed
                if (item.delivered + item.failed) % 100 == 0:
                    with contextlib.suppress(TelegramAPIError):
                        await self.bot.send_message(
                            item.admin_id,
                            admin_text("broadcast_progress", delivered=item.delivered, failed=item.failed),
                        )
                await asyncio.sleep(pause)

    async def run(self):
        if self.config.admin_user_id is None:
            return
        while not self.stop.is_set():
            owner = uuid4().hex
            try:
                async with self.queue.lock("broadcast", 90) as acquired:
                    if acquired and (item := await self.claim(owner)):
                        await self.deliver(item, owner)
            except (SQLAlchemyError, RedisError, TelegramAPIError, OSError, RuntimeError, Failure) as exc:
                log.warning("broadcast_dependency_%s", type(exc).__name__)
            await asyncio.sleep(3)


async def create_draft(repo: Repository, admin: int, text: str) -> str:
    require_owner(repo.config, admin)
    async with repo.sessions.begin() as db:
        last_user = await db.scalar(select(func.max(User.id))) or 0
        item = Broadcast(id=uuid4().hex, admin_id=admin, message=text, state="draft", last_user=last_user)
        db.add(item)
        return item.id
