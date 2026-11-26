"""Russian-language views over observed operations."""

from time import monotonic

from sqlalchemy import or_, select

from unmarked.analytics import PERIODS, active_users, counts, latency, queue_state, recent_platforms, report
from unmarked.diagnostics import STAGES
from unmarked.errors import Code
from unmarked.i18n import METRIC_LABELS, tr
from unmarked.metrics import performance_summary
from unmarked.models import Job, Platform
from unmarked.repository import now
from unmarked.timing import ENGINE_NAMES
from unmarked.urls import ADAPTERS

PLATFORMS = {item.name for item in ADAPTERS} | {"generic", "direct", "redirect"}
UNAVAILABLE = "недоступно"
STAGE_LABELS = METRIC_LABELS | {
    "admission": "Допуск к обработке",
    "selection": "Выбор формата",
    "coalescing": "Ожидание общей загрузки",
    "processor_capacity": "Слоты медиапроцессора",
    "processor_io": "Рабочие файлы",
    "finalization": "Сохранение результата",
    "child_start": "Запуск дочернего процесса",
    "extractor": "Извлечение медиа",
    "media_validation": "Проверка результата",
}


async def cached(monitor, key, fetch):
    at, value = monitor.cache.get(key, (0, None))
    if at and monotonic() - at < 15:
        return value
    value = await fetch()
    monitor.cache[key] = (monotonic(), value)
    return value


def metric(value, suffix="", digits=1):
    return UNAVAILABLE if value is None else f"{value:.{digits}f}{suffix}"


def ratio(numerator, total):
    return metric(100 * numerator / total if total else None, "%")


def state(value):
    return UNAVAILABLE if value is None else "в норме" if value else "сбой"


def sample_status(row, config):
    if row is None or row.samples < config.admin_alert_min_samples:
        return "мало данных"
    return (
        "сбои"
        if row.failed * 100 >= row.samples * config.admin_alert_failure_percent
        or row.delivery is not None
        and row.delivery >= config.admin_alert_latency_seconds
        else "в норме"
    )


async def overview(repo, monitor):
    users = await cached(monitor, "users", lambda: active_users(repo))
    rows, _ = await cached(monitor, "all", lambda: report(repo, "all"))
    outcomes = counts(rows, "outcome")
    jobs = await cached(monitor, "jobs", lambda: queue_state(repo))
    times = await cached(monitor, "latency", lambda: latency(repo))
    ok, fail = outcomes["success"], outcomes["failed"]
    percentiles = " / ".join(metric(item, " с") for item in (times.percentiles or [None] * 3))
    hits = counts(rows, "cached")[True]
    maintenance, paused = await repo.get_setting("maintenance"), await repo.get_setting("queue_pause")
    service = "обслуживание" if maintenance else "очередь на паузе" if paused else "принимает запросы"
    return (
        f"Сервис · {service}\n"
        f"Время работы бота · {int(monotonic() - monitor.started)} с\n\n"
        f"Пользователи · {users.total} · сегодня +{users.new}\n"
        f"Активны за 1 / 7 / 30 дней · {users.daily} / {users.weekly} / {users.monthly}\n\n"
        f"Запросы · {sum(outcomes.values()) + jobs.running + jobs.pending + jobs.waiting}\n"
        f"Успешно · {ok} · ошибки · {fail} · успех · {ratio(ok, ok + fail)}\n"
        f"В работе · {jobs.running} · в очереди · {jobs.pending}\n"
        f"Доставлено из кэша · {ratio(hits, ok)}\n\n"
        f"Доставка за 24 ч · среднее {metric(times.average, ' с')}\n"
        f"P50 / P95 / P99 · {percentiles}"
    )


async def platforms(repo, monitor):
    recent = await cached(monitor, "recent", lambda: recent_platforms(repo))
    async with repo.sessions() as db:
        enabled = dict((await db.execute(select(Platform.name, Platform.enabled))).all())
    return [
        (name, sample_status(recent.get(name), repo.config) if enabled.get(name, True) else "выключено")
        for name in sorted(PLATFORMS)
    ]


async def platform_view(repo, monitor, name):
    available = dict(await platforms(repo, monitor))[name]
    rows, _ = await cached(monitor, "all", lambda: report(repo, "all"))
    relevant = [row for row in rows if row["platform"] == name]
    outcomes = counts(relevant, "outcome")
    recent = await cached(monitor, "recent", lambda: recent_platforms(repo))
    row = recent.get(name)
    ok, failed = outcomes["success"], outcomes["failed"]
    last = max((item["last_at"] for item in relevant if item["outcome"] == "success"), default=None)
    categories, _ = await cached(monitor, "today", lambda: report(repo, "today"))
    errors = counts([item for item in categories if item["platform"] == name and item["error"]], "error")
    failure_summary = " · ".join(
        f"{tr('ru', label)} ({count})"
        for label, count in sorted(errors.items(), key=lambda item: item[1], reverse=True)[:4]
        if label in Code
    )
    packages = (monitor.latest.get("processor") or {}).get("extractors", {})
    installed = " · ".join(f"{package} {value}" for package, value in sorted(packages.items()))
    last_delivery = f"{last:%d.%m.%Y %H:%M} UTC" if last else UNAVAILABLE
    return (
        f"Статус · {available}\nЗавершено · {sum(outcomes.values())}\n"
        f"Успешно · {ok} · ошибки · {failed} · успех · {ratio(ok, ok + failed)}\n"
        f"Извлечение / скачивание за 1 ч · {metric(row.extraction if row else None, ' с')}"
        f" / {metric(row.download if row else None, ' с')}\n"
        f"Последняя доставка · {last_delivery}\n"
        f"Ошибки сегодня · {failure_summary or 'нет'}\nЗагрузчики · {installed or UNAVAILABLE}"
    )


