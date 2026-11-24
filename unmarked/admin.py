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
from unmarked.i18n import LANGUAGES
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
from unmarked.telegram_io import button, keyboard
from unmarked.urls import ADAPTERS

ID = re.compile(r"^[1-9][0-9]{0,18}$")
CHARGE = re.compile(r"^[A-Za-z0-9_+=./:-]{1,255}$")
LIMITS = {"free_daily": (0, 10000), "premium_daily": (1, 10000), "premium_stars": (1, 10000)}
PROMPTS = {
    "find": "Send a Telegram numeric user ID or @username.",
    "limits": "Send a setting and value, for example free_daily 5.\n"
    "Settings: free_daily, premium_daily, premium_stars.",
    "ad": "Send a language and advertisement (up to 350 characters). To remove it, send the language and a dash.",
    "broadcast": "Send the broadcast text (up to 4,000 characters). You’ll see a preview before sending.",
    "refund": "Send the Telegram Stars charge ID. You’ll confirm before the refund is issued.",
}
PLATFORMS = {item.name for item in ADAPTERS} | {"generic"}
router = Router(name="admin")
router.message.filter(F.chat.type == "private")


class AdminState(StatesGroup):
    input = State()
    confirm = State()


def authorized(user_id: int, admins: set[int]) -> bool:
    return user_id in admins


def panel():
    return keyboard(
        [
            [button("Statistics", "a:stats"), button("Queue & server", "a:server")],
            [button("Find user", "a:find"), button("Limits & price", "a:limits")],
            [button("Platforms", "a:platforms"), button("Maintenance", "a:maintenance")],
            [button("Advertisements", "a:ad"), button("Broadcast", "a:broadcast")],
            [button("Sanitized errors", "a:errors"), button("Refund Stars", "a:refund")],
        ]
    )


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
    return (
        f"Users {total} · New in 24h {new}\nActive 24h {active[0]} · 30d {active[1]}\n"
        f"Downloads {sum(outcomes.values())} · Successful {success} · Failed {outcomes.get('failed', 0)}\n"
        f"Cache hit rate {100 * hit / max(1, success):.1f}%\nPremium users {premium} · Net Stars {revenue}\n\n"
        + "\n".join(f"{platform} · {count}" for platform, count in platforms)
    )


@router.message(Command("admin"))
async def open_admin(message: Message, state: FSMContext, config):
    if not message.from_user or not authorized(message.from_user.id, config.admins):
        return
    await state.clear()
    await message.answer("Unmarked Robot administration", reply_markup=panel())


