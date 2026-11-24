import asyncio
import contextlib
import json
import signal
import tempfile
from pathlib import Path
from uuid import uuid4

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiohttp import ClientError, ClientSession, ClientTimeout
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from unmarked.broadcast import Broadcaster
from unmarked.config import Config
from unmarked.errors import RETRYABLE, Code, Failure, configure_logging, log
from unmarked.i18n import tr
from unmarked.queue import Queue
from unmarked.repository import Repository, digest
from unmarked.telegram_io import (
    SpoolInput,
    bot_for,
    button,
    erase,
    formats_keyboard,
    keyboard,
    remove_buttons,
    send_item,
    stale_file,
    status,
)

TRANSIENT = (RedisError, SQLAlchemyError, TelegramAPIError, ClientError, OSError, TimeoutError)


class Worker:
    def __init__(self, config: Config, repo: Repository, queue: Queue, bot: Bot, http: ClientSession):
        self.config = config
        self.repo = repo
        self.queue = queue
        self.bot = bot
        self.http = http
        self.spool = config.spool.resolve()
        self.stop = asyncio.Event()

    async def guarded(self, job, owner, lang):
        task = asyncio.create_task(self.work(job, owner, lang))
        try:
            while True:
                done, _ = await asyncio.wait([task], timeout=3)
                if done:
                    return task.result()
                if not await self.repo.heartbeat(job.id, owner):
                    raise Failure(Code.CANCELLED)
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    async def run_one(self, job_id: str):
        owner = uuid4().hex
        job = await self.repo.claim(job_id, owner)
        if not job:
            return
        lang = await self.repo.language(job.user_id)
        delay = 0
        try:
            if job.cancel_requested:
                raise Failure(Code.CANCELLED)
            if job.attempt > self.config.max_attempts:
                raise Failure(Code.TIMEOUT)
            await self.guarded(job, owner, lang)
            return
        except Failure as exc:
            code = exc.code
        except TelegramRetryAfter as exc:
            code, delay = Code.UPLOAD, exc.retry_after
        except TelegramForbiddenError:
            code = Code.CANCELLED
        except TelegramBadRequest:
            code = Code.UPLOAD
        except TelegramAPIError:
            code = Code.NETWORK
        except TRANSIENT:
            code = Code.SERVICE
        except Exception as exc:
            log.error("unexpected_worker_error_%s", type(exc).__name__)
            code = Code.PROCESS
        if code in RETRYABLE and job.attempt < self.config.max_attempts:
            if await self.repo.retry(job.id, owner, max(delay, 2**job.attempt)):
                await status(self.bot, job.user_id, job.status_message, tr(lang, "retry"))
                return
            code = Code.CANCELLED
        await self.repo.finish(job.id, owner, code)
        await remove_buttons(self.bot, job.user_id, job.menu_message)
        await status(self.bot, job.user_id, job.status_message, tr(lang, code))

    async def work(self, job, owner: str, lang: str) -> None:
        async with self.repo.sessions() as db:
            from unmarked.models import User

            account = await db.get_one(User, job.user_id)
            await self.repo.allowed(db, account, job.platform)
            premium = bool(await self.repo.entitlement(db, account))
            job.limit = min(job.limit, self.config.file_bytes(premium))
            job.premium = premium
        if job.output == "inspect":
            await self.process(job, owner, lang)
            return
        timeout = min(self.config.download_timeout + self.config.telegram_timeout, 600)
        async with self.queue.wait_lock(digest("source", job.url, job.output), timeout):
            media_id = await self.repo.known_media(job.url)
            key = self.cache_key(job, media_id) if media_id else None
            async with self.queue.wait_lock(digest("media", media_id or job.url, job.output), timeout):
                if key and (cached := await self.repo.cache(key, job.limit)):
                    if await self.deliver_cached(job, owner, lang, key, cached, media_id):
                        return
                await self.process(job, owner, lang)

    def cache_key(self, job, media_id: str) -> str:
        policy = str(job.limit) if job.output == "auto" else ""
        return digest("1", job.platform, media_id, job.output, policy)

    async def deliver_cached(self, job, owner, lang, key, cached, media_id) -> bool:
        try:
            await self.deliver(job, owner, cached, None, lang)
        except TelegramBadRequest as exc:
            if not stale_file(exc):
                raise
            await self.repo.invalidate_cache(key)
            return False
        await self.complete(job, owner, lang, media_id, cached=True)
        return True

    async def process(self, job, owner: str, lang: str) -> None:
        attempt = uuid4().hex
        folder = self.spool / attempt
        endpoint = f"{self.config.processor_url}/attempt/{attempt}"
        try:
            if job.output != "inspect":
                await status(self.bot, job.user_id, job.status_message, tr(lang, "downloading"))
            result = await self.request(endpoint, folder, job, lang)
            media_id = result["media_id"]
            await self.repo.remember_media(job.url, media_id)
            if job.output == "inspect":
                await self.show_menu(job, owner, lang, folder, result)
                return
            key = self.cache_key(job, media_id)
            if cached := await self.repo.cache(key, job.limit):
                if await self.deliver_cached(job, owner, lang, key, cached, media_id):
                    return
            await self.deliver(job, owner, result["files"], folder, lang)
            files = [{k: v for k, v in item.items() if k != "message_id"} for item in job.delivered]
            await self.repo.store_cache(key, files)
            await self.complete(job, owner, lang, media_id, cached=False)
        finally:
            with contextlib.suppress(ClientError, TimeoutError):
                async with self.http.delete(endpoint, timeout=ClientTimeout(total=5)):
                    pass

    async def request(self, endpoint: str, folder: Path, job, lang: str) -> dict:
        await self.queue.rate(f"extract:{job.platform}", self.config.platform_per_minute)

        async def fetch():
            async with self.http.post(
                endpoint, json={"url": job.url, "output": job.output, "limit": job.limit}
            ) as r:
                r.raise_for_status()
                return await r.json()

        request = asyncio.create_task(fetch())
        try:
            previous = -15
            while True:
                done, _ = await asyncio.wait([request], timeout=8)
                if done:
                    result = request.result()
                    if "error" in result:
                        raise Failure(Code(result["error"]))
                    return result
                if job.output == "inspect":
                    continue
                try:
                    with SpoolInput(folder, "progress", 6).open_checked() as progress:
                        value = min(99, max(0, int(progress.read(6))))
                except (OSError, ValueError, Failure):
                    continue
                if value >= previous + 15:
                    await status(
                        self.bot, job.user_id, job.status_message, f"{tr(lang, 'downloading')} {value}%"
                    )
                    previous = value
        finally:
            if not request.done():
                request.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await request

    async def show_menu(self, job, owner, lang, folder, result):
        duration = int(result["duration"])
        minutes, seconds = divmod(duration, 60)
        title = result.get("title") or tr(lang, "choose")
        text = f"{title}\n{minutes}:{seconds:02d}\n\n{tr(lang, 'choose')}"
        poster = result.get("poster")
        if poster:
            try:
                message = await self.bot.send_photo(
                    job.user_id, SpoolInput(folder, poster, 2_000_000), caption=text
                )
            except TelegramBadRequest:
                message = await self.bot.send_message(job.user_id, text)
        else:
            message = await self.bot.send_message(job.user_id, text)
        try:
            await self.repo.wait_for_selection(
                job.id, owner, {"choices": result["choices"]}, message.message_id
            )
        except BaseException:
            await erase(self.bot, job.user_id, message.message_id)
            raise
        for retry in range(2):
            try:
                await self.bot.edit_message_reply_markup(
                    chat_id=job.user_id,
                    message_id=message.message_id,
                    reply_markup=formats_keyboard(job.id, lang, result["choices"]),
                )
                await erase(self.bot, job.user_id, job.status_message)
                return
            except TelegramBadRequest as exc:
                if "message is not modified" in exc.message.lower():
                    await erase(self.bot, job.user_id, job.status_message)
                    return
                break
            except TelegramAPIError:
                if retry == 0:
                    await asyncio.sleep(1)
        log.warning("format_menu_markup_failed")
        await self.repo.cancel(job.user_id, job.id)
        await erase(self.bot, job.user_id, message.message_id)
        await status(self.bot, job.user_id, job.status_message, tr(lang, Code.UPLOAD))

    async def deliver(self, job, owner, items, folder, lang):
        await status(self.bot, job.user_id, job.status_message, tr(lang, "uploading"))
        if len(job.delivered) > len(items):
            raise Failure(Code.UNAVAILABLE)
        for index, item in enumerate(items):
            if index < len(job.delivered):
                if job.delivered[index]["kind"] != item["kind"]:
                    raise Failure(Code.UNAVAILABLE)
                continue
            if item["size"] > job.limit:
                raise Failure(Code.SIZE)
            if not await self.repo.heartbeat(job.id, owner):
                raise Failure(Code.CANCELLED)
            _, file_id = await send_item(self.bot, job.user_id, item, folder, job.limit)
            job.delivered = [*job.delivered, file_id]
            await self.repo.media_checkpoint(job.id, owner, job.delivered)

    async def complete(self, job, owner, lang, media_id, *, cached):
        await self.repo.finish(job.id, owner, cached=cached, media_id=media_id)
        with contextlib.suppress(TelegramAPIError, SQLAlchemyError, RedisError):
            if len(job.delivered) == 1 and job.delivered[0].get("has_audio"):
                token = uuid4().hex
                await self.queue.redis.set(
                    f"unmarked:convert:{token}",
                    json.dumps(
                        {
                            "user": job.user_id,
                            "source": job.url,
                        }
                    ),
                    ex=self.config.cache_days * 86400,
                )
                await self.bot.edit_message_reply_markup(
                    chat_id=job.user_id,
                    message_id=job.delivered[0]["message_id"],
                    reply_markup=keyboard([[button(tr(lang, "convert"), f"m:{token}")]]),
                )
            ad = await self.repo.advertisement(lang) if not job.premium else None
            if ad:
                await self.bot.send_message(job.user_id, ad)
            await erase(self.bot, job.user_id, job.status_message)

    async def consume(self):
        turn = 0
        while not self.stop.is_set():
            try:
                item = await self.queue.next(turn % 5 != 4)
                if item:
                    await self.run_one(item)
                    turn += 1
            except TRANSIENT as exc:
                log.warning("worker_dependency_%s", type(exc).__name__)
                await asyncio.sleep(2)
            except Exception as exc:
                log.error("worker_iteration_%s", type(exc).__name__)
                await asyncio.sleep(2)

    async def dispatch(self):
        ticks = 0
        while not self.stop.is_set():
            try:
                for job_id, premium in await self.repo.active_jobs():
                    await self.queue.publish(job_id, premium)
                await self.queue.redis.ping()
                (Path(tempfile.gettempdir()) / "worker-ready").touch()
                if ticks % 15 == 0:
                    for job in await self.repo.housekeeping():
                        await remove_buttons(self.bot, job.user_id, job.menu_message)
                ticks += 1
            except TRANSIENT as exc:
                log.warning("dispatch_dependency_%s", type(exc).__name__)
            await asyncio.sleep(4)

    async def run(self):
        broadcaster = Broadcaster(self.config, self.repo, self.queue, self.bot, self.stop)
        tasks = [asyncio.create_task(self.consume()) for _ in range(self.config.worker_concurrency)]
        tasks.extend([asyncio.create_task(self.dispatch()), asyncio.create_task(broadcaster.run())])
        try:
            await self.stop.wait()
            _, pending = await asyncio.wait(tasks, timeout=25)
            for task in pending:
                task.cancel()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def main():
    config = Config()
    configure_logging(config.log_level)
    repo, queue, bot = Repository(config), Queue(config.redis_url), bot_for(config)
    async with ClientSession(timeout=ClientTimeout(total=config.download_timeout + 15)) as http:
        worker = Worker(config, repo, queue, bot, http)
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(signum, worker.stop.set)
            except NotImplementedError:
                signal.signal(signum, lambda *_: loop.call_soon_threadsafe(worker.stop.set))
        try:
            await worker.run()
        finally:
            await bot.session.close()
            await queue.redis.aclose()
            await repo.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
