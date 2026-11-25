import asyncio
import contextlib
import json
import re
import shutil
from datetime import timedelta

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from redis.exceptions import RedisError
from sqlalchemy import distinct, func, select

from unmarked.broadcast import create_draft
from unmarked.errors import Code, Failure
from unmarked.i18n import BROADCAST_STATES, LANGUAGES, admin_text, tr
from unmarked.interface import Screen, button, home, screen
from unmarked.metrics import performance_summary
from unmarked.models import (
    Advertisement,
    Audit,
    Broadcast,
    History,
    Job,
    Payment,
    Platform,
    Setting,
    Subscription,
    User,
)
from unmarked.repository import now
from unmarked.resources import resources
from unmarked.urls import ADAPTERS

ID = re.compile(r"^[1-9][0-9]{0,18}$")
CHARGE = re.compile(r"^[A-Za-z0-9_+=./:-]{1,255}$")
LIMITS = {"free_daily": (0, 10000), "premium_daily": (1, 10000), "premium_stars": (1, 10000)}
PROMPTS = {name: admin_text(f"prompt_{name}") for name in ("find", "limits", "ad", "broadcast", "refund")}
PLATFORMS = {item.name for item in ADAPTERS} | {"generic"}
router = Router(name="admin")
router.message.filter(F.chat.type == "private")


class AdminState(StatesGroup):
    input = State()
    confirm = State()


def authorized(user_id: int, admins: set[int]) -> bool:
    return user_id in admins


def admin_button(name: str, callback: str):
    return button(admin_text(name), f"a:{callback}")


def admin_view(name: str, body: str = "", rows=None) -> Screen:
    return screen(admin_text(name), body, [*(rows or []), [admin_button("back", "home")]])


def panel() -> Screen:
    sections = (
        ("stats", "server"),
        ("find", "limits"),
        ("platforms", "maintenance"),
        ("ad", "broadcast"),
        ("errors", "refund"),
    )
    rows = [[admin_button(name, name) for name in row] for row in sections]
    rows.append([button(tr("ru", "main_menu"), "a:exit")])
    return screen(admin_text("title"), rows=rows)


async def edit_panel(message: Message, view: Screen):
    if message.bot:
        await view.edit(message.bot, message.chat.id, message.message_id)


async def statistics(repo) -> str:
    timestamp = now()
    async with repo.sessions() as db:
        total = await db.scalar(select(func.count()).select_from(User))
        active = [
            await db.scalar(select(func.count()).select_from(User).where(User.active_at > timestamp - period))
            for period in (timedelta(days=1), timedelta(days=30))
        ]
        new = await db.scalar(
            select(func.count()).select_from(User).where(User.created_at > timestamp - timedelta(days=1))
        )
        outcomes = dict(
            (await db.execute(select(History.outcome, func.count()).group_by(History.outcome))).all()
        )
        platforms = (
            await db.execute(select(History.platform, func.count()).group_by(History.platform))
        ).all()
        hit = (
            await db.scalar(
                select(func.count())
                .select_from(History)
                .where(
                    History.cache_hit.is_(True),
                    History.outcome == "success",
                )
            )
            or 0
        )
        success = int(outcomes.get("success", 0))
        paid_users = select(Subscription.user_id).where(Subscription.expires_at > timestamp)
        premium = await db.scalar(
            select(func.count(distinct(User.id))).where(
                (User.granted_until > timestamp) | User.id.in_(paid_users),
            )
        )
        revenue = await db.scalar(
            select(func.coalesce(func.sum(Payment.amount), 0)).where(
                Payment.refunded_at.is_(None),
            )
        )
    summary = admin_text(
        "stats_body",
        total=total,
        new=new,
        day=active[0],
        month=active[1],
        requests=sum(outcomes.values()),
        success=success,
        failed=outcomes.get("failed", 0),
        hit=100 * hit / max(1, success),
        premium=premium,
        revenue=revenue,
    )
    return summary + (
        "\n\n" + "\n".join(f"{platform} · {count}" for platform, count in platforms) if platforms else ""
    )


@router.message(Command("admin"))
async def open_admin(message: Message, state: FSMContext, config):
    if not message.from_user or not authorized(message.from_user.id, config.admins):
        return
    await state.clear()
    await panel().send(message)


