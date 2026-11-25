import asyncio
import contextlib
import json
import re
import signal
from collections.abc import Awaitable, Callable
from time import perf_counter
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
    InlineKeyboardButton,
    Message,
    PreCheckoutQuery,
    TelegramObject,
    Update,
)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from unmarked.admin import router as admin_router
from unmarked.config import Config
from unmarked.errors import Code, Failure, configure_logging, log
from unmarked.i18n import ADMIN, COMMANDS, LANGUAGES, tr
from unmarked.interface import (
    Screen,
    action,
    download_error,
    home,
    languages,
    navigation,
    progress,
    screen,
    settings,
)
from unmarked.metrics import Metrics
from unmarked.payments import Payments
from unmarked.queue import Queue
from unmarked.repository import Repository
from unmarked.telegram_io import bot_for, erase, status
from unmarked.urls import Link, Mode, find_links, normalize

ID = re.compile(r"^[0-9a-f]{32}$")
REFERRAL = re.compile(r"^/start(?:@[A-Za-z0-9_]+)?\s+r_([1-9]\d{0,18})$")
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
        user = data.get("event_from_user")
        if user is None:
            if isinstance(update, Update):
                source = update.message or update.callback_query or update.pre_checkout_query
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
        checkout = update.pre_checkout_query if isinstance(update, Update) else None
        critical = bool(message and (message.successful_payment or message.refunded_payment))
        lang = "ru"
        data["lang"] = lang
        data["arrived_at"] = perf_counter()
        try:
            referred = REFERRAL.fullmatch(message.text or "") if message else None
            inviter = int(referred[1]) if referred and int(referred[1]) <= 2**63 - 1 else None
            data["lang"] = lang = await data["repo"].touch(user.id, user.username, lang, inviter)
            return await handler(event, data)
        except Failure as exc:
            code = exc.code
        except (SQLAlchemyError, RedisError, TelegramAPIError, OSError, TimeoutError) as exc:
            if critical:
                raise
            log.warning("bot_dependency_%s", type(exc).__name__)
            code = Code.SERVICE
        if checkout:
            await checkout.answer(ok=False, error_message=tr(lang, "payment_error"))
        elif message:
            with contextlib.suppress(TelegramAPIError):
                await download_error(lang, code).send(message)
        elif callback:
            with contextlib.suppress(TelegramAPIError):
                await callback.answer(tr(lang, code)[:195], show_alert=True)
        return None


@router.message(CommandStart())
async def start(message: Message, lang: str, state: FSMContext, config: Config):
    if message.chat.id in config.admins:
        await state.clear()
    await home(lang).send(message)


SECTIONS = (
    "help",
    "terms",
    "privacy",
    "support",
    "paysupport",
    "language",
    "profile",
    "referral",
    "premium",
    "settings",
)


async def section(
    name: str, user_id: int, lang: str, config: Config, repo: Repository, payments: Payments, bot: Bot
) -> Screen:
    if name == "home":
        return home(lang)
    if name == "settings":
        return settings(lang)
    if name == "language":
        return languages(lang)
    if name == "profile":
        until, used, limit, credits = await repo.profile(user_id)
        tier = (
            tr(lang, "free_tier")
            if not until
            else "Premium · " + tr(lang, "until", date=f"{until:%d.%m.%Y %H:%M}")
        )
        return screen(
            tr(lang, "profile_title"),
            tr(lang, name, tier=tier, used=used, limit=limit, credits=credits),
            [[action(lang, "premium_title", "n:premium")], *navigation(lang)],
        )
    if name == "referral":
        total, paid = await repo.referral_stats(user_id)
        me = await bot.me()
        body = tr(
            lang,
            name,
            link=f"https://t.me/{me.username}?start=r_{user_id}",
            total=total,
            paid=paid,
            reward=config.referral_credits,
            minimum=config.referral_downloads,
        )
        return screen(tr(lang, "referral_title"), body, navigation(lang, "settings"))
    if name == "premium":
        return await premium_screen(lang, user_id, repo, config, payments)
    if name in ("support", "paysupport"):
        contact = config.support_contact
        key = "pay_support" if name == "paysupport" else "support"
        body = tr(lang, key, contact=contact) if contact else tr(lang, "no_support")
        rows = [[action(lang, "paysupport_title", "n:paysupport")]] if name == "support" else []
        return screen(
            tr(lang, name + "_title"),
            body,
            rows + navigation(lang, "settings" if name == "support" else "support"),
        )
    rows = (
        [[action(lang, "terms_title", "n:terms")], [action(lang, "privacy_title", "n:privacy")]]
        if name == "help"
        else []
    )
    return screen(
        tr(lang, name + "_title"),
        tr(lang, name, days=config.retention_days),
        rows + navigation(lang, "home" if name == "help" else "help"),
    )


