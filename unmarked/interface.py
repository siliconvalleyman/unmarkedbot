from dataclasses import dataclass
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message

from unmarked.config import Config
from unmarked.errors import RETRYABLE, Code
from unmarked.formats import is_audio_output
from unmarked.i18n import LANGUAGES, tr
from unmarked.progress import TransferProgress

BRAND = "Unmarked Robot"
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
REFORMAT = {Code.SIZE, Code.FORMAT, Code.DISK}
SECTIONS = ("help", "terms", "privacy", "support", "language", "profile", "settings")


def button(label: str, action: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=label, callback_data=action)


def keyboard(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def action(lang: str, label: str, data: str) -> InlineKeyboardButton:
    return button(tr(lang, label), data)


@dataclass(frozen=True, slots=True)
class Screen:
    text: str
    markup: InlineKeyboardMarkup | None = None

    async def send(self, message: Message) -> Message:
        return await message.answer(
            self.text, parse_mode="HTML", link_preview_options=NO_PREVIEW, reply_markup=self.markup
        )

    async def edit(self, bot: Bot, chat_id: int, message_id: int, *, caption: bool = False):
        try:
            if caption:
                return await bot.edit_message_caption(
                    caption=self.text,
                    chat_id=chat_id,
                    message_id=message_id,
                    parse_mode="HTML",
                    reply_markup=self.markup,
                )
            return await bot.edit_message_text(
                self.text,
                chat_id=chat_id,
                message_id=message_id,
                parse_mode="HTML",
                link_preview_options=NO_PREVIEW,
                reply_markup=self.markup,
            )
        except TelegramBadRequest as exc:
            if "message is not modified" not in exc.message.lower():
                raise
            return None


def screen(title: str, body: str = "", rows: list[list[InlineKeyboardButton]] | None = None) -> Screen:
    return Screen(
        f"<b>{escape(title)}</b>" + (f"\n\n{escape(body)}" if body else ""),
        keyboard(rows) if rows else None,
    )


def home(lang: str) -> Screen:
    return screen(BRAND, tr(lang, "start"))


def languages(lang: str) -> Screen:
    return screen(
        tr(lang, "language_title"),
        rows=[
            [button(label + (" ✓" if code == lang else ""), f"l:{code}") for code, label in LANGUAGES.items()]
        ],
    )


def section(name: str, lang: str, config: Config) -> Screen:
    if name == "home":
        return home(lang)
    if name in ("settings", "language"):
        return languages(lang)
    if name == "profile":
        return screen(tr(lang, "profile_title"), tr(lang, "profile", size=config.upload_bytes // 1_000_000))
    if name == "support":
        contact = config.support_contact
        return screen(
            tr(lang, "support_title"),
            tr(lang, "support", contact=contact) if contact else tr(lang, "no_support"),
        )
    rows = [[action(lang, "support_title", "n:support")]] if name == "help" else None
    return screen(tr(lang, name + "_title"), tr(lang, name, days=config.retention_days), rows)


def progress(lang: str, job_id: str, phase: str, *, transfer: TransferProgress | None = None) -> Screen:
    parts = []
    if transfer and transfer.percent is not None:
        parts.append(f"{transfer.percent}%")
    if transfer and (speed := transfer.bytes_per_second):
        if speed >= 1_000_000:
            amount = f"{speed / 1_000_000:.1f}".removesuffix(".0")
            if lang == "ru":
                amount = amount.replace(".", ",")
            parts.append(tr(lang, "speed_mb", value=amount))
        elif speed >= 1000:
            parts.append(tr(lang, "speed_kb", value=round(speed / 1000)))
        else:
            parts.append(tr(lang, "speed_b", value=speed))
    detail = " · ".join(parts)
    return screen(tr(lang, phase), detail, [[action(lang, "cancel", f"c:{job_id}")]])


def download_error(
    lang: str,
    code: Code,
    job_id: str | None = None,
    *,
    retry: bool = False,
    reformat: bool = False,
    limit: int | None = None,
) -> Screen:
    rows = []
    if job_id and reformat:
        rows.append([action(lang, "change_format", f"q:{job_id}")])
    if job_id and retry:
        rows.append([action(lang, "retry_button", f"r:{job_id}")])
    if code in (Code.PLATFORM, Code.URL):
        rows.append([action(lang, "help_title", "n:help")])
    if code is Code.BANNED:
        rows.append([action(lang, "support_title", "n:support")])
    body = tr(lang, code)
    if code is Code.SIZE and limit:
        body += "\n\n" + tr(lang, "file_limit", size=limit // 1_000_000)
    return Screen(escape(body), keyboard(rows) if rows else None)


def retry_actions(code: Code, *, can_choose: bool, partial: bool) -> tuple[bool, bool]:
    return (
        code != Code.RATE and code in RETRYABLE and not partial,
        code in REFORMAT and can_choose and not partial,
    )


def format_screen(lang: str, job_id: str, title: str, duration: int, choices: list[dict]) -> Screen:
    video: list[InlineKeyboardButton] = []
    audio: list[InlineKeyboardButton] = []
    seen = set()
    for choice in choices:
        key = choice["key"]
        if key in seen:
            continue
        if is_audio_output(key):
            label = tr(lang, "original_audio") if key == "original" else key.removeprefix("a-").upper()
            if key == "original" and (codec := choice.get("codec")) and codec.isalnum() and len(codec) <= 10:
                label += f" · {codec.upper()}"
            audio.append(button(label, f"f:{job_id}:{key}"))
        elif key == "video" or (key.isascii() and key.isdecimal()):
            label = tr(lang, "video") if key == "video" else f"{key}p"
            video.append(button(label, f"f:{job_id}:{key}"))
        seen.add(key)
    rows = [video[index : index + 3] for index in range(0, len(video), 3)]
    rows.extend(audio[index : index + 2] for index in range(0, len(audio), 2))
    rows.append([action(lang, "cancel", f"c:{job_id}")])
    minutes, seconds = divmod(duration, 60)
    hours, minutes = divmod(minutes, 60)
    timestamp = f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"
    hint = tr(lang, "choose" if video and audio else "quality" if video else "audio_title")
    detail = f"{timestamp} · {hint}" if duration else hint
    return screen(title or hint, detail if title or duration else "", rows)


def media_caption(lang: str, item: dict, output: str) -> str:
    kind = item["kind"]
    if kind == "video":
        resolution = min(item.get("width") or 0, item.get("height") or 0)
        return f"{tr(lang, 'video')} · {resolution}p" if resolution else tr(lang, "video")
    if kind == "photo":
        return tr(lang, "photo")
    if kind == "audio" or is_audio_output(output):
        format_name = output.removeprefix("a-").upper()
        return (
            f"{tr(lang, 'audio_title')} · {format_name}"
            if output != "original" and is_audio_output(output)
            else tr(lang, "audio_title")
        )
    return tr(lang, "file")
