import asyncio
import json
import re

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from unmarked import admin_views as views
from unmarked.admin_controls import cache_state, control
from unmarked.analytics import PERIODS, active_users, csv_report, report
from unmarked.broadcast import create_draft
from unmarked.errors import Code, Failure, log
from unmarked.i18n import admin_text
from unmarked.interface import Screen, button, home, screen
from unmarked.models import Audit, Broadcast, History, Platform, Setting, User
from unmarked.urls import normalize

ID = re.compile(r"^[1-9][0-9]{0,18}$")
PROMPTS = {name: admin_text(f"prompt_{name}") for name in ("find", "broadcast")}
PLATFORMS = views.PLATFORMS
REQUEST = re.compile(r"^[0-9a-f]{32}$")
CONTROLS = {
    "pause_queue": "Приостановить новые задачи",
    "resume_queue": "Возобновить очередь",
    "recover_queue": "Вернуть задачи с истёкшей арендой",
    "purge_cache": "Удалить просроченные записи",
    "invalid_cache": "Удалить повреждённые записи",
    "cleanup": "Убрать оставшиеся временные файлы",
    "cancel_job": "Отменить задачу",
    "retry_job": "Повторить доставку пользователю",
}
SECTIONS = {
    "stats": "Обзор",
    "users": "Пользователи",
    "downloads": "Загрузки",
    "platforms": "Платформы",
    "performance": "Производительность",
    "queue": "Очередь задач",
    "cache": "Кэш",
    "errors": "Ошибки",
    "server": "Состояние сервера",
    "alerts": "Уведомления",
    "service": "Управление сервисом",
}
router = Router(name="admin")
router.message.filter(F.chat.type == "private")


class AdminState(StatesGroup):
    input = State()
    confirm = State()


def authorized(user_id: int, admins: set[int]) -> bool:
    return user_id in admins


def admin_button(name: str, callback: str):
    return button(SECTIONS[name] if name in SECTIONS else admin_text(name), f"a:{callback}")


def admin_view(name: str, body: str = "", rows=None, *, refresh: str | None = None) -> Screen:
    nav = [admin_button("back", "home")]
    if refresh:
        nav.insert(0, button("Обновить", f"a:{refresh}"))
    return screen(SECTIONS[name] if name in SECTIONS else admin_text(name), body, [*(rows or []), nav])


def panel() -> Screen:
    sections = list(SECTIONS)
    rows = [[admin_button(name, name) for name in sections[i : i + 2]] for i in range(0, len(sections), 2)]
    return screen(admin_text("title"), rows=rows)


async def edit_panel(message: Message, view: Screen):
    if message.bot:
        await view.edit(message.bot, message.chat.id, message.message_id)


@router.message(Command("admin"))
async def open_admin(message: Message, state: FSMContext, config, repo):
    if not message.from_user or not authorized(message.from_user.id, config.admins):
        return
    await state.clear()
    try:
        async with repo.sessions.begin() as db:
            db.add(Audit(admin_id=message.from_user.id, action="open_admin"))
    except (SQLAlchemyError, OSError, TimeoutError):
        log.warning("admin_open_audit_unavailable")
    await panel().send(message)


