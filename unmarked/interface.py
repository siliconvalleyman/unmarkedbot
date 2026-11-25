from dataclasses import dataclass
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message

from unmarked.errors import RETRYABLE, Code
from unmarked.formats import is_audio_output
from unmarked.i18n import LANGUAGES, tr

BRAND = "Unmarked Robot"
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
REFORMAT = {Code.SIZE, Code.FORMAT, Code.DISK}


def button(label: str, action: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=label, callback_data=action)


def keyboard(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def action(lang: str, label: str, data: str) -> InlineKeyboardButton:
    return button(tr(lang, label), data)


def navigation(lang: str, parent: str = "home") -> list[list[InlineKeyboardButton]]:
    if parent == "home":
        return [[action(lang, "main_menu", "n:home")]]
    return [[action(lang, "back", f"n:{parent}"), action(lang, "main_menu", "n:home")]]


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
    return screen(
        BRAND,
        tr(lang, "start"),
        [
            [action(lang, "help_title", "n:help")],
            [action(lang, "profile_title", "n:profile"), action(lang, "settings", "n:settings")],
        ],
    )


def settings(lang: str) -> Screen:
    return screen(
        tr(lang, "settings"),
        rows=[
            [action(lang, "language_title", "n:language")],
            [action(lang, "support_title", "n:support")],
            *navigation(lang),
        ],
    )


def languages(lang: str, *, changed: bool = False) -> Screen:
    return screen(
        tr(lang, "language_title"),
        tr(lang, "language_saved" if changed else "language"),
        [[button(label + (" ✓" if code == lang else ""), f"l:{code}")] for code, label in LANGUAGES.items()]
        + navigation(lang, "settings"),
    )


def progress(lang: str, job_id: str, phase: str, *, value: int | None = None) -> Screen:
    detail = tr(lang, "progress_value", value=value) if value is not None else ""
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
    if code is Code.SIZE:
        rows.append([action(lang, "profile_title", "n:profile")])
    title = tr(lang, Code.CANCELLED if code is Code.CANCELLED else "error_title")
    body = tr(lang, "menu_hint" if code is Code.CANCELLED else code)
    if code is Code.SIZE and limit:
        body += "\n\n" + tr(lang, "file_limit", size=limit // 1_000_000)
    return screen(title, body, rows + navigation(lang))


def retry_actions(code: Code, *, can_choose: bool, partial: bool) -> tuple[bool, bool]:
    return (
        code != Code.RATE and code in RETRYABLE and not partial,
        code in REFORMAT and can_choose and not partial,
    )


def format_screen(
    lang: str, job_id: str, title: str, duration: int, choices: list[dict], upload_bytes: int
) -> Screen:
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
            if size := choice.get("size"):
                amount = f"{max(size / 1_000_000, 0.1):.1f}".rstrip("0").rstrip(".")
                if lang == "ru":
                    amount = amount.replace(".", ",")
                label += f" · {'<' if size < 100_000 else '~'}{amount} {tr(lang, 'mb')}"
            video.append(button(label, f"f:{job_id}:{key}"))
        seen.add(key)
    rows = [video[index : index + 2] for index in range(0, len(video), 2)]
    rows.extend(audio[index : index + 2] for index in range(0, len(audio), 2))
    rows.append([action(lang, "cancel", f"c:{job_id}"), action(lang, "main_menu", f"h:{job_id}")])
    minutes, seconds = divmod(duration, 60)
    hours, minutes = divmod(minutes, 60)
    timestamp = f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"
    hint = "choose" if video and audio else "quality" if video else "audio_title"
    body = "\n\n".join(
        part
        for part in (
            timestamp if duration else "",
            tr(lang, hint),
            tr(lang, "file_limit", size=upload_bytes // 1_000_000),
        )
        if part
    )
    return screen(title or tr(lang, "quality"), body, rows)