async def report_view(repo, monitor, period):
    rows, growth = await cached(monitor, period, lambda: report(repo, period))
    outcomes, platforms_, media = (counts(rows, field) for field in ("outcome", "platform", "media"))
    return (
        f"{PERIODS[period]} · UTC\nНовые пользователи · {sum(growth.values())}\n"
        f"Завершено · {sum(outcomes.values())}\nУспешно · {outcomes['success']} · ошибки · {outcomes['failed']}\n"
        f"Отменено · {outcomes['cancelled']} · из кэша · {counts(rows, 'cached')[True]}\n\n"
        "Платформы\n"
        + (" · ".join(f"{k} {v}" for k, v in sorted(platforms_.items())) or "нет данных")
        + "\n\nТипы медиа\n"
        + (" · ".join(f"{k} {v}" for k, v in sorted(media.items()) if k) or "нет данных")
    )


async def queue_view(repo, monitor):
    jobs = await cached(monitor, "jobs", lambda: queue_state(repo))
    workers = monitor.latest.get("workers")
    slots = workers * repo.config.delivery_concurrency if workers is not None else None
    paused = await repo.get_setting("queue_pause")
    async with repo.sessions() as db:
        candidates = (
            await db.execute(
                select(Job.id, Job.platform)
                .where(
                    or_(
                        Job.state == "queued",
                        (Job.state == "running") & or_(Job.lease_until.is_(None), Job.lease_until <= now()),
                    )
                )
                .order_by((Job.state == "running").desc(), Job.available_at)
                .limit(5)
            )
        ).all()
    return (
        f"{'На паузе' if paused else 'Обработка включена'}\n"
        f"Воркеры · {workers if workers is not None else UNAVAILABLE}\n"
        f"В работе · {jobs.running} · занято слотов · {ratio(jobs.running - jobs.stalled, slots)}\n"
        f"Ожидают · {jobs.pending} · выбор формата · {jobs.waiting}\n"
        f"Просроченные аренды · {jobs.stalled}\n"
        f"Ошибки · {jobs.failed} · повторные попытки · {jobs.retries}\n"
        "Задержка очереди доступна в разделе «Производительность».",
        candidates,
        bool(paused),
    )


def diagnostic(history):
    data = history.diagnostics or {}
    stage = str(data.get("stage", ""))
    error = tr("ru", history.error) if history.error in Code else UNAVAILABLE
    elapsed = [
        f"{STAGE_LABELS.get(key, key)} · {value:.3f} с"
        for key, value in data.get("timings", {}).items()
        if key in STAGES and isinstance(value, (int, float))
    ]
    context = []
    http_status = data.get("http_status")
    if type(http_status) is int and 400 <= http_status < 600:
        context.append(f"HTTP · {http_status}")
    engines = data.get("engines")
    if isinstance(engines, list):
        names = [name for name in engines[:8] if isinstance(name, str) and name in ENGINE_NAMES]
        if names:
            context.append("Загрузчики · " + " → ".join(names))
    return (
        f"Запрос · {history.job_id}\n{history.platform} · {history.created_at:%d.%m.%Y %H:%M} UTC\n"
        f"Ошибка · {error}\nЭтап · {STAGE_LABELS.get(stage, UNAVAILABLE)}\n"
        + "\n".join([*context, "", *elapsed])
    )


async def performance(queue, monitor):
    return await cached(monitor, "performance", lambda: performance_summary(queue.redis)) or "Нет измерений."


def server(snapshot):
    disk = snapshot.get("disk")
    processor = snapshot.get("processor") or {}
    storage = (
        f"{disk.used // 10**6} / {disk.total // 10**6} МБ · свободно {disk.free // 10**6} МБ"
        if disk
        else UNAVAILABLE
    )
    active = processor.get("active", UNAVAILABLE)
    workers = snapshot.get("workers")
    uptime = snapshot.get("uptime")
    return (
        f"PostgreSQL · {state(snapshot.get('db'))}\nRedis · {state(snapshot.get('redis'))}\n"
        f"Telegram API · {state(snapshot.get('telegram'))}\n"
        f"Медиапроцессор · {state(processor.get('ready'))}\n"
        f"Слоты обработки заняты · {active}\n"
        f"Дочерние процессы обработки · {processor.get('children', UNAVAILABLE)}\n"
        f"Воркеры с сигналом · {workers if workers is not None else UNAVAILABLE}\n"
        f"Время работы бота · {metric(uptime, ' с', 0)}\n"
        f"FFmpeg / FFprobe · {state(processor.get('ffmpeg'))} / {state(processor.get('ffprobe'))}\n"
        f"Диск · {storage}\n"
        f"ЦП бота / процессора · {metric(snapshot.get('cpu'), '%')} / {metric(processor.get('cpu'), '%')}\n"
        f"ОЗУ бота / процессора · {metric(snapshot.get('memory'), '%')} / {metric(processor.get('memory'), '%')}\n"
        f"Входящий трафик процессора · {metric(processor.get('receive'), ' Б/с', 0)}\n"
        "Задержка цикла событий доступна в разделе «Производительность»."
    )


def configuration(config):
    return (
        f"Слоты доставки на воркер · {config.delivery_concurrency}\n"
        f"Лимит очереди · {config.max_queued_jobs}\n"
        f"Срок задачи · {config.job_timeout} с\n"
        f"Хранение диагностики · {config.retention_days} дн.\n"
        f"Хранение кэша · {config.cache_days} дн.\n"
        f"Проверки · каждые {config.admin_monitor_seconds} с\n"
        f"Telegram · {'локальный API' if config.bot_api_url else 'облачный API'}"
    )
