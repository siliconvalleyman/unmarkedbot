import asyncio
import contextlib
import os
import re
import stat
from pathlib import Path
from time import perf_counter

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.methods import SendAudio, SendDocument, SendMediaGroup, SendPhoto, SendVideo
from aiogram.methods.base import TelegramMethod, TelegramType
from aiogram.types import (
    InlineKeyboardMarkup,
    InputFile,
    InputMediaAudio,
    InputMediaDocument,
    InputMediaLivePhoto,
    InputMediaPhoto,
    InputMediaVideo,
    Message,
)

from unmarked.config import Config
from unmarked.errors import Code, Failure
from unmarked.interface import Screen

FILE_NAME = re.compile(
    r"^(?:media-\d+\.(?:mp4|jpg|png|webp|gif|avif|bmp|m4a|mp3|mka)|thumb-\d+\.jpg|progress)$"
)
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
        if (
            timeout is None
            and isinstance(method, SendMediaGroup)
            and any(isinstance(item.media, InputFile) for item in method.media)
        ):
            timeout = self.upload_timeout
        return await super().make_request(bot, method, timeout)


def bot_for(config: Config) -> Bot:
    if not config.bot_token:
        raise RuntimeError("BOT_TOKEN is required")
    session = TelegramSession(config)
    if config.bot_api_url:
        session.api = TelegramAPIServer.from_base(config.bot_api_url, is_local=False)
    return Bot(config.bot_token, session=session)


async def status(
    bot: Bot,
    chat: int,
    message_id: int | None,
    view: Screen,
    *,
    terminal: bool = False,
    caption: bool = False,
    fallback_caption: bool = False,
) -> None:
    if message_id:
        with contextlib.suppress(TelegramAPIError, TimeoutError):
            async with asyncio.timeout(bot.session.timeout if terminal else STATUS_TIMEOUT):
                try:
                    await view.edit(bot, chat, message_id, caption=caption)
                except TelegramBadRequest as exc:
                    if not (fallback_caption and "no text" in exc.message.lower()):
                        raise
                    await view.edit(bot, chat, message_id, caption=True)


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
    def __init__(self, folder: Path, name: str, limit: int, timings: dict[str, float] | None = None):
        if not FILE_NAME.fullmatch(name):
            raise Failure(Code.PROCESS)
        super().__init__(name, chunk_size=256 * 1024)
        self.folder = folder
        self.name = name
        self.limit = limit
        self.timings = timings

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
            while True:
                started = perf_counter()
                chunk = await asyncio.to_thread(file.read, self.chunk_size)
                if self.timings is not None:
                    self.timings["upload_disk_read"] = (
                        self.timings.get("upload_disk_read", 0.0) + perf_counter() - started
                    )
                if not chunk:
                    break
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
    caption: str | None = None,
    timings: dict[str, float] | None = None,
) -> tuple[Message, dict]:
    kind = item["kind"]
    value = SpoolInput(folder, item["path"], limit, timings) if folder else item["id"]
    if kind == "video":
        thumb = item.get("thumbnail")
        message = await bot.send_video(
            chat,
            value,
            supports_streaming=True,
            width=item.get("width"),
            height=item.get("height"),
            duration=item.get("duration"),
            thumbnail=SpoolInput(folder, thumb, 200_000, timings) if folder and thumb else None,
            caption=caption,
            reply_markup=markup,
        )
    elif kind == "photo":
        message = await bot.send_photo(chat, value, caption=caption)
    elif kind == "audio":
        message = await bot.send_audio(chat, value, caption=caption)
    elif kind == "document":
        message = await bot.send_document(chat, value, caption=caption)
    else:
        raise Failure(Code.PROCESS)
    return message, receipt(message, item)


def receipt(message: Message, item: dict) -> dict:
    kind = item["kind"]
    media = (message.photo[-1] if message.photo else None) if kind == "photo" else getattr(message, kind)
    if media is None:
        raise Failure(Code.UPLOAD)
    result = {k: item[k] for k in ("kind", "size", "width", "height", "duration", "has_audio") if k in item}
    result["id"] = media.file_id
    result["message_id"] = message.message_id
    return result


def group_kind(item: dict) -> str:
    return "visual" if item["kind"] in ("photo", "video") else item["kind"]


async def send_group(
    bot: Bot, chat: int, items: list[dict], folder: Path | None, limit: int, timings: dict[str, float]
) -> list[dict]:
    media: list[
        InputMediaPhoto | InputMediaVideo | InputMediaAudio | InputMediaDocument | InputMediaLivePhoto
    ] = []
    for item in items:
        kind = item["kind"]
        value = SpoolInput(folder, item["path"], limit, timings) if folder else item["id"]
        if kind == "photo":
            media.append(InputMediaPhoto(media=value))
        elif kind == "video":
            thumb = item.get("thumbnail")
            media.append(
                InputMediaVideo(
                    media=value,
                    supports_streaming=True,
                    width=item.get("width"),
                    height=item.get("height"),
                    duration=item.get("duration"),
                    thumbnail=SpoolInput(folder, thumb, 200_000, timings) if folder and thumb else None,
                )
            )
        elif kind == "audio":
            media.append(InputMediaAudio(media=value))
        elif kind == "document":
            media.append(InputMediaDocument(media=value))
        else:
            raise Failure(Code.PROCESS)
    messages = await bot.send_media_group(chat, media)
    if len(messages) != len(items):
        raise Failure(Code.UPLOAD)
    return [receipt(message, item) for message, item in zip(messages, items, strict=True)]


def stale_file(exc: TelegramBadRequest) -> bool:
    value = exc.message.lower()
    return any(
        part in value
        for part in ("file_id", "file identifier", "file reference", "wrong file", "can't use file")
    )