@router.message(Command(*SECTIONS))
async def information(
    message: Message, command, lang: str, config: Config, repo: Repository, payments: Payments, bot: Bot
):
    assert message.from_user
    view = await section(command.command, message.from_user.id, lang, config, repo, payments, bot)
    await view.send(message)


async def show_on(message: Message, bot: Bot, view: Screen) -> None:
    if message.photo:
        await view.send(message)
        await erase(bot, message.chat.id, message.message_id)
    else:
        await view.edit(bot, message.chat.id, message.message_id)


@router.callback_query(F.data.startswith("n:"))
async def navigate(
    query: CallbackQuery, lang: str, config: Config, repo: Repository, payments: Payments, bot: Bot
):
    assert isinstance(query.message, Message)
    name = (query.data or "")[2:]
    if name not in (*SECTIONS, "home"):
        raise Failure(Code.EXPIRED)
    view = await section(name, query.from_user.id, lang, config, repo, payments, bot)
    await query.answer()
    await show_on(query.message, bot, view)


async def premium_screen(
    lang: str, user_id: int, repo: Repository, config: Config, payments: Payments
) -> Screen:
    plans = await payments.subscriptions(user_id)
    tier, *_ = await repo.profile(user_id)
    caption = tr(
        lang,
        "premium",
        price=await repo.get_setting("premium_stars"),
        limit=await repo.get_setting("premium_daily"),
        size=config.file_bytes(True) // 1_000_000,
    )
    if tier:
        caption += "\n\n" + tr(lang, "until", date=tier.strftime("%d.%m.%Y %H:%M"))
    rows = [[action(lang, "history", "p:history")]]
    if not plans:
        rows.insert(0, [action(lang, "buy", "p:buy")])
    for plan in plans[:5]:
        mode = "off" if plan.auto_renew else "on"
        rows.insert(0, [action(lang, "renew_" + mode, f"p:{mode}:{plan.invoice_id}")])
    return screen(tr(lang, "premium_title"), caption, rows + navigation(lang))


@router.callback_query(F.data.startswith("p:"))
async def premium_action(
    query: CallbackQuery,
    lang: str,
    payments: Payments,
    queue: Queue,
    repo: Repository,
    config: Config,
    bot: Bot,
):
    assert isinstance(query.message, Message)
    user = query.from_user.id
    selection = (query.data or "")[2:]
    await queue.rate(f"payment:{user}", 8)
    if selection == "buy":
        url = await payments.invoice(user, lang)
        await query.answer()
        view = screen(
            tr(lang, "buy"),
            tr(lang, "invoice_ready"),
            [[InlineKeyboardButton(text=tr(lang, "open_invoice"), url=url)], *navigation(lang, "premium")],
        )
    elif selection == "history" or selection.startswith("history:"):
        history = await payments.history(user)
        page_text = selection.partition(":")[2]
        if page_text and page_text not in ("0", "1", "2", "3"):
            raise Failure(Code.EXPIRED)
        page = int(page_text or "0")
        if page and page * 5 >= len(history):
            raise Failure(Code.EXPIRED)
        await query.answer()
        caption = "\n\n".join(
            tr(
                lang,
                "payment_row",
                date=f"{item.created_at:%d.%m.%Y}",
                amount=item.amount,
                state=tr(lang, "refunded" if item.refunded_at else "paid"),
                charge=item.charge_id,
            )
            for item in history[page * 5 : (page + 1) * 5]
        )
        pages = []
        if page:
            pages.append(action(lang, "previous_page", f"p:history:{page - 1}"))
        if (page + 1) * 5 < len(history):
            pages.append(action(lang, "next_page", f"p:history:{page + 1}"))
        rows = ([pages] if pages else []) + navigation(lang, "premium")
        view = screen(tr(lang, "history"), caption or tr(lang, "no_payments"), rows)
    elif selection.startswith(("on:", "off:")):
        mode, _, invoice_id = selection.partition(":")
        if not ID.fullmatch(invoice_id):
            raise Failure(Code.EXPIRED)
        await payments.renew(user, invoice_id, mode == "on")
        await query.answer(tr(lang, "renew_changed"))
        view = await premium_screen(lang, user, repo, config, payments)
    else:
        raise Failure(Code.EXPIRED)
    await show_on(query.message, bot, view)


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery, lang: str, payments: Payments):
    async with asyncio.timeout(8):
        ok = await payments.approve(
            query.from_user.id, query.invoice_payload, query.currency, query.total_amount, query.id
        )
    await query.answer(ok=ok, error_message=None if ok else tr(lang, "payment_error"))


@router.message(F.successful_payment)
async def successful_payment(message: Message, lang: str, payments: Payments):
    assert message.successful_payment and message.from_user
    try:
        changed = await payments.accept(message.from_user.id, message.successful_payment, message.date)
        if changed:
            with contextlib.suppress(TelegramAPIError):
                await message.answer(tr(lang, "payment_ok"))
    except Failure:
        log.warning("payment_verification_rejected")
        await message.answer(tr(lang, "payment_error"))


