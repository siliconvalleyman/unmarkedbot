from unmarked.errors import Code

LANGUAGES = {"ru": "Русский", "en": "English", "uz": "O‘zbekcha"}
COMMANDS = (
    ("start", "Запустить бота", "Start the bot", "Botni boshlash"),
    ("help", "Как пользоваться", "How to use the bot", "Botdan foydalanish"),
    ("language", "Выбрать язык", "Change language", "Tilni o‘zgartirish"),
    ("profile", "О загрузках", "About downloads", "Yuklash haqida"),
    ("settings", "Настройки", "Settings", "Sozlamalar"),
    ("support", "Поддержка", "Contact support", "Yordamga murojaat"),
    ("cancel", "Отменить загрузку", "Cancel downloads", "Yuklashni bekor qilish"),
    ("terms", "Условия использования", "Terms of use", "Foydalanish shartlari"),
    ("privacy", "Конфиденциальность", "Privacy policy", "Maxfiylik siyosati"),
)
ADMIN = ("admin", "Управление ботом", "Manage the bot", "Bot boshqaruvi")

ADMIN_COPY = {
    "title": "Управление Unmarked Robot",
    "stats": "Статистика",
    "server": "Очередь и сервер",
    "find": "Найти пользователя",
    "platforms": "Платформы",
    "maintenance": "Обслуживание",
    "broadcast": "Рассылка",
    "errors": "Журнал ошибок",
    "prompt_find": "Отправьте числовой ID Telegram или @имя пользователя.",
    "prompt_broadcast": "Отправьте текст рассылки. Максимум 4 000 символов. Следующий шаг — предпросмотр и подтверждение.",
    "confirm": "Подтвердить",
    "back": "Панель управления",
    "cancel": "Отменить",
    "expired": "Подтверждение устарело.",
    "applied": "Изменения сохранены",
    "confirmation": "Подтверждение действия",
    "not_found": "Пользователь не найден. Проверьте ID или имя и попробуйте снова.",
    "none": "Нет зарегистрированных ошибок.",
    "choose_platform": "Выберите платформу, чтобы изменить доступность.",
    "on": "Включено",
    "off": "Выключено",
    "on_verb": "Включить",
    "off_verb": "Выключить",
    "maintenance_confirm": "{action} режим обслуживания?",
    "platform_confirm": "{action} загрузки с {platform}?",
    "ban": "Ограничить доступ",
    "unban": "Восстановить доступ",
    "account_confirm": "{action} для пользователя {user}?",
    "account": "Пользователь {id}",
    "account_details": "Имя: {username}\nДоступ: {state}",
    "restricted": "Ограничен",
    "available": "Открыт",
    "broadcast_confirm": "Отправить рассылку всем получателям?",
    "stats_body": "Пользователи: {total} · Новые за сутки: {new}\nАктивные: {day} за сутки · {month} за 30 дней\n\n"
    "Загрузки: {requests} · Успешно: {success} · Ошибки: {failed}\nИз кэша: {hit:.1f}%",
    "queue_body": "В очереди: {queued}\nВ работе: {running} · Выбирают формат: {waiting}\n"
    "Свободно на диске: {disk_free} из {disk_total} МБ",
    "resources": "Память: {memory} МБ · Время ЦП: {cpu} с",
    "broadcast_state": "Рассылка: {state} · Доставлено: {delivered} · Ошибки: {failed}",
    "processor": "Медиапроцессор: {active} из {slots} слотов занято",
    "perf_header": "Производительность за текущий и предыдущий час",
    "perf_units": "P50 / P95 / P99, мс · число операций",
    "perf_cache": "Доставлено из кэша: {hit} из {total} · {ratio:.1%}",
    "perf_deferred": "Отложенные загрузки: {count}",
    "perf_coalesced": "Ожидания общей загрузки: {count}",
    "perf_failures": "{platform}: ошибок {failed} из {total} · {ratio:.1%}",
}

