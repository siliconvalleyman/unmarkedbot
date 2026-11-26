import asyncio
import contextlib
import json
import signal
import tempfile
from pathlib import Path
from time import monotonic, perf_counter, time
from uuid import uuid4

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramEntityTooLarge,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiohttp import ClientError, ClientSession, ClientTimeout
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from unmarked.broadcast import Broadcaster
from unmarked.config import Config
from unmarked.delivery_cache import DeliveryCache
from unmarked.diagnostics import CURRENT, Trace, mark
from unmarked.errors import RETRYABLE, Code, Failure, configure_logging, log
from unmarked.interface import (
    action,
    download_error,
    format_screen,
    keyboard,
    media_caption,
    progress,
    retry_actions,
)
from unmarked.metrics import Metrics
from unmarked.monitor import CLEANUP, PROCESSOR, WORKERS
from unmarked.progress import TransferProgress
from unmarked.queue import Queue
from unmarked.repository import Repository, digest, now
from unmarked.telegram_io import (
    SpoolInput,
    bot_for,
    erase,
    group_kind,
    remove_buttons,
    send_group,
    send_item,
    stale_file,
    status,
)
from unmarked.urls import ADAPTERS, Mode, needs_resolution, normalize, shared_cache_allowed

TRANSIENT = (RedisError, SQLAlchemyError, TelegramAPIError, ClientError, OSError, TimeoutError)
PROGRESS_INTERVAL = 8
PROGRESS_STEP = 15
PROVIDERS = {adapter.name for adapter in ADAPTERS}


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
        self.throttled_until: dict[str, float] = {}
        self.metrics = Metrics(queue.redis)
        self.identity = uuid4().hex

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
        trace = Trace()
        token = CURRENT.set(trace)
        try:
            await self.run_attempt(job_id, trace)
        finally:
            CURRENT.reset(token)

    async def run_attempt(self, job_id: str, trace: Trace):
        owner = uuid4().hex
        claimed = await self.repo.claim_for_delivery(job_id, owner)
        if claimed is None:
            return
        job, lang, denial = claimed
        self.metrics.observe("queue", (now() - job.available_at).total_seconds())
        recognition = (job.metadata_json or {}).get("recognition_seconds")
        if isinstance(recognition, (int, float)):
            trace.add("url_parse", recognition)
        delay = 0.0
        try:
            if denial:
                raise Failure(denial)
            if job.cancel_requested:
                raise Failure(Code.CANCELLED)
            mark("queue")
            if job.attempt > self.config.max_attempts:
                raise Failure(Code.TIMEOUT)
            remaining = (
                (job.deadline_at - now()).total_seconds() if job.deadline_at else self.config.job_timeout
            )
            if remaining <= 0:
                raise Failure(Code.TIMEOUT)
            async with asyncio.timeout(remaining):
                mark("normalization")
                started = perf_counter()
                try:
                    link = normalize(job.url, self.config.extra_hosts)
                finally:
                    self.metrics.observe("normalization", perf_counter() - started)
                if needs_resolution(link):
                    mark("short_redirect")
                    started = perf_counter()
                    try:
                        target = await self.resolve(link)
                    finally:
                        self.metrics.observe("short_redirect", perf_counter() - started)
                    lang, denial = await self.repo.worker_access(job.user_id, target.platform)
                    if denial:
                        raise Failure(denial)
                    output = job.output
                    if output in ("auto", "inspect", "m4a"):
                        native = "inspect" if link.mode == Mode.FORMATS else link.mode.value
                        if output == native:
                            output = "inspect" if target.mode == Mode.FORMATS else target.mode.value
                    job = await self.repo.retarget(job.id, owner, target, output)
                if origin := (job.metadata_json or {}).get("source_message"):
                    key = "unmarked:message-media:" + digest(
                        str(job.user_id), str(origin), job.url, job.output
                    )
                    if not await self.queue.redis.set(key, job.id, ex=self.config.job_timeout, nx=True):
                        if await self.queue.redis.get(key) not in (None, job.id):
                            await self.repo.finish(job.id, owner, Code.DUPE)
                            await erase(self.bot, job.user_id, job.status_message)
                            self.metrics.count("duplicate_message_media")
                            return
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
            trace.capture(exc.response())
            if code == Code.RATE and exc.http_status == 429 and job.platform in PROVIDERS:
                self.throttled_until[job.platform] = max(
                    self.throttled_until.get(job.platform, 0.0), monotonic() + max(delay, 2**job.attempt)
                )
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
        backoff = max(delay, 2**job.attempt) + int(job.id[:2], 16) / 512
        time_left = (job.deadline_at - now()).total_seconds() if job.deadline_at else self.config.job_timeout
        if code in RETRYABLE and job.attempt < self.config.max_attempts and time_left > backoff:
            if due := await self.repo.retry(job.id, owner, backoff):
                trace.report(job, "retry", code)
                await self.schedule(job, due.timestamp())
                await self.progress_status(job, lang, "retry")
                return
            code = Code.CANCELLED
        trace.add("total", (now() - (job.queued_at or job.created_at)).total_seconds())
        await self.repo.finish(job.id, owner, code, diagnostics=trace.document())
        trace.report(job, "cancelled" if code == Code.CANCELLED else "failed", code)
        if code != Code.CANCELLED:
            self.metrics.outcome(job.platform, False)
        if job.menu_message and job.menu_message != job.status_message:
            await remove_buttons(self.bot, job.user_id, job.menu_message)
        await self.failure_status(job, lang, code)

    async def resolve(self, link):
        key = "unmarked:redirect:" + digest(link.url)
        cacheable = shared_cache_allowed(link.url, link.platform)
        entry = await self.cache.document(key) if cacheable else None
        target = normalize(entry["url"], self.config.extra_hosts) if entry else None
        if target and not shared_cache_allowed(target.url, target.platform):
            target = None
        fresh = target is None
        if target is None:
            self.check_throttle(link.platform)
            async with self.http.post(
                f"{self.config.processor_url}/resolve",
                json={"url": link.url},
                timeout=ClientTimeout(total=12, connect=3),
            ) as response:
                response.raise_for_status()
                entry = await response.json()
            if "error" in entry:
                raise Failure.from_response(entry)
            target = normalize(entry["url"], self.config.extra_hosts)
        if needs_resolution(target) or link.platform not in ("redirect", target.platform):
            raise Failure(Code.URL)
        if (
            cacheable
            and fresh
            and target.platform != "direct"
            and shared_cache_allowed(target.url, target.platform)
        ):
            await self.cache.put(key, {"url": target.url}, 60)
        return target

    def check_throttle(self, platform: str) -> None:
        if (until := self.throttled_until.get(platform)) is not None:
            remaining = until - monotonic()
            if remaining > 0:
                raise Failure(Code.RATE, retry_after=remaining)
            del self.throttled_until[platform]

    async def progress_status(self, job, lang: str, phase: str, *, transfer: TransferProgress | None = None):
        await status(
            self.bot,
            job.user_id,
            job.status_message,
            progress(lang, job.id, phase, transfer=transfer),
            caption=bool((job.metadata_json or {}).get("caption")),
        )

    async def failure_status(self, job, lang: str, code: Code, *, notify_without_status: bool = False):
        retry = reformat = False
        instant = bool((job.metadata_json or {}).get("instant"))
        if (job.status_message or instant) and job.url and code in RETRYABLE | {Code.SIZE, Code.FORMAT}:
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
        view = download_error(
            lang, code, job.id, retry=retry, reformat=reformat, limit=self.config.upload_bytes
        )
        if (instant or notify_without_status) and job.status_message is None and code != Code.CANCELLED:
            with contextlib.suppress(TelegramAPIError, TimeoutError):
                notice = await self.bot.send_message(
                    job.user_id, view.text, reply_markup=view.markup, parse_mode="HTML"
                )
                if retry or reformat:
                    await self.repo.attach_status(job.id, notice.message_id)
        else:
            await status(
                self.bot,
                job.user_id,
                job.status_message,
                view,
                terminal=True,
                caption=bool((job.metadata_json or {}).get("caption")),
                fallback_caption=True,
            )

    async def schedule(self, job, due: float) -> None:
        with contextlib.suppress(RedisError, OSError, TimeoutError):
            await self.queue.schedule(job.id, due)

    async def work(self, job, owner: str, lang: str) -> None:
        if not shared_cache_allowed(job.url, job.platform):
            if (job.metadata_json or {}).get("instant") and job.status_message is None:
                await self.restore_progress(job, owner, lang)
            async with self.cold_leader(job.id):
                await self.process(job, owner, lang, cacheable=False)
            return
        mark("cache_lookup")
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
            await self.show_menu(job, owner, lang, cached)
            return
        started = perf_counter()
        try:
            hit = await self.cache.lookup(job)
        finally:
            elapsed = perf_counter() - started
            self.metrics.observe("cache_lookup", elapsed)
        self.metrics.observe("cache_hit_lookup" if hit else "cache_miss_lookup", elapsed)
        if (trace := CURRENT.get()) is not None:
            if hit:
                trace.cache_hits += 1
            else:
                trace.cache_misses += 1
        if hit and await self.deliver_cached(job, owner, lang, *hit):
            return
        if (job.metadata_json or {}).get("instant") and job.status_message is None:
            await self.restore_progress(job, owner, lang)
        await self.download_or_join(job, owner, lang)

    async def restore_progress(self, job, owner, lang):
        view = progress(lang, job.id, "processing")
        with contextlib.suppress(TelegramAPIError, TimeoutError):
            async with asyncio.timeout(0.8):
                message = await self.bot.send_message(
                    job.user_id, view.text, reply_markup=view.markup, parse_mode="HTML"
                )
            try:
                if await self.repo.attach_status(job.id, message.message_id, owner=owner):
                    job.status_message = message.message_id
            finally:
                if job.status_message is None:
                    await erase(self.bot, job.user_id, message.message_id)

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
            mark("coalescing")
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

    async def process(self, job, owner: str, lang: str, *, cacheable: bool = True) -> None:
        attempt = uuid4().hex
        folder = self.spool / attempt
        endpoint = f"{self.config.processor_url}/attempt/{attempt}"
        try:
            try:
                mark("processor_wait")
                started = perf_counter()
                async with self.processing:
                    self.metrics.observe("processor_wait", perf_counter() - started)
                    mark("processor_rpc")
                    result = await self.request(endpoint, folder, job, lang)
            except Failure as exc:
                if cacheable and exc.code in (Code.NETWORK, Code.TIMEOUT) and job.output != "inspect":
                    await self.cache.put(self.cache.request_key(job) + ":failure", {"error": exc.code}, 2)
                raise
            mark("media_validation")
            media_id = result["media_id"]
            if job.output == "inspect":
                await self.show_menu(job, owner, lang, result, verified_media=media_id if cacheable else None)
                if cacheable:
                    menu = {field: result.get(field) for field in ("title", "duration", "choices")}
                    await self.cache.put(self.cache.request_key(job) + ":menu", menu, 90)
                return
            key = self.cache.file_key(job, media_id) if cacheable else None
            if key:
                mark("cache_lookup")
                if cached := await self.repo.cache(key):
                    await self.repo.remember_media(job.url, media_id)
                    await self.cache.remember(
                        job, media_id, cached, time() + self.config.cache_access_seconds
                    )
                    if await self.deliver_cached(job, owner, lang, media_id, cached):
                        return
            await self.deliver(job, owner, result["files"], folder, lang)
            await self.complete(job, owner, lang, media_id, cached=False, cache_key=key)
        finally:
            with contextlib.suppress(ClientError, TimeoutError):
                async with self.http.delete(endpoint, timeout=ClientTimeout(total=5)):
                    pass

    async def request(self, endpoint: str, folder: Path, job, lang: str) -> dict:
        self.check_throttle(job.platform)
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
            previous: TransferProgress | None = None
            while True:
                done, _ = await asyncio.wait([request], timeout=PROGRESS_INTERVAL)
                if done:
                    result = request.result()
                    if (trace := CURRENT.get()) is not None:
                        trace.capture(result)
                    timings = result.get("timings", {})
                    self.metrics.transfer("cdn", timings.get("http_payload_bytes"), timings.get("download"))
                    for stage, seconds in timings.items():
                        if isinstance(seconds, (float, int)):
                            self.metrics.observe(stage, seconds)
                    if "error" in result:
                        mark(result.get("stage", "processor_rpc"))
                        raise Failure.from_response(result)
                    return result
                if job.output == "inspect":
                    continue

                def read_progress():
                    with SpoolInput(folder, "progress", 96).open_checked() as sample:
                        return TransferProgress.decode(sample.read(96))

                try:
                    sample = await asyncio.to_thread(read_progress)
                except (OSError, ValueError, Failure):
                    continue
                if request.done() or not sample.changed_since(previous, PROGRESS_STEP):
                    continue
                await self.progress_status(
                    job, lang, "preparing" if sample.preparing else "downloading", transfer=sample
                )
                previous = sample
        finally:
            self.metrics.observe("processor_rpc", perf_counter() - started)
            if not request.done():
                request.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await request

    async def show_menu(self, job, owner, lang, result, *, verified_media=None):
        mark("selection")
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
        )
        message_id = job.status_message
        if message_id is None:
            message = await self.bot.send_message(job.user_id, view.text, parse_mode="HTML")
            message_id = message.message_id
        await self.repo.wait_for_selection(
            job.id,
            owner,
            {
                "choices": choices,
                "caption": bool((job.metadata_json or {}).get("caption")),
                "recognition_seconds": (job.metadata_json or {}).get("recognition_seconds"),
            },
            message_id,
            verified_media=verified_media,
        )
        try:
            await view.edit(
                self.bot, job.user_id, message_id, caption=bool((job.metadata_json or {}).get("caption"))
            )
        except (TelegramAPIError, TimeoutError):
            log.warning("format_menu_edit_failed")
            await self.repo.cancel(job.user_id, job.id)
            await self.failure_status(job, lang, Code.UPLOAD)

    async def deliver(self, job, owner, items, folder, lang):
        mark("upload")
        if (trace := CURRENT.get()) is not None:
            kinds = {item["kind"] for item in items}
            trace.media = next(iter(kinds)) if len(kinds) == 1 else "mixed"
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
        start = len(job.delivered)
        if start > len(items) or any(
            items[index]["kind"] != value["kind"] for index, value in enumerate(job.delivered)
        ):
            raise Failure(Code.UNAVAILABLE)
        index = start
        while index < len(items):
            end = index + 1
            while end < min(index + 10, len(items)) and group_kind(items[end]) == group_kind(items[index]):
                end += 1
            batch = items[index:end]
            if len(batch) > 1:
                try:
                    receipts = await self.deliver_batch(job, owner, batch, folder)
                except TelegramEntityTooLarge:
                    pass
                except TelegramBadRequest as exc:
                    if stale_file(exc):
                        raise
                else:
                    await self.record_delivery(job, owner, receipts, end < len(items))
                    index = end
                    continue
            for item in batch:
                await self.deliver_single(job, owner, item, folder, lang, len(items) == 1)
                index += 1
                if index < len(items):
                    await self.repo.media_checkpoint(job.id, owner, job.delivered)

    async def wait_to_send(self, job, owner, items, folder):
        for item in items:
            if folder is not None and item["size"] > self.config.upload_bytes:
                raise Failure(Code.SIZE)
        waiting = perf_counter()
        await self.queue.pace_media(self.cache.namespace, self.config.media_sends_per_second, len(items))
        self.metrics.observe("upload_wait", perf_counter() - waiting)
        if not await self.repo.heartbeat(job.id, owner):
            raise Failure(Code.CANCELLED)

    @contextlib.contextmanager
    def measure_upload(self, payload_bytes: int = 0):
        started = perf_counter()
        timings: dict[str, float] = {}
        try:
            yield timings
            self.metrics.transfer("telegram", payload_bytes, perf_counter() - started)
        finally:
            elapsed = perf_counter() - started
            self.metrics.observe("upload", elapsed)
            for stage, elapsed in timings.items():
                self.metrics.observe(stage, elapsed)

    async def deliver_batch(self, job, owner, items, folder):
        await self.wait_to_send(job, owner, items, folder)
        with self.measure_upload(sum(item["size"] for item in items) if folder else 0) as timings:
            return await send_group(self.bot, job.user_id, items, folder, self.config.upload_bytes, timings)

    async def record_delivery(self, job, owner, receipts, checkpoint):
        job.delivered = [*job.delivered, *receipts]
        if checkpoint:
            await self.repo.media_checkpoint(job.id, owner, job.delivered)

    async def deliver_single(self, job, owner, item, folder, lang, only):
        await self.wait_to_send(job, owner, [item], folder)
        markup = None
        if only and item["kind"] == "video" and item.get("has_audio"):
            with contextlib.suppress(RedisError, OSError, TimeoutError):
                async with asyncio.timeout(0.4):
                    await self.queue.redis.set(
                        f"unmarked:convert:{job.id}",
                        json.dumps({"user": job.user_id, "source": job.url}),
                        ex=self.config.cache_days * 86400,
                    )
                markup = keyboard([[action(lang, "convert", f"m:{job.id}")]])
        with self.measure_upload(item["size"] if folder else 0) as timings:
            _, receipt = await send_item(
                self.bot,
                job.user_id,
                item,
                folder,
                self.config.upload_bytes,
                markup=markup,
                caption=media_caption(lang, item, job.output) if only else None,
                timings=timings,
            )
        job.delivered = [*job.delivered, receipt]

    async def complete(self, job, owner, lang, media_id, *, cached, cache_key=None):
        mark("finalization")
        trace = CURRENT.get()
        elapsed = (now() - (job.queued_at or job.created_at)).total_seconds()
        if trace is not None:
            trace.add("total", elapsed)
            if cached:
                trace.saved_bytes = sum(item.get("size", 0) or 0 for item in job.delivered)
        received_at = (job.metadata_json or {}).get("received_at")
        if isinstance(received_at, (int, float)):
            delivery = time() - received_at
            if delivery >= 0:
                self.metrics.observe("delivery_e2e", delivery)
                self.metrics.observe("delivery_cached" if cached else "delivery_fresh", delivery)
        diagnostic = trace.document() if trace is not None else None
        if cached:
            await self.repo.finish_cached(job.id, owner, job.delivered, diagnostic)
        else:
            await self.repo.finish(
                job.id,
                owner,
                media_id=media_id,
                delivered=job.delivered,
                cache_key=cache_key,
                diagnostics=diagnostic,
            )
        self.metrics.outcome(job.platform, True, cached)
        if trace is not None:
            trace.report(job, "cached" if cached else "delivered")
        self.metrics.observe("total", elapsed)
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
                if (admin := self.config.admin_user_id) is not None:
                    async with self.queue.redis.pipeline(transaction=False) as pipe:
                        pipe.zadd(WORKERS, {self.identity: time()})
                        pipe.zremrangebyscore(WORKERS, "-inf", time() - 90)
                        pipe.expire(WORKERS, 120)
                        await pipe.execute()
                    if await self.queue.redis.get(CLEANUP) == str(admin):
                        with contextlib.suppress(*TRANSIENT):
                            async with self.http.post(
                                f"{self.config.processor_url}/cleanup", timeout=ClientTimeout(total=8)
                            ) as response:
                                if response.status == 200:
                                    await self.queue.redis.delete(CLEANUP)
                if ticks % 5 == 0:
                    with contextlib.suppress(*TRANSIENT, ValueError):
                        async with self.http.get(
                            f"{self.config.processor_url}/health", timeout=ClientTimeout(total=0.6)
                        ) as response:
                            if response.status in (200, 503):
                                await self.cache.put(PROCESSOR, await response.json(), 45)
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
                        self.failure_status(job, lang, Code.TIMEOUT, notify_without_status=True)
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