@router.callback_query(F.data.startswith("a:"))
async def actions(query: CallbackQuery, state: FSMContext, config, repo, queue, payments, lang: str):
    user = query.from_user.id
    message = query.message
    if not authorized(user, config.admins) or not isinstance(message, Message) or message.chat.id != user:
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
        if await state.get_state() != AdminState.confirm.state or action[8:] != data.get("nonce"):
            await query.answer(admin_text("expired"))
            return
        await state.clear()
        await apply_change(repo, payments, user, data["change"], data["value"])
        await query.answer(admin_text("applied"))
        await edit_panel(message, panel())
        return
    await state.clear()
    await query.answer()
    if action in PROMPTS:
        await state.set_state(AdminState.input)
        await state.set_data({"action": action})
        await edit_panel(message, admin_view(action, PROMPTS[action]))
    elif action == "stats":
        await edit_panel(message, admin_view(action, await statistics(repo)))
    elif action == "server":
        async with repo.sessions() as db:
            jobs = dict(
                (
                    await db.execute(
                        select(Job.state, func.count())
                        .where(Job.state.in_(("queued", "running", "waiting")))
                        .group_by(Job.state)
                    )
                ).all()
            )
            latest = await db.scalar(select(Broadcast).order_by(Broadcast.created_at.desc()).limit(1))
        free, premium = await queue.counts()
        disk, usage = await asyncio.gather(
            asyncio.to_thread(lambda: shutil.disk_usage(config.spool if config.spool.exists() else ".")),
            asyncio.to_thread(resources),
        )
        text = admin_text(
            "queue_body",
            free=free,
            premium=premium,
            running=jobs.get("running", 0),
            waiting=jobs.get("waiting", 0),
            disk_free=disk.free // 10**6,
            disk_total=disk.total // 10**6,
        )
        if usage.memory is not None and usage.cpu_usec is not None:
            text += "\n" + admin_text("resources", memory=usage.memory // 10**6, cpu=usage.cpu_usec // 10**6)
        if latest:
            text += "\n" + admin_text(
                "broadcast_state",
                state=BROADCAST_STATES.get(latest.state, latest.state),
                delivered=latest.delivered,
                failed=latest.failed,
            )
        with contextlib.suppress(RedisError, OSError, TimeoutError):
            async with asyncio.timeout(1):
                if performance := await performance_summary(queue.redis):
                    text += "\n\n" + performance
                if sample := await queue.redis.get("unmarked:metrics:processor"):
                    media = json.loads(sample)
                    text += "\n\n" + admin_text("processor", active=media["active"], slots=media["slots"])
                    if media.get("memory") is not None and media.get("cpu_usec") is not None:
                        text += "\n" + admin_text(
                            "resources", memory=media["memory"] // 10**6, cpu=media["cpu_usec"] // 10**6
                        )
        await edit_panel(message, admin_view(action, text))
    elif action == "errors":
        async with repo.sessions() as db:
            rows = (
                await db.execute(
                    select(History.created_at, History.platform, History.error)
                    .where(
                        History.error.is_not(None),
                        History.outcome == "failed",
                    )
                    .order_by(History.created_at.desc())
                    .limit(20)
                )
            ).all()
        summary = "\n\n".join(
            f"{date:%d.%m.%Y %H:%M} UTC · {platform}\n{tr('ru', error) if error in Code else admin_text('errors')}"
            for date, platform, error in rows
        )
        await edit_panel(message, admin_view(action, summary or admin_text("none")))
    elif action == "platforms":
        async with repo.sessions() as db:
            values = dict((await db.execute(select(Platform.name, Platform.enabled))).all())
        rows = [
            [button(f"{name} · {admin_text('on' if values.get(name, True) else 'off')}", f"a:toggle:{name}")]
            for name in sorted(PLATFORMS)
        ]
        await edit_panel(message, admin_view(action, admin_text("choose_platform"), rows))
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
    elif action.startswith(("ban:", "unban:", "grant:", "revoke:")):
        change, value = action.split(":", 1)
        if ID.fullmatch(value) and int(value) not in config.admins:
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
    await state.set_data({"change": change, "value": value, "nonce": nonce})
    view = screen(
        admin_text("confirmation"),
        text,
        [[admin_button("confirm", f"confirm:{nonce}"), admin_button("cancel", "abort")]],
    )
    if replace:
        await edit_panel(message, view)
    else:
        await view.send(message)


@router.message(AdminState.input, F.text, ~F.text.startswith("/"))
async def admin_input(message: Message, state: FSMContext, config, repo):
    if not message.from_user or not authorized(message.from_user.id, config.admins):
        return
    action = (await state.get_data()).get("action")
    text = (message.text or "").strip()
    if action == "find":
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
            if user:
                premium = await repo.entitlement(db, user)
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
                [
                    admin_button("grant", f"grant:{user.id}"),
                ],
                [
                    admin_button("revoke", f"revoke:{user.id}"),
                ],
            ]
        await screen(
            admin_text("account", id=user.id),
            admin_text(
                "account_details",
                username=f"@{user.username}" if user.username else "—",
                premium=f"{premium:%d.%m.%Y %H:%M} UTC" if premium else "—",
                credits=user.credits,
            ),
            [*buttons, [admin_button("back", "home")]],
        ).send(message)
    elif action == "limits":
        key, _, raw = text.partition(" ")
        if (
            key not in LIMITS
            or len(raw) > 5
            or not raw.isdecimal()
            or not LIMITS[key][0] <= int(raw) <= LIMITS[key][1]
        ):
            await admin_view(action, PROMPTS[action]).send(message)
            return
        await confirm(
            message, state, "setting", [key, int(raw)], admin_text("setting_confirm", key=key, value=raw)
        )
    elif action == "ad":
        lang, _, value = text.partition(" ")
        if lang not in LANGUAGES or not 1 <= len(value) <= 350:
            await admin_view(action, PROMPTS[action]).send(message)
            return
        await confirm(
            message, state, "ad", [lang, value], admin_text("ad_confirm", lang=LANGUAGES[lang], value=value)
        )
    elif action == "broadcast":
        if not 1 <= len(text) <= 4000:
            await admin_view(action, PROMPTS[action]).send(message)
            return
        draft = await create_draft(repo, message.from_user.id, text)
        await confirm(message, state, "broadcast", draft, f"{admin_text('broadcast_confirm')}\n\n{text}")
    elif action == "refund":
        if not CHARGE.fullmatch(text):
            await admin_view(action, PROMPTS[action]).send(message)
            return
        await confirm(message, state, "refund", text, admin_text("refund_confirm", value=text))


