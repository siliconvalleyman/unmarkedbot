import asyncio
import contextlib
import os
import re
import stat
from pathlib import Path

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.methods import SendAudio, SendDocument, SendPhoto, SendVideo
from aiogram.methods.base import TelegramMethod, TelegramType
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputFile, Message

from unmarked.config import Config
from unmarked.errors import Code, Failure
from unmarked.i18n import tr

FILE_NAME = re.compile(r"^(?:media-\d+\.(?:mp4|jpg|m4a|mp3)|thumb-\d+\.jpg|poster\.jpg|progress)$")
MEDIA_METHODS = {SendAudio: "audio", SendDocument: "document", SendPhoto: "photo", SendVideo: "video"}
STATUS_TIMEOUT = 0.8


class TelegramSession(AiohttpSession):
    def __init__(self, config: Config):
        super().__init__(timeout=config.telegram_control_timeout)
        self.upload_timeout = config.telegram_timeout

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,
    ) -> TelegramType:
        if timeout is None and (field := MEDIA_METHODS.get(type(method))):
            if isinstance(getattr(method, field), InputFile):
                timeout = self.upload_timeout
        return await super().make_request(bot, method, timeout)


def bot_for(config: Config) -> Bot:
    if not config.bot_token:
        raise RuntimeError("BOT_TOKEN is required")
    session = TelegramSession(config)
    if config.bot_api_url:
        session.api = TelegramAPIServer.from_base(config.bot_api_url, is_local=False)
    return Bot(config.bot_token, session=session)


def keyboard(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def button(label: str, action: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=label, callback_data=action)


def formats_keyboard(job_id: str, lang: str, choices: list[dict]) -> InlineKeyboardMarkup:
    descriptions = {"2160": "4K", "1440": "2K", "1080": "Full HD", "720": "HD"}
    rows = []
    for choice in choices:
        key = choice["key"]
        label = tr(lang, "audio", format=key.upper()) if key in ("mp3", "m4a") else key + "p"
        if key in descriptions:
            label += " · " + descriptions[key]
        if choice.get("size"):
            label += f" · ~{choice['size'] / 1_000_000:.1f} {tr(lang, 'mb')}"
        rows.append([button(label, f"f:{job_id}:{key}")])
    rows.append([button(tr(lang, "cancel"), f"c:{job_id}")])
    return keyboard(rows)


async def status(bot: Bot, chat: int, message_id: int | None, text: str, *, terminal: bool = False) -> None:
    if message_id:
        with contextlib.suppress(TelegramAPIError, TimeoutError):
            async with asyncio.timeout(bot.session.timeout if terminal else STATUS_TIMEOUT):
                await bot.edit_message_text(text, chat_id=chat, message_id=message_id)


async def erase(bot: Bot, chat: int, message_id: int | None) -> None:
    if message_id:
        with contextlib.suppress(TelegramAPIError, TimeoutError):
            async with asyncio.timeout(STATUS_TIMEOUT):
                await bot.delete_message(chat, message_id)


async def remove_buttons(bot: Bot, chat: int, message_id: int | None) -> None:
    if message_id:
        with contextlib.suppress(TelegramAPIError, TimeoutError):
            async with asyncio.timeout(STATUS_TIMEOUT):
                await bot.edit_message_reply_markup(chat_id=chat, message_id=message_id)


class SpoolInput(InputFile):
    def __init__(self, folder: Path, name: str, limit: int):
        if not FILE_NAME.fullmatch(name):
            raise Failure(Code.PROCESS)
        super().__init__(name, chunk_size=256 * 1024)
        self.folder = folder
        self.name = name
        self.limit = limit

    def open_checked(self):
        fd = None
        directory = None
        try:
            if os.name == "nt":
                path = self.folder / self.name
                if self.folder.is_symlink() or path.is_symlink():
                    raise Failure(Code.PROCESS)
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
            else:
                directory = os.open(self.folder, os.O_DIRECTORY | os.O_NOFOLLOW)
                fd = os.open(self.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            details = os.fstat(fd)
            if not stat.S_ISREG(details.st_mode) or not 0 < details.st_size <= self.limit:
                raise Failure(Code.SIZE)
            output = os.fdopen(fd, "rb")
            fd = None
            return output
        finally:
            if fd is not None:
                os.close(fd)
            if directory is not None:
                os.close(directory)

    async def read(self, bot: Bot):
        opening = asyncio.create_task(asyncio.to_thread(self.open_checked))
        try:
            file = await asyncio.shield(opening)
        except asyncio.CancelledError:
            with contextlib.suppress(OSError, Failure):
                file = await opening
                await asyncio.to_thread(file.close)
            raise
        sent = 0
        try:
            while chunk := await asyncio.to_thread(file.read, self.chunk_size):
                sent += len(chunk)
                if sent > self.limit:
                    raise Failure(Code.SIZE)
                yield chunk
        finally:
            await asyncio.to_thread(file.close)


async def send_item(
    bot: Bot,
    chat: int,
    item: dict,
    folder: Path | None,
    limit: int,
    *,
    markup: InlineKeyboardMarkup | None = None,
) -> tuple[Message, dict]:
    kind = item["kind"]
    value = SpoolInput(folder, item["path"], limit) if folder else item["id"]
    if kind == "video":
        thumb = item.get("thumbnail")
        message = await bot.send_video(
            chat,
            value,
            supports_streaming=True,
            width=item.get("width"),
            height=item.get("height"),
            duration=item.get("duration"),
            thumbnail=SpoolInput(folder, thumb, 200_000) if folder and thumb else None,
            reply_markup=markup,
        )
    elif kind == "photo":
        message = await bot.send_photo(chat, value)
    elif kind == "audio":
        message = await bot.send_audio(chat, value)
    elif kind == "document":
        message = await bot.send_document(chat, value)
    else:
        raise Failure(Code.PROCESS)
    media = message.photo[-1] if message.photo else getattr(message, kind)
    result = {k: item[k] for k in ("kind", "size", "width", "height", "duration", "has_audio") if k in item}
    result["id"] = media.file_id
    result["message_id"] = message.message_id
    return message, result


def stale_file(exc: TelegramBadRequest) -> bool:
    value = exc.message.lower()
    return any(
        part in value
        for part in ("file_id", "file identifier", "file reference", "wrong file", "can't use file")
    )