@router.callback_query(F.data.startswith("a:"))
async def actions(query: CallbackQuery, state: FSMContext, config, repo, queue, monitor, lang: str):
    user = query.from_user.id
    message = query.message
    if (
        not authorized(user, config.admins)
        or not isinstance(message, Message)
        or message.chat.id != user
        or message.chat.type != "private"
    ):
        await query.answer()
        return
    action = (query.data or "")[2:]
    if action in ("home", "abort", "exit"):
        await state.clear()
        await query.answer()
        await edit_panel(message, home(lang) if action == "exit" else panel())
        return
    if action.startswith("confirm:"):
        data = await state.get_data()
        if (
            await state.get_state() != AdminState.confirm.state
            or action[8:] != data.get("nonce")
            or message.message_id != data.get("message_id")
        ):
            await query.answer(admin_text("expired"))
            return
        await state.clear()
        await query.answer()
        try:
            if data["change"] in CONTROLS:
                await control(repo, queue, user, data["change"], data["value"])
            else:
                await apply_change(repo, user, data["change"], data["value"])
        except Failure as exc:
            await edit_panel(message, admin_view("service", f"Действие недоступно · {exc.code.value}"))
            return
        monitor.cache.clear()
        result = "Очистка поставлена в очередь." if data["change"] == "cleanup" else admin_text("applied")
        await edit_panel(message, admin_view("service", result))
        return
    await state.clear()
    await query.answer()
    if action in PROMPTS:
        await state.set_state(AdminState.input)
        await state.set_data({"action": action})
        await edit_panel(message, admin_view(action, PROMPTS[action]))
    elif action == "stats":
        await edit_panel(message, admin_view(action, await views.overview(repo, monitor), refresh=action))
    elif action == "users":
        users = await views.cached(monitor, "users", lambda: active_users(repo))
        await edit_panel(
            message,
            admin_view(
                action,
                f"Всего · {users.total} · сегодня +{users.new}\n"
                f"Активны за 1 / 7 / 30 дней · {users.daily} / {users.weekly} / {users.monthly}",
                [[admin_button("find", "find")]],
                refresh=action,
            ),
        )
    elif action == "server" or action == "health":
        snapshot = await monitor.sample(force=True) if action == "health" else monitor.latest
        await edit_panel(
            message,
            admin_view(
                "server", views.server(snapshot), [[button("Проверить сейчас", "a:health")]], refresh="server"
            ),
        )
    elif action == "performance":
        await edit_panel(message, admin_view(action, await views.performance(queue, monitor), refresh=action))
    elif action == "errors":
        async with repo.sessions() as db:
            rows = (
                await db.scalars(
                    select(History)
                    .where(History.outcome == "failed")
                    .order_by(History.created_at.desc())
                    .limit(12)
                )
            ).all()
        keys = [
            [
                button(
                    f"{row.created_at:%d.%m %H:%M} · {row.platform} · {row.job_id[:8]}",
                    f"a:diagnostic:{row.job_id}",
                )
            ]
            for row in rows
        ]
        await edit_panel(
            message,
            admin_view(action, "Последние сбои · UTC" if rows else admin_text("none"), keys, refresh=action),
        )
    elif action.startswith("diagnostic:") and REQUEST.fullmatch(request_id := action.split(":", 1)[1]):
        async with repo.sessions() as db:
            history = await db.get(History, request_id)
        if history is None or history.outcome != "failed":
            await edit_panel(message, admin_view("errors", "Диагностика уже недоступна."))
            return
        raw = await queue.redis.get(f"unmarked:retry:{request_id}")
        rows = [[admin_button("errors", "errors")]]
        if raw and json.loads(raw).get("retry"):
            rows.insert(0, [button(CONTROLS["retry_job"], f"a:control:retry_job:{request_id}")])
        await edit_panel(message, admin_view("errors", views.diagnostic(history), rows))
    elif action == "platforms":
        rows = [
            [button(f"{name} · {status}", f"a:platform:{name}")]
            for name, status in await views.platforms(repo, monitor)
        ]
        await edit_panel(
            message, admin_view(action, "Статусы по данным за последний час.", rows, refresh=action)
        )
    elif action.startswith(("platform:", "test:")) and (name := action.split(":", 1)[1]) in PLATFORMS:
        body = await views.platform_view(repo, monitor, name)
        if action.startswith("test:"):
            body += "\n\nОтправьте публичную ссылку этой платформы для пробной загрузки в этот чат."
            await state.set_state(AdminState.input)
            await state.set_data({"action": "probe", "platform": name})
        await edit_panel(
            message,
            screen(
                name,
                body,
                [
                    [
                        button("Пробная загрузка", f"a:test:{name}"),
                        button("Изменить доступ", f"a:toggle:{name}"),
                    ],
                    [admin_button("platforms", "platforms"), admin_button("back", "home")],
                ],
            ),
        )
    elif action == "downloads" or action.split(":", 1)[0] in ("period", "csv"):
        period = "today" if action == "downloads" else action.split(":", 1)[-1]
        if period not in PERIODS:
            return
        if action.startswith("csv:"):
            rows, growth = await views.cached(monitor, period, lambda: report(repo, period))
            async with repo.sessions.begin() as db:
                db.add(Audit(admin_id=user, action="download_csv", target=period))
            payload = await asyncio.to_thread(csv_report, rows, growth)
            await message.answer_document(BufferedInputFile(payload, f"unmarked-{period}.csv"))
            return
        periods = [button(label, f"a:period:{key}") for key, label in PERIODS.items()]
        await edit_panel(
            message,
            admin_view(
                "downloads",
                await views.report_view(repo, monitor, period),
                [
                    periods[:3],
                    periods[3:],
                    [button("Скачать CSV", f"a:csv:{period}")],
                ],
                refresh=f"period:{period}",
            ),
        )
    elif action == "queue":
        body, candidates, paused = await views.queue_view(repo, monitor)
        toggle = "resume_queue" if paused else "pause_queue"
        rows = [
            [button(CONTROLS[toggle], f"a:control:{toggle}")],
            [button(CONTROLS["recover_queue"], "a:control:recover_queue")],
        ]
        rows.extend(
            [button(f"Отменить · {platform} · {key[:8]}", f"a:control:cancel_job:{key}")]
            for key, platform in candidates
        )
        await edit_panel(message, admin_view(action, body, rows, refresh=action))
    elif action == "cache":
        cache, use = await views.cached(monitor, "cache", lambda: cache_state(repo))
        estimate = (
            max(0, use.cold - use.warm) * use.saved_count
            if use.cold is not None and use.warm is not None
            else None
        )
        probes = use.hits + use.misses
        body = (
            f"Медиа · {cache.entries} · Telegram File ID · {cache.file_ids}\n"
            f"Просрочены · {cache.expired} · повреждены · {cache.invalid}\n"
            f"Размер таблиц и индексов · {cache.bytes / 10**6:.2f} МБ\n\n"
            f"Первичные поиски за 24 ч, успешные доставки · {probes}\n"
            f"Попадания · {views.ratio(use.hits, probes)} · промахи · {views.ratio(use.misses, probes)}\n"
            f"Объём повторно использованных файлов · {use.bandwidth / 10**6:.2f} МБ\n"
            f"Оценка экономии времени · {views.metric(estimate, ' с')}"
        )
        await edit_panel(
            message,
            admin_view(
                action,
                body,
                [[button(CONTROLS[key], f"a:control:{key}")] for key in ("purge_cache", "invalid_cache")],
                refresh=action,
            ),
        )
    elif action == "alerts":
        active = [name for name, incident in sorted(monitor.incidents.items()) if incident.delivered]
        await edit_panel(
            message, admin_view(action, "\n".join(active) or "Открытых инцидентов нет.", refresh=action)
        )
    elif action == "service":
        maintenance = bool(await repo.get_setting("maintenance"))
        body = f"Обслуживание · {'включено' if maintenance else 'выключено'}\n\n" + views.configuration(
            config
        )
        await edit_panel(
            message,
            admin_view(
                action,
                body,
                [
                    [admin_button("maintenance", "maintenance"), admin_button("broadcast", "broadcast")],
                    [
                        button(CONTROLS["cleanup"], "a:control:cleanup"),
                        button("Проверить сервисы", "a:health"),
                    ],
                ],
                refresh=action,
            ),
        )
    elif action.startswith("control:"):
        parts = action.split(":")
        command = parts[1]
        target = parts[2] if len(parts) == 3 else None
        if command not in CONTROLS or len(parts) > 3:
            return
        if command in ("cancel_job", "retry_job"):
            if not target or not REQUEST.fullmatch(target):
                return
        elif target is not None:
            return
        prompt = CONTROLS[command] + (f" {target}" if target else "") + "?"
        await confirm(message, state, command, target, prompt, replace=True)
    elif action == "maintenance":
        enabled = not bool(await repo.get_setting("maintenance"))
        await confirm(
            message,
            state,
            "maintenance",
            enabled,
            admin_text("maintenance_confirm", action=admin_text("on_verb" if enabled else "off_verb")),
            replace=True,
        )
    elif action.startswith("toggle:") and (platform := action[7:]) in PLATFORMS:
        async with repo.sessions() as db:
            row = await db.get(Platform, platform)
        enabled = bool(row and not row.enabled)
        await confirm(
            message,
            state,
            "platform",
            [platform, enabled],
            admin_text(
                "platform_confirm", action=admin_text("on_verb" if enabled else "off_verb"), platform=platform
            ),
            replace=True,
        )
    elif action.startswith(("ban:", "unban:")):
        change, value = action.split(":", 1)
        if ID.fullmatch(value) and int(value) <= 2**63 - 1 and int(value) not in config.admins:
            await confirm(
                message,
                state,
                change,
                int(value),
                admin_text("account_confirm", action=admin_text(change), user=value),
                replace=True,
            )