METRIC_LABELS = {
    "ack": "Подтверждение ссылки",
    "queue": "Ожидание в очереди",
    "processor_wait": "Ожидание слота обработки",
    "processor_rpc": "Запрос на обработку",
    "metadata": "Получение данных о публикации",
    "download": "Скачивание файла",
    "processing": "Подготовка файла",
    "upload": "Доставка в Telegram",
    "upload_wait": "Ожидание отправки в Telegram",
    "total": "Доставка целиком",
    "loop_lag": "Задержка цикла событий",
    "url_parse": "Разбор ссылок",
    "resolve_link": "Переход по ссылке",
    "extractor_boot": "Запуск загрузчика",
    "cache_lookup": "Поиск в кэше",
    "child_boot": "Запуск обработчика",
    "ffprobe_subprocess": "Проверка медиапотоков",
    "ffmpeg_subprocess": "Обработка FFmpeg",
    "disk_write_io": "Запись медиапотока",
    "disk_move": "Перемещение готового файла",
    "disk_checks": "Проверка диска",
    "upload_disk_read": "Чтение файлов для отправки",
}

BROADCAST_STATES = {
    "draft": "Черновик",
    "queued": "В очереди",
    "running": "Отправляется",
    "finished": "Завершена",
    "done": "Завершена",
    "failed": "Ошибка",
}


def admin_text(key: str, /, **values) -> str:
    return ADMIN_COPY[key].format(**values)