@router.message(F.refunded_payment)
async def refunded_payment(message: Message, payments: Payments):
    assert message.refunded_payment
    refund = message.refunded_payment
    if refund.currency == "XTR":
        await payments.external_refund(
            message.chat.id,
            refund.telegram_payment_charge_id,
            refund.total_amount,
            refund.invoice_payload,
        )


@router.callback_query(F.data.startswith("l:"))
async def select_language(query: CallbackQuery, repo: Repository, bot: Bot):
    code = (query.data or "")[2:]
    if code not in LANGUAGES:
        raise Failure(Code.EXPIRED)
    await repo.set_language(query.from_user.id, code)
    await query.answer(tr(code, "language_saved"))
    if isinstance(query.message, Message):
        await show_on(query.message, bot, languages(code, changed=True))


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
        await (cancelled if jobs else screen(tr(lang, "cancel_none"), rows=navigation(lang))).send(message)


async def publish(queue: Queue, job) -> None:
    try:
        await queue.publish(job.id, job.premium)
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
):
    link = normalize(source, config.extra_hosts) if isinstance(source, str) else source
    async with queue.admission(
        config.max_queued_jobs,
        platform=link.platform,
        platform_limit=config.platform_per_minute,
    ):
        job_id = uuid4().hex
        view = progress(lang, job_id, "processing")
        status_message = message if replace else await view.send(message)
        presentation: dict[str, str | bool] = {}
        if replace:
            presentation["caption"] = bool(message.photo)
            presentation["manual_retry"] = True
        if exclude_format:
            presentation["exclude_format"] = exclude_format
        if metrics is not None and arrived_at is not None:
            metrics.observe("ack", perf_counter() - arrived_at)
        try:
            job = await repo.submit(
                message.chat.id,
                link,
                status_message.message_id,
                output,
                job_id=job_id,
                presentation=presentation or None,
            )
        except Failure as exc:
            if replace:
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
            if replace:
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
    await queue.rate(f"user:{user_id}", config.user_per_minute)
    if kind == "f":
        old = await repo.job(token, user_id)
        if old.menu_message != message.message_id:
            raise Failure(Code.EXPIRED)
        async with queue.admission(config.max_queued_jobs):
            job = await repo.choose(token, user_id, output, message.message_id, caption=bool(message.photo))
            await query.answer()
            await status(
                bot,
                user_id,
                message.message_id,
                progress(lang, token, "processing"),
                caption=bool(message.photo),
            )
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
        entity.url or entity.extract_from(value) for entity in entities if entity.type in ("url", "text_link")
    ]
    urls = find_links(value, embedded, config.max_links)
    if not urls:
        await download_error(lang, Code.URL).send(message)
        return
    await queue.rate(f"user:{message.from_user.id}", config.user_per_minute)
    seen = set()
    for url in urls:
        try:
            link = normalize(url, config.extra_hosts)
            if link.url in seen:
                continue
            seen.add(link.url)
            await submit(
                message,
                link,
                lang,
                config,
                repo,
                queue,
                metrics=metrics,
                arrived_at=arrived_at if len(seen) == 1 else None,
            )
        except Failure as exc:
            await download_error(lang, exc.code).send(message)


@router.message()
async def unsupported_message(message: Message, lang: str):
    await download_error(lang, Code.URL).send(message)


@router.callback_query()
async def expired_callback(query: CallbackQuery, lang: str):
    await query.answer(tr(lang, Code.EXPIRED), show_alert=True)


async def register(bot: Bot, config: Config) -> None:
    for code in ("", *LANGUAGES):
        commands = [BotCommand(command=row[0], description=row[1]) for row in COMMANDS]
        await bot.set_my_commands(commands, language_code=code)
        for admin in config.admins:
            with contextlib.suppress(TelegramAPIError):
                await bot.set_my_commands(
                    [*commands, BotCommand(command=ADMIN[0], description=ADMIN[1])],
                    scope=BotCommandScopeChat(chat_id=admin),
                    language_code=code,
                )


def dispatcher(config: Config, repo: Repository, queue: Queue, bot: Bot) -> Dispatcher:
    storage = RedisStorage(queue.redis, state_ttl=600, data_ttl=600)
    dp = Dispatcher(
        storage=storage,
        events_isolation=storage.create_isolation(),
        config=config,
        repo=repo,
        queue=queue,
        payments=Payments(repo, bot),
        metrics=Metrics(queue.redis),
    )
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
    await register(bot, config)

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
        await asyncio.gather(metrics_task, return_exceptions=True)
        await bot.session.close()
        await queue.redis.aclose()
        await repo.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