async def upsert_setting(db, key: str, value) -> None:
    from sqlalchemy.dialects.postgresql import insert

    stmt = insert(Setting).values(name=key, value=value)
    await db.execute(stmt.on_conflict_do_update(index_elements=[Setting.name], set_={"value": value}))


async def apply_change(repo, payments, admin: int, change: str, value):
    if not authorized(admin, repo.config.admins):
        raise Failure(Code.BANNED)
    if change == "refund":
        await payments.refund(admin, value)
        return
    async with repo.sessions.begin() as db:
        target = None
        if change == "maintenance":
            await upsert_setting(db, "maintenance", value)
        elif change == "setting":
            from sqlalchemy import text

            await db.execute(text("SELECT pg_advisory_xact_lock(928622)"))
            target, amount = value
            if (
                target == "free_daily"
                and amount > int(await repo.get_setting("premium_daily", db))
                or target == "premium_daily"
                and amount < int(await repo.get_setting("free_daily", db))
            ):
                raise Failure(Code.LIMIT)
            await upsert_setting(db, target, amount)
        elif change == "platform":
            target, enabled = value
            await db.merge(Platform(name=target, enabled=enabled))
        elif change in ("ban", "unban", "grant", "revoke"):
            if value in repo.config.admins:
                raise Failure(Code.RESTRICTED)
            account = await db.get_one(User, value, with_for_update=True)
            target = str(value)
            if change in ("ban", "unban"):
                account.banned = change == "ban"
            elif change == "grant":
                account.granted_until = max(now(), account.granted_until or now()) + timedelta(days=30)
            else:
                account.granted_until = None
        elif change == "ad":
            target, content = value
            existing = await db.scalar(select(Advertisement).where(Advertisement.language == target))
            if existing:
                if content == "-":
                    await db.delete(existing)
                else:
                    existing.text = content
            elif content != "-":
                db.add(Advertisement(language=target, text=content))
        elif change == "broadcast":
            item = await db.get_one(Broadcast, value, with_for_update=True)
            if item.admin_id != admin or item.state != "draft":
                raise Failure(Code.EXPIRED)
            item.state = "queued"
            target = item.id
        else:
            raise Failure(Code.EXPIRED)
        db.add(Audit(admin_id=admin, action=change, target=target))
