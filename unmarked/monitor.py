"""Bounded background health sampling and owner incident notifications."""

import asyncio
import contextlib
import json
import shutil
from dataclasses import dataclass
from time import monotonic, time

from aiogram.exceptions import TelegramAPIError
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from unmarked.analytics import pending_count, recent_platforms
from unmarked.errors import log
from unmarked.repository import now
from unmarked.resources import Resources, resources

WORKERS = "unmarked:admin:workers"
PROCESSOR = "unmarked:metrics:processor"
CLEANUP = "unmarked:admin:cleanup"
DEPENDENCY_ERRORS = (TelegramAPIError, SQLAlchemyError, RedisError, OSError, TimeoutError)


def utilization(previous: Resources | None, current: Resources):
    cpu = receive = None
    if previous and (elapsed := current.sampled_at - previous.sampled_at) > 0:
        if previous.cpu_usec is not None and current.cpu_usec is not None:
            cpu = max(0, (current.cpu_usec - previous.cpu_usec) / elapsed / current.cores / 1e4)
        if previous.received_bytes is not None and current.received_bytes is not None:
            receive = max(0, (current.received_bytes - previous.received_bytes) / elapsed)
    memory = (
        100 * current.memory / current.memory_limit
        if current.memory is not None and current.memory_limit
        else None
    )
    return cpu, memory, receive


@dataclass
class Incident:
    samples: int = 0
    delivered: bool = False
    last_sent: float = 0
    pending_recovery: bool = False