@router.callback_query(F.data.startswith("a:"))
async def actions(query: CallbackQuery, state: FSMContext, config, repo, queue, payments):
    user = query.from_user.id
    message = query.message
    if not authorized(user, config.admins) or not isinstance(message, Message) or message.chat.id != user:
        await query.answer()
        return
    action = (query.data or "")[2:]
    if action == "abort":
        await state.clear()
        await query.answer()
        await message.edit_reply_markup()
        return
    if action.startswith("confirm:"):
        data = await state.get_data()
        if await state.get_state() != AdminState.confirm.state or action[8:] != data.get("nonce"):
            await query.answer("Confirmation expired.")
            return
        await state.clear()
        await query.answer()
        await message.edit_reply_markup()
        await apply_change(repo, payments, user, data["change"], data["value"])
        await message.answer("Applied.", reply_markup=panel())
        return
    await query.answer()
    if action in PROMPTS:
        await state.set_state(AdminState.input)
        await state.set_data({"action": action})
        await message.answer(PROMPTS[action])
    elif action == "stats":
        await message.answer(await statistics(repo))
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
        text = (
            f"Queued FREE {free} · PREMIUM {premium}\nRunning {jobs.get('running', 0)} · "
            f"Awaiting selection {jobs.get('waiting', 0)}\nDisk free {disk.free // 10**6} MB of {disk.total // 10**6} MB"
        )
        if usage.memory is not None and usage.cpu_usec is not None:
            text += f"\nBot container memory {usage.memory // 10**6} MB · CPU time {usage.cpu_usec // 10**6}s"
        if latest:
            text += f"\nBroadcast {latest.state} · Delivered {latest.delivered} · Failed {latest.failed}"
        with contextlib.suppress(RedisError, OSError, TimeoutError):
            async with asyncio.timeout(1):
                if performance := await performance_summary(queue.redis):
                    text += "\n\n" + performance
                if sample := await queue.redis.get("unmarked:metrics:processor"):
                    media = json.loads(sample)
                    text += f"\nMedia processor {media['active']}/{media['slots']} active"
                    if media.get("memory") is not None and media.get("cpu_usec") is not None:
                        text += f" · {media['memory'] // 10**6} MB · CPU time {media['cpu_usec'] // 10**6}s"
        await message.answer(text)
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
        await message.answer(
            "\n".join(f"{date:%Y-%m-%d %H:%M} UTC · {platform} · {error}" for date, platform, error in rows)
            or "No recorded errors."
        )
    elif action == "platforms":
        async with repo.sessions() as db:
            values = dict((await db.execute(select(Platform.name, Platform.enabled))).all())
        await message.answer(
            "Choose a platform to change its status.",
            reply_markup=keyboard(
                [
                    [button(f"{name} · {'On' if values.get(name, True) else 'Off'}", f"a:toggle:{name}")]
                    for name in sorted(PLATFORMS)
                ]
            ),
        )
    elif action == "maintenance":
        enabled = not bool(await repo.get_setting("maintenance"))
        await confirm(
            message, state, "maintenance", enabled, f"Set maintenance mode to {'on' if enabled else 'off'}?"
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
            f"{'Enable' if enabled else 'Disable'} {platform}?",
        )
    elif action.startswith(("ban:", "unban:", "grant:", "revoke:")):
        change, value = action.split(":", 1)
        if ID.fullmatch(value) and int(value) not in config.admins:
            label = {
                "ban": "Ban",
                "unban": "Unban",
                "grant": "Grant 30 days of Premium to",
                "revoke": "Revoke the manually granted Premium for",
            }[change]
            await confirm(message, state, change, int(value), f"{label} user {value}?")


async def confirm(message: Message, state: FSMContext, change: str, value, text: str):
    from uuid import uuid4

    nonce = uuid4().hex[:16]
    await state.set_state(AdminState.confirm)
    await state.set_data({"change": change, "value": value, "nonce": nonce})
    await message.answer(
        text, reply_markup=keyboard([[button("Confirm", f"a:confirm:{nonce}"), button("Cancel", "a:abort")]])
    )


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
            await message.answer("User not found.")
            return
        await state.clear()
        buttons = []
        if user.id not in config.admins:
            buttons = [
                [
                    button(
                        "Unban" if user.banned else "Ban", f"a:{'unban' if user.banned else 'ban'}:{user.id}"
                    )
                ],
                [
                    button("Grant 30 days", f"a:grant:{user.id}"),
                    button("Revoke grant", f"a:revoke:{user.id}"),
                ],
            ]
        await message.answer(
            f"{user.id} · @{user.username or '—'}\nPremium through {premium or '—'}\nCredits {user.credits}",
            reply_markup=keyboard(buttons) if buttons else None,
        )
    elif action == "limits":
        key, _, raw = text.partition(" ")
        if (
            key not in LIMITS
            or len(raw) > 5
            or not raw.isdecimal()
            or not LIMITS[key][0] <= int(raw) <= LIMITS[key][1]
        ):
            await message.answer(PROMPTS[action])
            return
        await confirm(message, state, "setting", [key, int(raw)], f"Set {key} to {raw}?")
    elif action == "ad":
        lang, _, value = text.partition(" ")
        if lang not in LANGUAGES or not 1 <= len(value) <= 350:
            await message.answer(PROMPTS[action])
            return
        await confirm(
            message, state, "ad", [lang, value], f"Apply advertisement for {LANGUAGES[lang]}?\n\n{value}"
        )
    elif action == "broadcast":
        if not 1 <= len(text) <= 4000:
            await message.answer(PROMPTS[action])
            return
        draft = await create_draft(repo, message.from_user.id, text)
        await confirm(
            message, state, "broadcast", draft, f"Send this message to all eligible users?\n\n{text}"
        )
    elif action == "refund":
        if not CHARGE.fullmatch(text):
            await message.answer(PROMPTS[action])
            return
        await confirm(message, state, "refund", text, f"Refund Telegram Stars charge {text}?")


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
