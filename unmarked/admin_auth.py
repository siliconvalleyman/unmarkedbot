"""Fail-closed authorization for Telegram administration."""

import re
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, Update, User

from unmarked.config import Config
from unmarked.errors import Code, Failure

ADMIN_COMMAND = re.compile(r"^\s*/admin(?:@[^\s]+)?(?:\s|$)", re.IGNORECASE)


def is_owner(config: Config, user_id: int) -> bool:
    return type(user_id) is int and user_id == config.admin_user_id


def require_owner(config: Config, user_id: int) -> None:
    if not is_owner(config, user_id):
        raise Failure(Code.BANNED)


def owner_in_private_chat(config: Config, actor: User | None, message: Message) -> bool:
    return (
        actor is not None
        and not actor.is_bot
        and is_owner(config, actor.id)
        and message.chat.type == "private"
        and message.chat.id == actor.id
    )


class AdminAuthorization(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, Update):
            callback = event.callback_query
            message = event.message
            if callback and (callback.data or "").startswith("a:"):
                original = callback.message
                if (
                    not isinstance(original, Message)
                    or not owner_in_private_chat(data["config"], callback.from_user, original)
                    or original.from_user is None
                    or original.from_user.id != data["bot"].id
                    or not original.from_user.is_bot
                    or original.reply_markup is None
                    or not any(
                        button.callback_data == callback.data
                        for row in original.reply_markup.inline_keyboard
                        for button in row
                    )
                ):
                    return None
                data["admin_update"] = True
            elif message and ADMIN_COMMAND.match(message.text or message.caption or ""):
                if not owner_in_private_chat(data["config"], message.from_user, message):
                    return None
                data["admin_update"] = True
        elif isinstance(event, CallbackQuery):
            if not data.get("admin_update"):
                return None
        elif isinstance(event, Message):
            # Admin router message handlers include replies handled through the FSM.
            if not owner_in_private_chat(data["config"], event.from_user, event):
                return None
        return await handler(event, data)
