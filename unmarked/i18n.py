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
    "back": "Назад",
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
    "broadcast_done": "Рассылка завершена. Доставлено: {delivered} · Ошибки: {failed}",
    "broadcast_progress": "Рассылка: доставлено {delivered} · Ошибки: {failed}",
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
    "normalization": "Нормализация URL",
    "merge": "Объединение аудио и видео",
    "resolve_link": "Переход по ссылке",
    "short_redirect": "Раскрытие короткой ссылки",
    "extractor_boot": "Запуск загрузчика",
    "cache_lookup": "Поиск в кэше",
    "cache_hit_lookup": "Поиск · попадание",
    "cache_miss_lookup": "Поиск · промах",
    "delivery_e2e": "От запроса до полученного медиа",
    "delivery_cached": "Доставка по File ID",
    "delivery_fresh": "Доставка с загрузкой",
    "download_headers": "HTTP · до заголовков ответа",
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
        "Отправьте ссылку на открытый пост, видео или аудио. Например, из Instagram, TikTok или YouTube.",
        "Send a public link to a post, video, or audio, for example from Instagram, TikTok, or YouTube.",
        "Ochiq post, video yoki audio havolasini yuboring. Masalan, Instagram, TikTok yoki YouTube’dan.",
    ),
    "legacy_checkout": (
        "Загрузки бесплатны. Счёт больше не действует.",
        "Downloads are free. This invoice has expired.",
        "Yuklash bepul. Bu hisob endi amal qilmaydi.",
    ),
    "help": (
        "Отправьте одну или несколько ссылок на открытые публикации. Фото и короткие видео "
        "из Instagram, TikTok, Threads, Pinterest и Facebook скачиваются автоматически.\n\n"
        "Для длинных видео, например на YouTube, выберите доступное разрешение или формат аудио.",
        "Send one or more links to public posts. Photos and short videos from Instagram, TikTok, Threads, "
        "Pinterest, and Facebook download automatically. "
        "For long videos, choose an available resolution or audio format.",
        "Ochiq postlarga bir yoki bir nechta havola yuboring. Instagram, TikTok, Threads, Pinterest va "
        "Facebook’dagi rasm va qisqa videolar avtomatik yuklanadi. Uzun video uchun mavjud sifat yoki "
        "audio formatini tanlang.",
    ),
    "links_remaining": (
        "Отправьте оставшиеся ссылки отдельным сообщением.",
        "Send the remaining links in a separate message.",
        "Qolgan havolalarni alohida xabarda yuboring.",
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
    "language_saved": (
        "Язык интерфейса обновлён.",
        "Interface language updated.",
        "Interfeys tili yangilandi.",
    ),
    "support": (
        "Напишите {contact}. Если загрузка не удалась, приложите ссылку.",
        "Contact {contact}. For a failed download, include its link.",
        "{contact} manziliga yozing. Yuklash ishlamasa, havolani qo‘shing.",
    ),
    "no_support": (
        "Контакт поддержки указан в профиле бота.",
        "See the bot profile for support details.",
        "Yordam uchun bot profilini ko‘ring.",
    ),
    "processing": ("Проверяю ссылку", "Checking link", "Havola tekshirilmoqda"),
    "downloading": ("Скачиваю", "Downloading", "Yuklanmoqda"),
    "speed_mb": ("{value} МБ/с", "{value} MB/s", "{value} MB/s"),
    "speed_kb": ("{value} КБ/с", "{value} KB/s", "{value} KB/s"),
    "speed_b": ("{value} Б/с", "{value} B/s", "{value} B/s"),
    "preparing": ("Готовлю файл", "Preparing file", "Fayl tayyorlanmoqda"),
    "uploading": ("Отправляю файл", "Sending file", "Fayl yuborilmoqda"),
    "retry": ("Повторяю загрузку", "Retrying download", "Qayta yuklanmoqda"),
    "cancel": ("Отменить", "Cancel", "Bekor qilish"),
    "retry_button": ("Повторить", "Retry", "Qayta urinish"),
    "change_format": ("Другой формат", "Another format", "Boshqa format"),
    "help_title": ("Как скачать", "How to download", "Qanday yuklanadi"),
    "profile_title": ("О загрузках", "About downloads", "Yuklash haqida"),
    "support_title": ("Поддержка", "Support", "Yordam"),
    "terms_title": ("Условия использования", "Terms of use", "Foydalanish shartlari"),
    "privacy_title": ("Конфиденциальность", "Privacy", "Maxfiylik"),
    "language_title": ("Язык", "Language", "Til"),
    "quality": ("Выберите качество", "Choose quality", "Sifatni tanlang"),
    "audio_title": ("Аудио", "Audio", "Audio"),
    "original_audio": ("Оригинал", "Original", "Asl format"),
    "video": ("Видео", "Video", "Video"),
    "photo": ("Фото", "Photo", "Rasm"),
    "file": ("Файл", "File", "Fayl"),
    "file_limit": (
        "До {size} МБ на файл.",
        "Up to {size} MB per file.",
        "Bitta fayl uchun {size} MB gacha.",
    ),
    "cancel_none": ("Активных загрузок нет.", "There are no active downloads.", "Faol yuklashlar yo‘q."),
    "profile": (
        "Все загрузки бесплатны. Дневных лимитов нет.\n\nTelegram принимает файлы до {size} МБ.",
        "All downloads are free, with no daily allowance.\n\nTelegram accepts files up to {size} MB.",
        "Yuklash bepul. Kunlik kvota yo‘q.\n\nTelegram {size} MB gacha fayl qabul qiladi.",
    ),
    "choose": (
        "Выберите формат",
        "Choose format",
        "Video sifati yoki audio formatini tanlang.",
    ),
    "convert": ("В MP3", "To MP3", "MP3’ga"),
    Code.URL: (
        "Отправьте ссылку на открытую публикацию.",
        "Send a link to a public post.",
        "Ochiq post havolasini yuboring.",
    ),
    Code.PLATFORM: (
        "Эта платформа не поддерживается.",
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
        "Доступ к боту ограничен.",
        "Access to the bot is restricted.",
        "Botga kirish cheklangan.",
    ),
    Code.RATE: (
        "Источник временно ограничил запросы. Попробуйте позже.",
        "The source is temporarily limiting requests. Try again later.",
        "Manba so‘rovlarni vaqtincha chekladi. Keyin qayta urining.",
    ),
    Code.BUSY: (
        "Сервис занят. Попробуйте чуть позже.",
        "The service is busy. Try again shortly.",
        "Xizmat hozir band. Birozdan keyin qayta urining.",
    ),
    Code.DUPE: (
        "Эта ссылка уже обрабатывается.",
        "This link is already being processed.",
        "Bu havola allaqachon ishlanmoqda.",
    ),
    Code.UNAVAILABLE: (
        "Публикация недоступна. Проверьте ссылку или отправьте другую.",
        "This post is unavailable. Check the link or send a different one.",
        "Post hozir ochilmayapti. Havolani tekshiring yoki boshqasini yuboring.",
    ),
    Code.RESTRICTED: (
        "Материал закрыт или требует доступа.",
        "The media is private or requires access.",
        "Material yopiq yoki ruxsat talab qiladi.",
    ),
    Code.PRIVATE: (
        "Публикация закрыта. Отправьте ссылку на открытую публикацию.",
        "This post is private. Send a link to a public post.",
        "Post yopiq. Ochiq post havolasini yuboring.",
    ),
    Code.AUTH: (
        "Источник требует авторизации для этого запроса.",
        "The source requires authorization for this request.",
        "Manba ushbu so‘rov uchun avtorizatsiya talab qildi.",
    ),
    Code.SOURCE_FORBIDDEN: (
        "Источник отклонил запрос на загрузку. Можно попробовать другую ссылку.",
        "The source rejected the download request. Try another link.",
        "Manba yuklash so‘rovini rad etdi. Boshqa havolani sinab ko‘ring.",
    ),
    Code.SOURCE_CHALLENGE: (
        "Источник требует дополнительной проверки. Загрузка остановлена.",
        "The source requires additional verification. The download stopped.",
        "Manba qo‘shimcha tasdiqlashni talab qildi. Yuklash to‘xtatildi.",
    ),
    Code.SOURCE_UNAVAILABLE: (
        "Источник временно недоступен. Попробуйте позже.",
        "The source is temporarily unavailable. Try again later.",
        "Manba vaqtincha ishlamayapti. Keyin qayta urining.",
    ),
    Code.NOT_FOUND: (
        "Публикация не найдена. Проверьте ссылку.",
        "The post was not found. Check the link.",
        "Post topilmadi. Havolani tekshiring.",
    ),
    Code.DELETED: (
        "Публикация удалена или больше недоступна по этой ссылке.",
        "This post was removed or is no longer available at this link.",
        "Post o‘chirilgan yoki bu havola orqali endi ochilmaydi.",
    ),
    Code.MEDIA_EXPIRED: (
        "Срок действия ссылки на файл истёк. Отправьте ссылку на саму публикацию.",
        "The file link expired. Send the link to the post itself.",
        "Fayl havolasining muddati tugagan. Postning o‘ziga havola yuboring.",
    ),
    Code.EXTRACTOR: (
        "Не удалось получить данные публикации. Попробуйте другую ссылку.",
        "Could not read the post. Try another link.",
        "Post ma’lumotlarini olib bo‘lmadi. Boshqa havolani sinab ko‘ring.",
    ),
    Code.EXTRACTOR_OUTDATED: (
        "Модулю загрузки для этого источника требуется обновление.",
        "The downloader for this source needs an update.",
        "Bu manbaning yuklash modulini yangilash kerak.",
    ),
    Code.DOWNLOAD: (
        "Не удалось скачать файл с источника.",
        "Could not download the file from the source.",
        "Faylni manbadan yuklab bo‘lmadi.",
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
        "Файл слишком большой для Telegram.",
        "This file is too large for Telegram.",
        "Fayl Telegram uchun juda katta.",
    ),
    Code.PROCESS: ("Не удалось обработать файл.", "Couldn’t process the file.", "Faylga ishlov berilmadi."),
    Code.UPLOAD: (
        "Telegram не принял файл. Попробуйте позже.",
        "Telegram couldn’t accept the file. Try again later.",
        "Telegram faylni qabul qilmadi. Keyin qayta urining.",
    ),
    Code.DISK: (
        "Сейчас не хватает места для файла. Попробуйте позже.",
        "Storage is busy. Try again later.",
        "Xotira band. Keyin qayta urining.",
    ),
    Code.SERVICE: (
        "Бот временно недоступен. Попробуйте позже.",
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