class Monitor:
    def __init__(self, config, repo, queue, bot):
        self.config, self.repo, self.queue, self.bot = config, repo, queue, bot
        self.started = monotonic()
        self.previous: Resources | None = None
        self.latest: dict = {}
        self.incidents: dict[str, Incident] = {}
        self.lock = asyncio.Lock()
        self.cache: dict[str, tuple[float, object]] = {}
        self.restored = False

    async def probe(self, operation):
        try:
            async with asyncio.timeout(3):
                return await operation()
        except (*DEPENDENCY_ERRORS, ValueError):
            return None

    async def database(self):
        async with self.repo.engine.connect() as connection:
            return await connection.scalar(text("SELECT 1"))

    async def telegram(self):
        await self.bot.get_me(request_timeout=3)
        return True

    async def worker_state(self):
        redis = self.queue.redis
        async with redis.pipeline(transaction=False) as pipe:
            pipe.zrangebyscore(WORKERS, time() - 45, "+inf")
            pipe.get(PROCESSOR)
            workers, processor = await pipe.execute()
        return len(workers), json.loads(processor) if processor else None

    def disk(self):
        return shutil.disk_usage(self.config.spool if self.config.spool.exists() else ".")

    async def sample(self, *, force=False):
        async with self.lock:
            if self.latest and monotonic() - self.latest["sampled"] < (3 if force else 10):
                return self.latest
            database, telegram, workers, current, disk = await asyncio.gather(
                self.probe(self.database),
                self.probe(self.telegram),
                self.probe(self.worker_state),
                asyncio.to_thread(resources),
                self.probe(lambda: asyncio.to_thread(self.disk)),
            )
            cpu, memory, receive = utilization(self.previous, current)
            self.previous = current
            self.latest = {
                "db": database == 1,
                "telegram": telegram is True,
                "redis": workers is not None,
                "workers": workers[0] if workers else None,
                "processor": workers[1] if workers else None,
                "disk": disk,
                "cpu": cpu,
                "memory": memory,
                "receive": receive,
                "uptime": int(monotonic() - self.started),
                "sampled": monotonic(),
            }
            return self.latest

    async def conditions(self, snapshot):
        config = self.config
        status = {
            "PostgreSQL": (not snapshot["db"], "Проверьте доступность базы данных."),
            "Redis": (not snapshot["redis"], "Проверьте доступность Redis."),
            "Telegram API": (not snapshot["telegram"], "Проверьте сеть и состояние Telegram API."),
            "Воркеры": (
                snapshot["workers"] == 0 if snapshot["workers"] is not None else None,
                "Нет свежих сигналов. Проверьте процесс воркера.",
            ),
            "Медиапроцессор": (
                snapshot["processor"] is None if snapshot["redis"] else None,
                "Проверьте медиапроцессор и связь с воркером.",
            ),
            "Диск": (
                snapshot["disk"].free < config.admin_alert_disk_mb * 1_000_000 if snapshot["disk"] else None,
                "Проверьте свободное место на томе временных файлов.",
            ),
        }
        processor = snapshot["processor"] or {}
        for resource, label in (("cpu", "ЦП"), ("memory", "ОЗУ")):
            readings = [value for value in (snapshot[resource], processor.get(resource)) if value is not None]
            status[label] = (
                max(readings) >= config.admin_alert_resource_percent if readings else None,
                "Проверьте нагрузку и лимиты контейнеров.",
            )
        queue, platforms, paused = await asyncio.gather(
            self.probe(lambda: pending_count(self.repo)),
            self.probe(lambda: recent_platforms(self.repo)),
            self.probe(lambda: self.repo.get_setting("queue_pause")),
        )
        status["Очередь"] = (
            queue >= config.admin_alert_queue_size and not paused if queue is not None else None,
            f"Ожидают обработки: {queue}." if queue is not None else "",
        )
        if platforms is not None:
            known = set(platforms)
            known.update(key.split(" / ", 1)[1] for key in self.incidents if " / " in key)
            for name in sorted(known):
                row = platforms.get(name)
                status[f"Ошибки / {name}"] = (
                    row.failed * 100 >= config.admin_alert_failure_percent * row.samples
                    if row and row.samples >= config.admin_alert_min_samples
                    else None,
                    f"Сбойных запросов: {row.failed} из {row.samples}. Откройте раздел «Ошибки»."
                    if row
                    else "",
                )
                status[f"Извлечение / {name}"] = (
                    (row.extraction_errors if row else 0) >= config.admin_alert_min_samples,
                    "Проверьте категорию ошибки и версию загрузчика.",
                )
                status[f"Задержка / {name}"] = (
                    row.delivery >= config.admin_alert_latency_seconds
                    if row and row.samples >= config.admin_alert_min_samples and row.delivery is not None
                    else None,
                    f"Средняя полная доставка: {row.delivery:.1f} с."
                    if row and row.delivery is not None
                    else "",
                )
        return status

    async def notify(self, key, failed, detail):
        if failed is None:
            return
        state = self.incidents.setdefault(key, Incident())
        state.samples = state.samples + 1 if failed else 0
        if failed and state.delivered:
            return
        if failed:
            if state.samples < 2 or time() - state.last_sent < self.config.admin_alert_cooldown:
                return
            heading = "Инцидент · высокий приоритет"
            state.pending_recovery = True
        elif state.delivered or state.pending_recovery:
            heading = "Восстановление · информационное"
            detail = "Проверка снова проходит."
        else:
            return
        owner = next(iter(self.config.admins), None)
        if owner is None:
            return
        try:
            await self.bot.send_message(
                owner, f"{heading}\n{key}\n{now():%d.%m.%Y %H:%M:%S} UTC\n{detail}", request_timeout=3
            )
        except DEPENDENCY_ERRORS:
            return
        state.delivered = failed
        state.last_sent = time()
        state.pending_recovery = failed
        await self.probe(
            lambda: self.queue.redis.hset(
                "unmarked:admin:incidents",
                key,
                json.dumps({"delivered": failed, "last_sent": state.last_sent}),
            )
        )

    async def restore(self):
        rows = await self.probe(lambda: self.queue.redis.hgetall("unmarked:admin:incidents"))
        if rows is not None:
            for key, raw in rows.items():
                with contextlib.suppress(ValueError, TypeError):
                    self.incidents.setdefault(key, Incident(**json.loads(raw)))
            self.restored = True

    async def run(self):
        while True:
            try:
                if not self.restored:
                    await self.restore()
                snapshot = await self.sample()
                for key, (failed, detail) in (await self.conditions(snapshot)).items():
                    await self.notify(key, failed, detail)
            except DEPENDENCY_ERRORS as exc:
                log.warning("admin_monitor_%s", type(exc).__name__)
            await asyncio.sleep(self.config.admin_monitor_seconds)