MESSAGES = {
    "start": (
        "Отправьте ссылку на открытую публикацию. Видео, фото и аудио доступны бесплатно.",
        "Send a public link to get video, photos or audio for free.",
        "Video, rasm yoki audio olish uchun ochiq havola yuboring. Yuklash bepul.",
    ),
    "legacy_checkout": (
        "Загрузки бесплатны. Счёт больше не действует.",
        "Downloads are free. This invoice has expired.",
        "Yuklash bepul. Bu hisob endi amal qilmaydi.",
    ),
    "help": (
        "Отправьте одну или несколько ссылок на открытые публикации.\n\n"
        "YouTube и другие длинные видео: выберите доступное качество или аудио.\n"
        "Instagram, TikTok, Facebook и Pinterest: загрузка начнётся автоматически.",
        "Send one or more links to public posts. Short videos, photos, and music download automatically. "
        "For long videos, choose an available resolution or audio format.",
        "Ochiq postlarga bir yoki bir nechta havola yuboring. Qisqa video, rasm va musiqa avtomatik "
        "yuklanadi. Uzun video uchun sifat yoki audio formatini tanlang.",
    ),
    "terms": (
        "Скачивайте материалы, на которые у вас есть права или разрешение. Соблюдайте правила источника.",
        "Download media you own or have permission to save. Follow the source platform’s terms.",
        "Faqat o‘zingizga tegishli yoki ruxsat berilgan materiallarni yuklang. Manba qoidalariga rioya qiling.",
    ),
    "privacy": (
        "Бот хранит ID Telegram, имя пользователя, язык и историю загрузок за {days} дн. для работы сервиса. "
        "Ссылки и временные файлы используются для обработки запросов. Вопросы: /support",
        "The bot stores your Telegram ID, username, language and {days} days of download history to operate the service. "
        "Links and temporary files are used to process requests. Questions: /support",
        "Bot ishlashi uchun Telegram ID, foydalanuvchi nomi, til va {days} kunlik yuklash tarixi saqlanadi. "
        "So‘rovlar uchun havolalar va vaqtinchalik fayllar ishlatiladi. Savollar: /support",
    ),
    "language": (
        "Выберите язык сообщений бота.",
        "Choose the language for bot messages.",
        "Bot xabarlari tilini tanlang.",
    ),
    "language_saved": (
        "Язык интерфейса обновлён.",
        "Interface language updated.",
        "Interfeys tili yangilandi.",
    ),
    "support": ("Поддержка: {contact}", "Support: {contact}", "Yordam: {contact}"),
    "no_support": (
        "Контакт поддержки указан в профиле бота.",
        "See the bot profile for support details.",
        "Yordam uchun bot profilini ko‘ring.",
    ),
    "processing": ("Ссылка принята", "Link received", "Havola qabul qilindi"),
    "downloading": ("Скачиваю файл", "Downloading file", "Fayl yuklanmoqda"),
    "progress_value": ("Скачано {value}%", "Downloaded {value}%", "{value}% yuklandi"),
    "preparing": ("Подготавливаю файл", "Preparing file", "Fayl tayyorlanmoqda"),
    "uploading": ("Отправляю файл в Telegram", "Sending file to Telegram", "Fayl Telegram’ga yuborilmoqda"),
    "retry": ("Повторяю загрузку", "Retrying download", "Qayta yuklanmoqda"),
    "done": ("Файл готов", "File ready", "Fayl tayyor"),
    "cancel": ("Отменить", "Cancel", "Bekor qilish"),
    "retry_button": ("Повторить загрузку", "Retry download", "Qayta yuklash"),
    "change_format": ("Выбрать другой формат", "Choose another format", "Boshqa formatni tanlash"),
    "main_menu": ("Главное меню", "Main menu", "Bosh menyu"),
    "back": ("Назад", "Back", "Orqaga"),
    "settings": ("Настройки", "Settings", "Sozlamalar"),
    "help_title": ("Как пользоваться", "How to download", "Qanday yuklanadi"),
    "profile_title": ("О загрузках", "About downloads", "Yuklash haqida"),
    "support_title": ("Поддержка", "Support", "Yordam"),
    "terms_title": ("Условия использования", "Terms of use", "Foydalanish shartlari"),
    "privacy_title": ("Конфиденциальность", "Privacy", "Maxfiylik"),
    "language_title": ("Язык интерфейса", "Interface language", "Interfeys tili"),
    "quality": ("Качество видео", "Video quality", "Video sifati"),
    "audio_title": ("Аудио", "Audio", "Audio"),
    "original_audio": ("Оригинал", "Original", "Asl format"),
    "video": ("Видео", "Video", "Video"),
    "menu_hint": (
        "Для новой загрузки отправьте ссылку сообщением.",
        "Send a link to start a new download.",
        "Yangi yuklash uchun havola yuboring.",
    ),
    "error_title": ("Загрузка не выполнена", "Download could not be completed", "Yuklash bajarilmadi"),
    "file_limit": (
        "Ограничение Telegram на один файл: {size} МБ.",
        "Telegram limit per file: {size} MB.",
        "Telegram’da bitta fayl limiti: {size} MB.",
    ),
    "cancel_none": ("Активных загрузок нет.", "There are no active downloads.", "Faol yuklashlar yo‘q."),
    "profile": (
        "Все загрузки бесплатны. Дневных лимитов нет.\n\nTelegram принимает файлы до {size} МБ.",
        "All downloads are free, with no daily allowance.\n\nTelegram accepts files up to {size} MB.",
        "Yuklash bepul. Kunlik kvota yo‘q.\n\nTelegram {size} MB gacha fayl qabul qiladi.",
    ),
    "choose": (
        "Выберите качество видео или аудиоформат.",
        "Choose a video quality or an audio format.",
        "Video sifati yoki audio formatini tanlang.",
    ),
    "convert": ("Скачать MP3", "Download MP3", "MP3 yuklash"),
    "mb": ("МБ", "MB", "MB"),
    Code.URL: (
        "Отправьте ссылку на открытую публикацию.",
        "Send a link to a public post.",
        "Ochiq post havolasini yuboring.",
    ),
    Code.PLATFORM: (
        "Эта платформа не поддерживается. Список примеров есть в разделе «Как пользоваться».",
        "This source isn’t available.",
        "Bu manba mavjud emas.",
    ),
    Code.DISABLED: (
        "Загрузка с этой платформы отключена.",
        "Downloads from this platform are disabled.",
        "Bu platformadan yuklash o‘chirilgan.",
    ),
    Code.MAINTENANCE: (
        "Бот на обслуживании. Попробуйте позже.",
        "The bot is under maintenance. Try again later.",
        "Botga texnik xizmat ko‘rsatilmoqda. Keyin qayta urining.",
    ),
    Code.BANNED: (
        "Доступ ограничен. /support",
        "Access is restricted. /support",
        "Kirish cheklangan. /support",
    ),
    Code.RATE: (
        "Источник временно ограничил запросы. Попробуйте позже.",
        "The source is temporarily limiting requests. Try again later.",
        "Manba so‘rovlarni vaqtincha chekladi. Keyin qayta urining.",
    ),
    Code.BUSY: (
        "Сервис сейчас занят. Попробуйте ещё раз чуть позже.",
        "The service is busy. Try again shortly.",
        "Xizmat hozir band. Birozdan keyin qayta urining.",
    ),
    Code.DUPE: (
        "Эта ссылка уже в очереди.",
        "This link is already in the queue.",
        "Bu havola allaqachon navbatda.",
    ),
    Code.UNAVAILABLE: (
        "Публикация недоступна. Проверьте, открывается ли она по ссылке, или отправьте другую.",
        "This post is unavailable. Check the link or send a different one.",
        "Post hozir ochilmayapti. Havolani tekshiring yoki boshqasini yuboring.",
    ),
    Code.RESTRICTED: (
        "Материал закрыт или требует доступа.",
        "The media is private or requires access.",
        "Material yopiq yoki ruxsat talab qiladi.",
    ),
    Code.FORMAT: (
        "Подходящий формат недоступен.",
        "A compatible format is unavailable.",
        "Mos format mavjud emas.",
    ),
    Code.NETWORK: (
        "Источник не ответил. Попробуйте позже.",
        "The source didn’t respond. Try again later.",
        "Manba javob bermadi. Keyin qayta urining.",
    ),
    Code.TIMEOUT: (
        "Загрузка заняла слишком много времени.",
        "The download timed out.",
        "Yuklash vaqti tugadi.",
    ),
    Code.SIZE: (
        "Файл слишком большой для отправки в Telegram. Если доступен выбор формата, попробуйте другое разрешение или аудио.",
        "This file is too large for Telegram. If format choices are available, try another resolution or audio.",
        "Fayl Telegram uchun juda katta. Format tanlovi bo‘lsa, boshqa sifat yoki audioni sinab ko‘ring.",
    ),
    Code.PROCESS: ("Не удалось обработать файл.", "Couldn’t process the file.", "Faylga ishlov berilmadi."),
    Code.UPLOAD: (
        "Telegram не принял файл. Попробуйте позже.",
        "Telegram couldn’t accept the file. Try again later.",
        "Telegram faylni qabul qilmadi. Keyin qayta urining.",
    ),
    Code.DISK: (
        "Места для обработки не хватает. Попробуйте позже.",
        "Storage is busy. Try again later.",
        "Xotira band. Keyin qayta urining.",
    ),
    Code.SERVICE: (
        "Бот временно недоступен. Попробуйте повторить загрузку чуть позже.",
        "Service temporarily unavailable. Try again later.",
        "Xizmat vaqtincha ishlamayapti. Keyin qayta urining.",
    ),
    Code.CANCELLED: ("Загрузка отменена.", "Download cancelled.", "Yuklash bekor qilindi."),
    Code.EXPIRED: (
        "Запрос устарел. Отправьте ссылку снова.",
        "This request expired. Send the link again.",
        "So‘rov muddati tugadi. Havolani yana yuboring.",
    ),
}


def language(code: str | None) -> str:
    value = (code or "")[:2].lower()
    return value if value in LANGUAGES else "ru"


def tr(lang: str, key: str, **data) -> str:
    return MESSAGES[key][tuple(LANGUAGES).index(language(lang))].format(**data)
