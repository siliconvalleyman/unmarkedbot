import asyncio
import contextlib
import json
import re
import signal
from collections.abc import Awaitable, Callable
from time import perf_counter, time
from typing import Any
from uuid import uuid4

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.methods import GetUpdates
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    CallbackQuery,
    Message,
    PreCheckoutQuery,
    TelegramObject,
    Update,
)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web
from redis.exceptions import RedisError
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from unmarked.admin import router as admin_router
from unmarked.admin import upsert_setting
from unmarked.admin_auth import AdminAuthorization, owner_in_private_chat
from unmarked.config import Config
from unmarked.delivery_cache import DeliveryCache
from unmarked.errors import Code, Failure, configure_logging, log
from unmarked.i18n import ADMIN, COMMANDS, LANGUAGES, tr
from unmarked.interface import (
    SECTIONS,
    Screen,
    download_error,
    home,
    languages,
    progress,
    screen,
    section,
)
from unmarked.metrics import Metrics
from unmarked.models import Audit
from unmarked.monitor import Monitor
from unmarked.queue import Queue
from unmarked.repository import Repository
from unmarked.telegram_io import bot_for, erase, status
from unmarked.urls import Link, Mode, find_links, needs_resolution, normalize, shared_cache_allowed

ID = re.compile(r"^[0-9a-f]{32}$")
router = Router(name="users")
router.message.filter(F.chat.type == "private")