async def confirm(
    message: Message, state: FSMContext, change: str, value, text: str, *, replace: bool = False
):
    from uuid import uuid4

    nonce = uuid4().hex[:16]
    await state.set_state(AdminState.confirm)
    view = screen(
        admin_text("confirmation"),
        text,
        [[admin_button("confirm", f"confirm:{nonce}"), admin_button("cancel", "abort")]],
    )
    if replace:
        await edit_panel(message, view)
        destination = message
    else:
        destination = await view.send(message)
    await state.set_data(
        {"change": change, "value": value, "nonce": nonce, "message_id": destination.message_id}
    )


@router.message(AdminState.input, F.text, ~F.text.startswith("/"))
async def admin_input(message: Message, state: FSMContext, config, repo, queue):
    if not message.from_user or not authorized(message.from_user.id, config.admins):
        return
    data = await state.get_data()
    action = data.get("action")
    text = (message.text or "").strip()
    if action == "probe":
        try:
            link = normalize(text, config.extra_hosts)
            if link.platform != data["platform"]:
                raise Failure(Code.PLATFORM)
            async with queue.admission(config.max_queued_jobs):
                job = await repo.submit(
                    message.from_user.id,
                    link,
                    None,
                    audit=Audit(admin_id=message.from_user.id, action="platform_probe", target=link.platform),
                )
                # PostgreSQL dispatch recovers this job if Redis publication fails.
                await queue.publish(job.id)
        except Failure:
            await admin_view(
                "platforms", "Проверьте платформу, публичность ссылки и доступность загрузок."
            ).send(message)
            return
        await state.clear()
        await admin_view("platforms", f"Проверка поставлена в очередь. Запрос · {job.id}").send(message)
    elif action == "find":
        async with repo.sessions() as db:
            if ID.fullmatch(text) and int(text) <= 2**63 - 1:
                user = await db.get(User, int(text))
            elif re.fullmatch(r"@?[A-Za-z0-9_]{3,32}", text):
                user = await db.scalar(
                    select(User)
                    .where(
                        func.lower(User.username) == text.lstrip("@").lower(),
                    )
                    .order_by(User.active_at.desc())
                    .limit(1)
                )
            else:
                user = None
        if not user:
            await admin_view(action, admin_text("not_found")).send(message)
            return
        await state.clear()
        buttons = []
        if user.id not in config.admins:
            buttons = [
                [
                    button(
                        admin_text("unban" if user.banned else "ban"),
                        f"a:{'unban' if user.banned else 'ban'}:{user.id}",
                    )
                ],
            ]
        await screen(
            admin_text("account", id=user.id),
            admin_text(
                "account_details",
                username=f"@{user.username}" if user.username else "—",
                state=admin_text("restricted" if user.banned else "available"),
            ),
            [*buttons, [admin_button("back", "home")]],
        ).send(message)
    elif action == "broadcast":
        if not 1 <= len(text) <= 4000:
            await admin_view(action, PROMPTS[action]).send(message)
            return
        draft = await create_draft(repo, message.from_user.id, text)
        await confirm(message, state, "broadcast", draft, f"{admin_text('broadcast_confirm')}\n\n{text}")


