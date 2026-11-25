import asyncio
import contextlib
import json
import signal
import tempfile
from pathlib import Path
from time import perf_counter, time
from uuid import uuid4

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramEntityTooLarge,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import InputMediaPhoto, Message
from aiohttp import ClientError, ClientSession, ClientTimeout
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from unmarked.broadcast import Broadcaster
from unmarked.config import Config
from unmarked.delivery_cache import DeliveryCache
from unmarked.errors import RETRYABLE, Code, Failure, configure_logging, log
from unmarked.i18n import tr
from unmarked.interface import action, download_error, format_screen, keyboard, progress, retry_actions
from unmarked.metrics import Metrics
from unmarked.queue import Queue
from unmarked.repository import Repository, digest, now
from unmarked.telegram_io import (
    SpoolInput,
    bot_for,
    erase,
    remove_buttons,
    send_item,
    stale_file,
    status,
)
from unmarked.urls import Mode, normalize

TRANSIENT = (RedisError, SQLAlchemyError, TelegramAPIError, ClientError, OSError, TimeoutError)
PROGRESS_INTERVAL = 8
PROGRESS_STEP = 15


class ColdLaneFull(Exception):
    """Keep a delivery slot available while all cold slots are occupied."""


class Worker:
    def __init__(self, config: Config, repo: Repository, queue: Queue, bot: Bot, http: ClientSession):
        self.config = config
        self.repo = repo
        self.queue = queue
        self.bot = bot
        self.http = http
        self.spool = config.spool.resolve()
        self.stop = asyncio.Event()
        self.cache = DeliveryCache(queue.redis, repo)
        self.processing = asyncio.Semaphore(config.worker_concurrency)
        self.cold_slots = asyncio.Semaphore(max(1, config.delivery_concurrency - 1))
        self.follower_slots = asyncio.Semaphore(
            max(0, config.delivery_concurrency - config.worker_concurrency - 1)
        )
        self.inflight: dict[str, asyncio.Event] = {}
        self.metrics = Metrics(queue.redis)

    async def guarded(self, job, owner, lang):
        task = asyncio.create_task(self.work(job, owner, lang))
        try:
            while True:
                done, _ = await asyncio.wait([task], timeout=3)
                if done:
                    return task.result()
                if not await self.repo.heartbeat(job.id, owner):
                    current = await self.repo.job(job.id)
                    if current.state in ("success", "failed", "cancelled", "waiting"):
                        return await task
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
        self.metrics.observe("queue", (now() - job.available_at).total_seconds())
        lang = "ru"
        delay = 0.0
        try:
            lang, denial = await self.repo.worker_access(job.user_id, job.platform)
            if denial:
                raise Failure(denial)
            if job.cancel_requested:
                raise Failure(Code.CANCELLED)
            if job.attempt > self.config.max_attempts:
                raise Failure(Code.TIMEOUT)
            remaining = (
                (job.deadline_at - now()).total_seconds() if job.deadline_at else self.config.job_timeout
            )
            if remaining <= 0:
                raise Failure(Code.TIMEOUT)
            async with asyncio.timeout(remaining):
                await self.guarded(job, owner, lang)
            return
        except ColdLaneFull:
            due = await self.repo.retry(job.id, owner, 0.55 + (int(job.id[:2], 16) / 600), deferred=True)
            if due:
                self.metrics.count("cold_deferred")
                await self.schedule(job, due.timestamp())
            else:
                await self.repo.finish(job.id, owner, Code.CANCELLED)
                await self.failure_status(job, lang, Code.CANCELLED)
            return
        except Failure as exc:
            code, delay = exc.code, exc.retry_after
        except TelegramRetryAfter as exc:
            code, delay = Code.UPLOAD, exc.retry_after
        except TelegramForbiddenError:
            code = Code.CANCELLED
        except TelegramEntityTooLarge:
            code = Code.SIZE
        except TelegramBadRequest as exc:
            code = Code.SIZE if "file is too big" in exc.message.lower() else Code.UPLOAD
        except TelegramAPIError:
            code = Code.NETWORK
        except TimeoutError:
            code = Code.TIMEOUT
        except TRANSIENT:
            code = Code.SERVICE
        except Exception as exc:
            log.error("unexpected_worker_error_%s", type(exc).__name__)
            code = Code.PROCESS
        backoff = max(delay, 2**job.attempt)
        time_left = (job.deadline_at - now()).total_seconds() if job.deadline_at else self.config.job_timeout
        if code in RETRYABLE and job.attempt < self.config.max_attempts and time_left > backoff:
            if due := await self.repo.retry(job.id, owner, backoff):
                await self.schedule(job, due.timestamp())
                await self.progress_status(job, lang, "retry")
                return
            code = Code.CANCELLED
        await self.repo.finish(job.id, owner, code)
        if code != Code.CANCELLED:
            self.metrics.outcome(job.platform, False)
        if job.menu_message and job.menu_message != job.status_message:
            await remove_buttons(self.bot, job.user_id, job.menu_message)
        await self.failure_status(job, lang, code)

    async def progress_status(self, job, lang: str, phase: str, *, value: int | None = None):
        await status(
            self.bot,
            job.user_id,
            job.status_message,
            progress(lang, job.id, phase, value=value),
            caption=bool((job.metadata_json or {}).get("caption")),
        )

    async def failure_status(self, job, lang: str, code: Code):
        retry = reformat = False
        if job.status_message and job.url and code in RETRYABLE | {Code.SIZE, Code.FORMAT}:
            with contextlib.suppress(RedisError, OSError, TimeoutError, Failure):
                link = normalize(job.url, self.config.extra_hosts)
                choices = (job.metadata_json or {}).get("choices", [])
                has_alternative = any(choice["key"] != job.output for choice in choices)
                requested = retry_actions(
                    code,
                    can_choose=link.mode == Mode.FORMATS and has_alternative,
                    partial=bool(job.delivered),
                )
                if any(requested):
                    async with asyncio.timeout(0.4):
                        await self.queue.redis.set(
                            f"unmarked:retry:{job.id}",
                            json.dumps(
                                {
                                    "user": job.user_id,
                                    "source": job.url,
                                    "output": job.output,
                                    "retry": requested[0],
                                    "reformat": requested[1],
                                }
                            ),
                            ex=self.config.menu_minutes * 60,
                        )
                    retry, reformat = requested
        await status(
            self.bot,
            job.user_id,
            job.status_message,
            download_error(
                lang, code, job.id, retry=retry, reformat=reformat, limit=self.config.upload_bytes
            ),
            terminal=True,
            caption=bool((job.metadata_json or {}).get("caption")),
        )

    async def schedule(self, job, due: float) -> None:
        with contextlib.suppress(RedisError, OSError, TimeoutError):
            await self.queue.schedule(job.id, due)

    async def work(self, job, owner: str, lang: str) -> None:
        if job.output == "inspect":
            key = self.cache.request_key(job) + ":menu"
            cached = await self.cache.document(key)
            deadline = asyncio.get_running_loop().time() + self.config.inspection_timeout
            while not cached:
                if pending := self.inflight.get(key):
                    await asyncio.wait_for(
                        self.wait_follower(pending), deadline - asyncio.get_running_loop().time()
                    )
                else:
                    async with self.cold_leader(key):
                        async with self.queue.wait_lock(digest(key), self.config.inspection_timeout):
                            cached = await self.cache.document(key)
                            if not cached:
                                await self.process(job, owner, lang)
                                return
                cached = cached or await self.cache.document(key)
            await self.show_menu(job, owner, lang, None, cached)
            return
        started = perf_counter()
        hit = await self.cache.lookup(job)
        self.metrics.observe("cache_lookup", perf_counter() - started)
        if hit and await self.deliver_cached(job, owner, lang, *hit):
            return
        await self.download_or_join(job, owner, lang)

    async def wait_follower(self, pending: asyncio.Event) -> None:
        if self.follower_slots.locked():
            raise ColdLaneFull
        self.metrics.count("coalesced")
        async with self.follower_slots:
            await pending.wait()

    @contextlib.asynccontextmanager
    async def cold_leader(self, key: str):
        if self.cold_slots.locked():
            raise ColdLaneFull
        done = self.inflight[key] = asyncio.Event()
        try:
            async with self.cold_slots:
                yield
        finally:
            self.inflight.pop(key, None)
            done.set()

    async def download_or_join(self, job, owner: str, lang: str) -> None:
        key = self.cache.request_key(job)
        deadline = asyncio.get_running_loop().time() + min(
            self.config.download_timeout + self.config.telegram_timeout, 600
        )
        hit = None
        delay = 0.04
        manual_retry = bool((job.metadata_json or {}).get("manual_retry"))
        while True:
            if hit and await self.deliver_cached(job, owner, lang, *hit):
                return
            if not manual_retry:
                negative = await self.cache.document(key + ":failure")
                if negative and negative.get("error") in (Code.NETWORK, Code.TIMEOUT):
                    raise Failure(Code(negative["error"]))
            if pending := self.inflight.get(key):
                await asyncio.wait_for(
                    self.wait_follower(pending), deadline - asyncio.get_running_loop().time()
                )
            else:
                async with self.cold_leader(key):
                    async with self.queue.lock(digest(key), 50) as acquired:
                        if acquired:
                            hit = await self.cache.lookup(job)
                            if not hit:
                                await self.process(job, owner, lang)
                                return
                            continue
                await asyncio.sleep(delay)
                delay = min(0.25, delay * 2)
            if asyncio.get_running_loop().time() >= deadline:
                raise Failure(Code.TIMEOUT)
            hit = await self.cache.hot(job)

    async def deliver_cached(self, job, owner, lang, media_id, cached) -> bool:
        try:
            await self.deliver(job, owner, cached, None, lang)
        except TelegramBadRequest as exc:
            if not stale_file(exc):
                raise
            await self.cache.invalidate(job, media_id, cached)
            return False
        await self.complete(job, owner, lang, media_id, cached=True)
        return True

    async def process(self, job, owner: str, lang: str) -> None:
        attempt = uuid4().hex
        folder = self.spool / attempt
        endpoint = f"{self.config.processor_url}/attempt/{attempt}"
        try:
            try:
                started = perf_counter()
                async with self.processing:
                    self.metrics.observe("processor_wait", perf_counter() - started)
                    downloading = (
                        None
                        if job.output == "inspect"
                        else asyncio.create_task(self.progress_status(job, lang, "downloading"))
                    )
                    try:
                        result = await self.request(endpoint, folder, job, lang)
                    finally:
                        if downloading:
                            downloading.cancel()
                            await asyncio.gather(downloading, return_exceptions=True)
            except Failure as exc:
                if exc.code in (Code.NETWORK, Code.TIMEOUT) and job.output != "inspect":
                    await self.cache.put(self.cache.request_key(job) + ":failure", {"error": exc.code}, 2)
                raise
            media_id = result["media_id"]
            if job.output == "inspect":
                poster_id = await self.show_menu(job, owner, lang, folder, result)
                menu = {key: result.get(key) for key in ("title", "duration", "choices")}
                menu["poster_id"] = poster_id
                await self.cache.put(self.cache.request_key(job) + ":menu", menu, 90)
                return
            key = self.cache.file_key(job, media_id)
            if cached := await self.repo.cache(key):
                await self.repo.remember_media(job.url, media_id)
                await self.cache.remember(job, media_id, cached, time() + self.config.cache_access_seconds)
                if await self.deliver_cached(job, owner, lang, media_id, cached):
                    return
            await self.deliver(job, owner, result["files"], folder, lang)
            await self.complete(job, owner, lang, media_id, cached=False, cache_key=key)
        finally:
            with contextlib.suppress(ClientError, TimeoutError):
                async with self.http.delete(endpoint, timeout=ClientTimeout(total=5)):
                    pass

    async def request(self, endpoint: str, folder: Path, job, lang: str) -> dict:
        operation_timeout = (
            min(self.config.inspection_timeout, self.config.download_timeout)
            if job.output == "inspect"
            else self.config.download_timeout
        )

        async def fetch():
            async with self.http.post(
                endpoint,
                json={"url": job.url, "output": job.output, "limit": self.config.upload_bytes},
                timeout=ClientTimeout(total=operation_timeout + 9, connect=5, sock_connect=4),
            ) as r:
                r.raise_for_status()
                return await r.json()

        started = perf_counter()
        request = asyncio.create_task(fetch())
        try:
            previous = -PROGRESS_STEP
            preparing = False
            while True:
                done, _ = await asyncio.wait([request], timeout=PROGRESS_INTERVAL)
                if done:
                    result = request.result()
                    for stage, seconds in result.get("timings", {}).items():
                        if isinstance(seconds, (float, int)):
                            self.metrics.observe(stage, seconds)
                    if "error" in result:
                        raise Failure(Code(result["error"]), retry_after=result.get("retry_after", 0))
                    return result
                if job.output == "inspect":
                    continue

                def read_progress():
                    with SpoolInput(folder, "progress", 6).open_checked() as progress:
                        return min(99, max(-1, int(progress.read(6))))

                try:
                    value = await asyncio.to_thread(read_progress)
                except (OSError, ValueError, Failure):
                    continue
                if value == -1 and not preparing:
                    await self.progress_status(job, lang, "preparing")
                    preparing = True
                elif value >= 0 and (preparing or value >= previous + PROGRESS_STEP):
                    await self.progress_status(job, lang, "downloading", value=value)
                    previous = value
                    preparing = False
        finally:
            self.metrics.observe("processor_rpc", perf_counter() - started)
            if not request.done():
                request.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await request

    async def show_menu(self, job, owner, lang, folder, result):
        excluded = (job.metadata_json or {}).get("exclude_format")
        choices = [choice for choice in result["choices"] if choice["key"] != excluded]
        if not choices:
            raise Failure(Code.SIZE if excluded else Code.FORMAT)
        view = format_screen(
            lang,
            job.id,
            result.get("title") or "",
            int(result["duration"]),
            choices,
            self.config.upload_bytes,
        )
        poster = result.get("poster_id")
        if folder and result.get("poster"):
            poster = SpoolInput(folder, result["poster"], 2_000_000)
        message_id = job.status_message
        if message_id is None:
            message = await self.bot.send_message(job.user_id, view.text, parse_mode="HTML")
            message_id = message.message_id
        await self.repo.wait_for_selection(
            job.id,
            owner,
            {"choices": choices},
            message_id,
            verified_media=result.get("media_id") if folder else None,
        )
        try:
            if poster:
                try:
                    edited = await self.bot.edit_message_media(
                        InputMediaPhoto(media=poster, caption=view.text, parse_mode="HTML"),
                        chat_id=job.user_id,
                        message_id=message_id,
                        reply_markup=view.markup,
                        request_timeout=self.config.telegram_control_timeout,
                    )
                    if isinstance(edited, Message) and edited.photo:
                        return edited.photo[-1].file_id
                    return poster if isinstance(poster, str) else None
                except TelegramBadRequest:
                    pass
            await view.edit(
                self.bot, job.user_id, message_id, caption=bool((job.metadata_json or {}).get("caption"))
            )
        except (TelegramAPIError, TimeoutError):
            log.warning("format_menu_edit_failed")
            await self.repo.cancel(job.user_id, job.id)
            await self.failure_status(job, lang, Code.UPLOAD)
        return None

    async def deliver(self, job, owner, items, folder, lang):
        uploading = None
        if folder is not None and job.status_message:
            uploading = asyncio.create_task(self.progress_status(job, lang, "uploading"))
        try:
            await self.deliver_items(job, owner, items, folder, lang)
        finally:
            if uploading:
                uploading.cancel()
                await asyncio.gather(uploading, return_exceptions=True)

    async def deliver_items(self, job, owner, items, folder, lang):
        if len(job.delivered) > len(items):
            raise Failure(Code.UNAVAILABLE)
        for index, item in enumerate(items):
            if index < len(job.delivered):
                if job.delivered[index]["kind"] != item["kind"]:
                    raise Failure(Code.UNAVAILABLE)
                continue
            if folder is not None and item["size"] > self.config.upload_bytes:
                raise Failure(Code.SIZE)
            waiting = perf_counter()
            await self.queue.pace_media(self.cache.namespace, self.config.media_sends_per_second)
            self.metrics.observe("upload_wait", perf_counter() - waiting)
            if not await self.repo.heartbeat(job.id, owner):
                raise Failure(Code.CANCELLED)
            markup = None
            if len(items) == 1 and item.get("kind") == "video" and item.get("has_audio"):
                with contextlib.suppress(RedisError, OSError, TimeoutError):
                    async with asyncio.timeout(0.4):
                        await self.queue.redis.set(
                            f"unmarked:convert:{job.id}",
                            json.dumps({"user": job.user_id, "source": job.url}),
                            ex=self.config.cache_days * 86400,
                        )
                    markup = keyboard([[action(lang, "convert", f"m:{job.id}")]])
            started = perf_counter()
            timings: dict[str, float] = {}
            try:
                caption = tr(lang, "done") if index == len(items) - 1 else None
                _, file_id = await send_item(
                    self.bot,
                    job.user_id,
                    item,
                    folder,
                    self.config.upload_bytes,
                    markup=markup,
                    caption=caption,
                    timings=timings,
                )
            finally:
                self.metrics.observe("upload", perf_counter() - started)
                for stage, elapsed in timings.items():
                    self.metrics.observe(stage, elapsed)
            job.delivered = [*job.delivered, file_id]
            if index < len(items) - 1:
                await self.repo.media_checkpoint(job.id, owner, job.delivered)

    async def complete(self, job, owner, lang, media_id, *, cached, cache_key=None):
        if cached:
            await self.repo.finish_cached(job.id, owner, job.delivered)
        else:
            await self.repo.finish(
                job.id,
                owner,
                media_id=media_id,
                delivered=job.delivered,
                cache_key=cache_key,
            )
        self.metrics.outcome(job.platform, True, cached)
        self.metrics.observe("total", (now() - (job.queued_at or job.created_at)).total_seconds())
        if cache_key:
            files = [{k: v for k, v in item.items() if k != "message_id"} for item in job.delivered]
            await self.cache.remember(job, media_id, files, time() + self.config.cache_access_seconds)
        await erase(self.bot, job.user_id, job.status_message)

    async def consume(self):
        while not self.stop.is_set():
            try:
                item = await self.queue.next()
                if item:
                    await self.run_one(item)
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
                recovered = await self.repo.active_jobs()
                if recovered:
                    await self.queue.publish_batch(recovered)
                else:
                    await self.queue.redis.ping()
                await asyncio.to_thread((Path(tempfile.gettempdir()) / "worker-ready").touch)
                if ticks % 5 == 0:
                    with contextlib.suppress(*TRANSIENT, ValueError):
                        async with self.http.get(
                            f"{self.config.processor_url}/health", timeout=ClientTimeout(total=0.6)
                        ) as response:
                            if response.status == 200:
                                await self.cache.put("unmarked:metrics:processor", await response.json(), 45)
                if ticks % 15 == 0:
                    for job in await self.repo.housekeeping():
                        lang = await self.repo.language(job.user_id)
                        await status(
                            self.bot,
                            job.user_id,
                            job.menu_message,
                            download_error(lang, Code.EXPIRED),
                            fallback_caption=True,
                        )
                ticks += 1
            except TRANSIENT as exc:
                log.warning("dispatch_dependency_%s", type(exc).__name__)
            await asyncio.sleep(4)

    async def promote(self):
        while not self.stop.is_set():
            try:
                await self.queue.promote_due()
            except (RedisError, OSError, TimeoutError):
                await asyncio.sleep(1)
            await asyncio.sleep(0.25)

    async def expire_queued(self):
        while not self.stop.is_set():
            try:
                expired = await self.repo.expire_queued_jobs()
                for job, _ in expired:
                    self.metrics.outcome(job.platform, False)
                with contextlib.suppress(RedisError, OSError, TimeoutError):
                    await self.queue.discard([job.id for job, _ in expired])
                await asyncio.gather(
                    *(
                        status(
                            self.bot,
                            job.user_id,
                            job.status_message,
                            download_error(lang, Code.TIMEOUT),
                            terminal=True,
                            fallback_caption=True,
                        )
                        for job, lang in expired
                    )
                )
            except TRANSIENT as exc:
                log.warning("deadline_cleanup_dependency_%s", type(exc).__name__)
            await asyncio.sleep(4)

    async def run(self):
        broadcaster = Broadcaster(self.config, self.repo, self.queue, self.bot, self.stop)
        stats = asyncio.create_task(self.metrics.run())
        tasks = [asyncio.create_task(self.consume()) for _ in range(self.config.delivery_concurrency)]
        tasks.extend(
            [
                asyncio.create_task(self.dispatch()),
                asyncio.create_task(self.expire_queued()),
                asyncio.create_task(self.promote()),
                asyncio.create_task(broadcaster.run()),
            ]
        )
        try:
            await self.stop.wait()
            _, pending = await asyncio.wait(tasks, timeout=25)
            for task in pending:
                task.cancel()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            stats.cancel()
            await asyncio.gather(stats, return_exceptions=True)


async def main():
    config = Config()
    configure_logging(config.log_level)
    repo, queue, bot = Repository(config), Queue(config.redis_url), bot_for(config)
    async with ClientSession(timeout=ClientTimeout(total=8, connect=4)) as http:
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