class Accounts(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        update = event if isinstance(event, Update) else data.get("event_update")
        if isinstance(update, Update) and update.pre_checkout_query:
            return await handler(event, data)
        user = data.get("event_from_user")
        if user is None:
            if isinstance(update, Update):
                source = update.message or update.callback_query
                user = source.from_user if source else None
        if user is None:
            return await handler(event, data)
        message = update.message if isinstance(update, Update) else None
        callback = update.callback_query if isinstance(update, Update) else None
        if (
            message
            and message.chat.type != "private"
            or callback
            and (not isinstance(callback.message, Message) or callback.message.chat.id != user.id)
        ):
            return None
        lang = "ru"
        data["lang"] = lang
        data["arrived_at"] = perf_counter()
        try:
            if data.get("admin_update"):
                return await handler(event, data)
            data["lang"] = lang = await data["repo"].touch(user.id, user.username, lang)
            return await handler(event, data)
        except Failure as exc:
            code = exc.code
        except (SQLAlchemyError, RedisError, TelegramAPIError, OSError, TimeoutError) as exc:
            log.warning("bot_dependency_%s", type(exc).__name__)
            code = Code.SERVICE
        if message:
            with contextlib.suppress(TelegramAPIError):
                await download_error(lang, code).send(message)
        elif callback:
            with contextlib.suppress(TelegramAPIError):
                await callback.answer(tr(lang, code)[:195], show_alert=True)
        return None


@router.message(CommandStart())
async def start(message: Message, lang: str, state: FSMContext, config: Config):
    if owner_in_private_chat(config, message.from_user, message):
        await state.clear()
    await home(lang).send(message)


@router.message(Command(*SECTIONS))
async def information(message: Message, command, lang: str, config: Config):
    view = section(command.command, lang, config)
    await view.send(message)


async def show_on(message: Message, bot: Bot, view: Screen) -> None:
    if message.photo:
        await view.send(message)
        await erase(bot, message.chat.id, message.message_id)
    else:
        await view.edit(bot, message.chat.id, message.message_id)


@router.callback_query(F.data.startswith("n:"))
async def navigate(query: CallbackQuery, lang: str, config: Config, bot: Bot):
    assert isinstance(query.message, Message)
    name = (query.data or "")[2:]
    if name not in (*SECTIONS, "home"):
        raise Failure(Code.EXPIRED)
    view = section(name, lang, config)
    await query.answer()
    await show_on(query.message, bot, view)


@router.pre_checkout_query()
async def decline_legacy_checkout(query: PreCheckoutQuery):
    await query.answer(ok=False, error_message=tr("ru", "legacy_checkout"))


@router.callback_query(F.data.startswith("l:"))
async def select_language(query: CallbackQuery, repo: Repository, bot: Bot, lang: str):
    code = (query.data or "")[2:]
    if code not in LANGUAGES:
        raise Failure(Code.EXPIRED)
    if code == lang:
        await query.answer()
        return
    await repo.set_language(query.from_user.id, code)
    await query.answer(tr(code, "language_saved"))
    if isinstance(query.message, Message):
        await show_on(query.message, bot, languages(code))


@router.message(Command("cancel"))
async def cancel(message: Message, bot: Bot, state: FSMContext, lang: str, repo: Repository):
    assert message.from_user
    await state.clear()
    jobs = await repo.cancel(message.from_user.id)
    cancelled = download_error(lang, Code.CANCELLED)
    updated = False
    for job in jobs:
        if job.state == "cancelled" and (target := job.status_message or job.menu_message):
            if job.output == "inspect" and job.menu_message:
                target = job.menu_message
            await status(bot, job.user_id, target, cancelled, fallback_caption=True)
            updated = True
    if not updated:
        await (cancelled if jobs else screen(tr(lang, "cancel_none"))).send(message)


async def publish(queue: Queue, job) -> None:
    try:
        await queue.publish(job.id, job.available_at.timestamp())
    except RedisError:
        log.warning("queue_publish_deferred")


async def submit(
    message: Message,
    source: str | Link,
    lang: str,
    config: Config,
    repo: Repository,
    queue: Queue,
    output: str | None = None,
    *,
    metrics: Metrics | None = None,
    arrived_at: float | None = None,
    replace: bool = False,
    exclude_format: str | None = None,
    source_message: str | None = None,
    recognition_seconds: float | None = None,
):
    link = normalize(source, config.extra_hosts) if isinstance(source, str) else source
    output = output or ("inspect" if link.mode == Mode.FORMATS else link.mode.value)
    cached_key = None
    if (
        not replace
        and output != "inspect"
        and not needs_resolution(link)
        and shared_cache_allowed(link.url, link.platform)
    ):
        cached_key = DeliveryCache(queue.redis, repo).source_key(link.url, link.platform, output)
    async with queue.admission(config.max_queued_jobs, cached_key=cached_key) as cached:
        job_id = uuid4().hex
        view = progress(lang, job_id, "processing")
        status_message = message if replace else None if cached else await view.send(message)
        presentation: dict[str, str | bool | float] = {}
        if cached:
            presentation["instant"] = True
        if arrived_at is not None:
            presentation["received_at"] = time() - (perf_counter() - arrived_at)
        if recognition_seconds is not None:
            presentation["recognition_seconds"] = round(recognition_seconds, 6)
        if source_message:
            presentation["source_message"] = source_message
        if replace:
            presentation["caption"] = bool(message.photo)
            presentation["manual_retry"] = True
        if exclude_format:
            presentation["exclude_format"] = exclude_format
        if metrics is not None and arrived_at is not None and status_message is not None:
            metrics.observe("ack", perf_counter() - arrived_at)
        try:
            job = await repo.submit(
                message.chat.id,
                link,
                status_message.message_id if status_message else None,
                output,
                job_id=job_id,
                presentation=presentation or None,
            )
        except Failure as exc:
            if replace or status_message is None:
                raise
            if message.bot:
                await status(
                    message.bot,
                    message.chat.id,
                    status_message.message_id,
                    download_error(lang, exc.code),
                    terminal=True,
                )
            return
        except (SQLAlchemyError, RedisError, OSError, TimeoutError):
            if replace or status_message is None:
                raise
            if message.bot:
                await status(
                    message.bot,
                    message.chat.id,
                    status_message.message_id,
                    download_error(lang, Code.SERVICE),
                    terminal=True,
                )
            return
        if replace and message.bot:
            await status(message.bot, message.chat.id, message.message_id, view, caption=bool(message.photo))
        await publish(queue, job)
        return job


@router.callback_query(F.data.startswith(("f:", "c:", "m:", "r:", "q:", "h:")))
async def media_action(
    query: CallbackQuery, lang: str, config: Config, repo: Repository, queue: Queue, bot: Bot
):
    assert isinstance(query.message, Message)
    message, user_id = query.message, query.from_user.id
    kind, _, tail = (query.data or "").partition(":")
    token, _, output = tail.partition(":")
    if not ID.fullmatch(token):
        raise Failure(Code.EXPIRED)
    if kind in ("c", "h"):
        old = await repo.job(token, user_id)
        if message.message_id not in (old.status_message, old.menu_message):
            raise Failure(Code.EXPIRED)
        if kind == "h" and old.state != "waiting":
            raise Failure(Code.EXPIRED)
        jobs = await repo.cancel(user_id, token)
        if not jobs:
            raise Failure(Code.EXPIRED)
        await query.answer(tr(lang, Code.CANCELLED))
        if kind == "h":
            await show_on(message, bot, home(lang))
        elif jobs[0].state != "running":
            await status(
                bot,
                user_id,
                message.message_id,
                download_error(lang, Code.CANCELLED),
                caption=bool(message.photo),
            )
        return
    if kind == "f":
        old = await repo.job(token, user_id)
        if old.menu_message != message.message_id:
            raise Failure(Code.EXPIRED)
        async with queue.admission(config.max_queued_jobs):
            job = await repo.choose(token, user_id, output, message.message_id, caption=bool(message.photo))
            try:
                with contextlib.suppress(TelegramAPIError, TimeoutError):
                    await query.answer()
                await status(
                    bot,
                    user_id,
                    message.message_id,
                    progress(lang, token, "processing"),
                    caption=bool(message.photo),
                )
            finally:
                await publish(queue, job)
    elif kind == "m":
        raw = await queue.redis.get(f"unmarked:convert:{token}")
        grant = json.loads(raw) if raw else {}
        if grant.get("user") != user_id:
            raise Failure(Code.EXPIRED)
        await query.answer()
        try:
            await submit(message, grant["source"], lang, config, repo, queue, output="mp3")
        except Failure as exc:
            await download_error(lang, exc.code).send(message)
    else:
        key = f"unmarked:retry:{token}"
        old = await repo.job(token, user_id)
        raw = await queue.redis.get(key)
        grant = json.loads(raw) if raw else {}
        if (
            old.state not in ("failed", "cancelled")
            or old.status_message != message.message_id
            or grant.get("user") != user_id
        ):
            raise Failure(Code.EXPIRED)
        link = normalize(grant["source"], config.extra_hosts)
        if (
            kind == "q"
            and (link.mode != Mode.FORMATS or not grant.get("reformat"))
            or kind == "r"
            and not grant.get("retry")
        ):
            raise Failure(Code.EXPIRED)
        output = "inspect" if kind == "q" else grant["output"]
        await submit(
            message,
            link,
            lang,
            config,
            repo,
            queue,
            output=output,
            replace=True,
            exclude_format=grant["output"] if kind == "q" else None,
        )
        await queue.redis.delete(key)
        await query.answer()


@router.message(F.text | F.caption)
async def links(
    message: Message,
    lang: str,
    config: Config,
    repo: Repository,
    queue: Queue,
    metrics: Metrics,
    arrived_at: float,
):
    assert message.from_user
    value = message.text or message.caption or ""
    if value.startswith("/"):
        return await download_error(lang, Code.URL).send(message)
    entities = message.entities or message.caption_entities or []
    embedded = [
        (entity.offset, entity.length, entity.url or entity.extract_from(value))
        for entity in entities
        if entity.type in ("url", "text_link")
    ]
    parsed_at = perf_counter()
    urls = find_links(value, embedded, 128)
    recognition_seconds = perf_counter() - parsed_at
    metrics.observe("url_parse", recognition_seconds)
    if not urls:
        await download_error(lang, Code.URL).send(message)
        return
    seen: set[str] = set()
    shown_errors: set[Code] = set()
    for url in urls:
        try:
            normalizing = perf_counter()
            try:
                link = normalize(url, config.extra_hosts)
            finally:
                metrics.observe("normalization", perf_counter() - normalizing)
            if link.url in seen:
                continue
            if len(seen) >= config.max_links:
                await screen(tr(lang, "links_remaining")).send(message)
                break
            seen.add(link.url)
            await submit(
                message,
                link,
                lang,
                config,
                repo,
                queue,
                metrics=metrics if len(seen) == 1 else None,
                arrived_at=arrived_at,
                source_message=str(message.message_id) if len(urls) > 1 else None,
                recognition_seconds=recognition_seconds,
            )
        except Failure as exc:
            if exc.code not in shown_errors:
                shown_errors.add(exc.code)
                with contextlib.suppress(TelegramAPIError):
                    await download_error(lang, exc.code).send(message)


@router.message()
async def unsupported_message(message: Message, lang: str):
    await download_error(lang, Code.URL).send(message)


@router.callback_query()
async def expired_callback(query: CallbackQuery, lang: str):
    await query.answer(tr(lang, Code.EXPIRED), show_alert=True)


async def register(bot: Bot, config: Config, repo: Repository) -> None:
    owner = config.admin_user_id
    key = f"admin_menu:{bot.id}"
    retired: set[int] = set()
    scopes_loaded = False
    try:
        previous = await repo.get_setting(key)
        if isinstance(previous, list):
            retired.update(admin for admin in previous if type(admin) is int and admin > 0)
        elif previous is False:
            # Upgrade chat-specific scopes previously used by owners in this database.
            async with repo.sessions() as db:
                retired.update(await db.scalars(select(Audit.admin_id).distinct()))
        scopes_loaded = True
    except (SQLAlchemyError, OSError, TimeoutError):
        log.warning("admin_menu_history_unavailable")
    if owner is not None:
        retired.discard(owner)

    pending = set()
    for code in ("", *LANGUAGES):
        for admin in sorted(retired):
            try:
                await bot.delete_my_commands(scope=BotCommandScopeChat(chat_id=admin), language_code=code)
            except TelegramAPIError:
                pending.add(admin)
        commands = [BotCommand(command=row[0], description=row[1]) for row in COMMANDS]
        await bot.set_my_commands(commands, language_code=code)
        if owner is not None:
            with contextlib.suppress(TelegramAPIError):
                await bot.set_my_commands(
                    [*commands, BotCommand(command=ADMIN[0], description=ADMIN[1])],
                    scope=BotCommandScopeChat(chat_id=owner),
                    language_code=code,
                )
    if owner is not None:
        pending.add(owner)
    if scopes_loaded:
        try:
            async with repo.sessions.begin() as db:
                await upsert_setting(db, key, sorted(pending))
        except (SQLAlchemyError, OSError, TimeoutError):
            log.warning("admin_menu_history_write_unavailable")


def dispatcher(config: Config, repo: Repository, queue: Queue, bot: Bot) -> Dispatcher:
    storage = RedisStorage(queue.redis, state_ttl=600, data_ttl=600)
    dp = Dispatcher(
        storage=storage,
        events_isolation=storage.create_isolation(),
        disable_fsm=True,
        config=config,
        repo=repo,
        queue=queue,
        metrics=Metrics(queue.redis),
    )
    dp["monitor"] = Monitor(config, repo, queue, bot)
    # Reject explicit admin traffic before Redis FSM isolation or account lookup.
    dp.update.outer_middleware(AdminAuthorization())
    dp.update.outer_middleware(dp.fsm)
    dp.update.middleware(Accounts())
    dp.include_routers(admin_router, router)
    return dp


def update_actor(update: Update) -> tuple[str, int]:
    if update.message:
        return "chat", update.message.chat.id
    if update.callback_query:
        return "chat", update.callback_query.from_user.id
    if update.pre_checkout_query:
        return "chat", update.pre_checkout_query.from_user.id
    return "update", update.update_id


class PollWindow:
    """Handle independent chats while keeping Telegram's acknowledgement prefix intact."""

    limit = 100

    def __init__(self, dp: Dispatcher, bot: Bot):
        self.dp = dp
        self.bot = bot
        self.capacity = asyncio.Semaphore(dp["config"].update_concurrency)
        self.timeout = dp["config"].update_timeout
        self.pending: dict[int, tuple[tuple[str, int], asyncio.Task[Exception | None]]] = {}
        self.offset: int | None = None
        self.retry_from: int | None = None

    def add(self, updates: list[Update]) -> int:
        if self.retry_from is not None and updates and updates[0].update_id > self.retry_from:
            # The upstream queue no longer contains the failed update.
            self.retry_from = None
        added = 0
        for update in updates:
            if len(self.pending) >= self.limit:
                break
            index = update.update_id
            if index in self.pending or (self.offset is not None and index < self.offset):
                continue
            actor = update_actor(update)
            previous = next((task for key, task in reversed(self.pending.values()) if key == actor), None)
            self.pending[index] = actor, asyncio.create_task(self.handle(update, previous))
            if index == self.retry_from:
                self.retry_from = None
            added += 1
        return added

    async def handle(
        self, update: Update, previous: asyncio.Task[Exception | None] | None
    ) -> Exception | None:
        if previous and (failure := await previous):
            return failure
        async with self.capacity:
            try:
                async with asyncio.timeout(self.timeout):
                    await self.dp.feed_update(self.bot, update)
            except Exception as exc:
                return exc
        return None

    async def acknowledge(self) -> None:
        for index in sorted(self.pending):
            if self.retry_from is not None and index >= self.retry_from:
                return
            actor, task = self.pending[index]
            if not task.done():
                return
            if failure := task.result():
                self.retry_from = index
                retry = []
                for stale, (key, follower) in list(self.pending.items()):
                    if key == actor:
                        follower.cancel()
                        retry.append(follower)
                        del self.pending[stale]
                await asyncio.gather(*retry, return_exceptions=True)
                raise failure
            self.offset = index + 1
            del self.pending[index]

    async def close(self) -> None:
        tasks = [task for _, task in self.pending.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def poll(dp: Dispatcher, bot: Bot):
    await bot.delete_webhook(drop_pending_updates=False)
    allowed = dp.resolve_used_update_types()
    window = PollWindow(dp, bot)
    try:
        while True:
            try:
                await window.acknowledge()
                if len(window.pending) == window.limit:
                    await asyncio.sleep(0.25)
                    continue
                busy = bool(window.pending)
                updates = await bot(
                    GetUpdates(
                        offset=window.offset,
                        limit=window.limit,
                        timeout=0 if busy else 25,
                        allowed_updates=allowed,
                    ),
                    request_timeout=8 if busy else 35,
                )
                if not window.add(updates) and busy:
                    await asyncio.sleep(0.25)
            except TelegramRetryAfter as exc:
                await asyncio.sleep(exc.retry_after)
            except (SQLAlchemyError, RedisError, TelegramAPIError, OSError, TimeoutError) as exc:
                log.warning("polling_dependency_%s", type(exc).__name__)
                await asyncio.sleep(3)
            except Exception as exc:
                log.error("polling_iteration_%s", type(exc).__name__)
                await asyncio.sleep(3)
    finally:
        await window.close()


async def main():
    config = Config()
    configure_logging(config.log_level)
    repo, queue, bot = Repository(config), Queue(config.redis_url), bot_for(config)
    dp = dispatcher(config, repo, queue, bot)
    await register(bot, config, repo)

    async def health(request):
        try:
            async with repo.engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
            await queue.redis.ping()
            return web.json_response({"ready": True})
        except (SQLAlchemyError, RedisError, OSError):
            return web.json_response({"ready": False}, status=503)

    app = web.Application(client_max_size=1_048_576)
    app.router.add_get("/health", health)
    if config.webhook_url:
        SimpleRequestHandler(
            dp,
            bot,
            handle_in_background=False,
            secret_token=config.webhook_secret,
        ).register(app, path="/telegram")
        setup_application(app, dp, bot=bot)
        await bot.set_webhook(
            config.webhook_url.rstrip("/") + "/telegram",
            secret_token=config.webhook_secret,
            allowed_updates=dp.resolve_used_update_types(),
            max_connections=config.update_concurrency,
        )
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(signum, stop.set)
        except NotImplementedError:
            signal.signal(signum, lambda *_: loop.call_soon_threadsafe(stop.set))
    polling = None
    metrics_task = asyncio.create_task(dp["metrics"].run())
    monitor_task = asyncio.create_task(dp["monitor"].run()) if config.admin_user_id is not None else None
    try:
        await web.TCPSite(runner, "0.0.0.0", config.webhook_port).start()
        if config.webhook_url:
            await stop.wait()
        else:
            polling = asyncio.create_task(poll(dp, bot))
            waiting = asyncio.create_task(stop.wait())
            try:
                completed, _ = await asyncio.wait((waiting, polling), return_when=asyncio.FIRST_COMPLETED)
                if polling in completed:
                    polling.result()
            finally:
                waiting.cancel()
    finally:
        if polling:
            polling.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await polling
        await runner.cleanup()
        metrics_task.cancel()
        tasks = [metrics_task]
        if monitor_task:
            monitor_task.cancel()
            tasks.append(monitor_task)
        await asyncio.gather(*tasks, return_exceptions=True)
        await bot.session.close()
        await queue.redis.aclose()
        await repo.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