async def upsert_setting(db, key: str, value) -> None:
    from sqlalchemy.dialects.postgresql import insert

    stmt = insert(Setting).values(name=key, value=value)
    await db.execute(stmt.on_conflict_do_update(index_elements=[Setting.name], set_={"value": value}))


async def apply_change(repo, admin: int, change: str, value):
    if not authorized(admin, repo.config.admins):
        raise Failure(Code.BANNED)
    async with repo.sessions.begin() as db:
        target = None
        if change == "maintenance":
            await upsert_setting(db, "maintenance", value)
        elif change == "platform":
            target, enabled = value
            if target not in PLATFORMS:
                raise Failure(Code.EXPIRED)
            await db.merge(Platform(name=target, enabled=enabled))
        elif change in ("ban", "unban"):
            if value in repo.config.admins:
                raise Failure(Code.RESTRICTED)
            account = await db.get_one(User, value, with_for_update=True)
            target = str(value)
            account.banned = change == "ban"
        elif change == "broadcast":
            item = await db.get_one(Broadcast, value, with_for_update=True)
            if item.admin_id != admin or item.state != "draft":
                raise Failure(Code.EXPIRED)
            item.state = "queued"
            target = item.id
        else:
            raise Failure(Code.EXPIRED)
        db.add(Audit(admin_id=admin, action=change, target=target))
