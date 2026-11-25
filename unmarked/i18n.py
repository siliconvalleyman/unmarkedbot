from unmarked.errors import Code

LANGUAGES = {"ru": "Русский", "en": "English", "uz": "O‘zbekcha"}
COMMANDS = (
    ("start", "Запустить бота", "Start the bot", "Botni boshlash"),
    ("help", "Как пользоваться", "How to use the bot", "Botdan foydalanish"),
    ("language", "Выбрать язык", "Change language", "Tilni o‘zgartirish"),
    ("premium", "Подписка Premium", "Premium subscription", "Premium obuna"),
    ("profile", "Мой аккаунт", "Your account", "Mening hisobim"),
    ("settings", "Настройки", "Settings", "Sozlamalar"),
    ("referral", "Пригласить друга", "Invite a friend", "Do‘st taklif qilish"),
    ("support", "Поддержка", "Contact support", "Yordamga murojaat"),
    ("cancel", "Отменить загрузку", "Cancel downloads", "Yuklashni bekor qilish"),
    ("terms", "Условия использования", "Terms of use", "Foydalanish shartlari"),
    ("privacy", "Конфиденциальность", "Privacy policy", "Maxfiylik siyosati"),
    ("paysupport", "Помощь с оплатой", "Payment support", "To‘lov bo‘yicha yordam"),
)
ADMIN = ("admin", "Управление ботом", "Manage the bot", "Bot boshqaruvi")

ADMIN_COPY = {
    "title": "Управление Unmarked Robot",
    "stats": "Статистика",
    "server": "Очередь и сервер",
    "find": "Найти пользователя",
    "limits": "Лимиты и цена",
    "platforms": "Платформы",
    "maintenance": "Обслуживание",
    "ad": "Реклама",
    "broadcast": "Рассылка",
    "errors": "Журнал ошибок",
    "refund": "Возврат Stars",
    "prompt_find": "Отправьте числовой ID Telegram или @имя пользователя.",
    "prompt_limits": "Отправьте параметр и значение, например free_daily 5.\n\n"
    "free_daily — базовый дневной лимит\npremium_daily — дневной лимит Premium\npremium_stars — цена подписки в Stars",
    "prompt_ad": "Отправьте код языка и текст до 350 символов. Чтобы удалить объявление, укажите код языка и дефис.",
    "prompt_broadcast": "Отправьте текст рассылки. Максимум 4 000 символов. Следующий шаг — предпросмотр и подтверждение.",
    "prompt_refund": "Отправьте ID платежа Telegram Stars. Возврат потребует подтверждения.",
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
    "grant": "Выдать Premium на 30 дней",
    "revoke": "Отозвать выданный Premium",
    "account_confirm": "{action} для пользователя {user}?",
    "account": "Пользователь {id}",
    "account_details": "Имя: {username}\nPremium до: {premium}\nБонусные загрузки: {credits}",
    "setting_confirm": "Установить {key} = {value}?",
    "ad_confirm": "Сохранить объявление для языка «{lang}»?\n\n{value}",
    "broadcast_confirm": "Отправить рассылку всем получателям?",
    "refund_confirm": "Подтвердить возврат по платежу {value}?",
    "stats_body": "Пользователи: {total} · Новые за сутки: {new}\nАктивные: {day} за сутки · {month} за 30 дней\n\n"
    "Загрузки: {requests} · Успешно: {success} · Ошибки: {failed}\nИз кэша: {hit:.1f}%\n\n"
    "Пользователи Premium: {premium} · Доход в Stars: {revenue}",
    "queue_body": "В очереди: {free} базовых · {premium} Premium\nВ работе: {running} · Выбирают формат: {waiting}\n"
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
        "Отправьте ссылку на открытую публикацию. Бот загрузит видео, фото или аудио прямо в этот чат.",
        "Send a link to a public post to download its video, photos or audio in this chat.",
        "Ochiq post havolasini yuboring. Video, rasm yoki audio shu chatga keladi.",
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
        "Скачивайте только материалы, на которые у вас есть права или разрешение. Соблюдайте правила "
        "источника. Premium продлевается каждые 30 дней, пока не отключено автопродление. /paysupport",
        "Download media you own or have permission to save. Follow the source platform’s terms. "
        "Premium renews every 30 days until you disable renewal. /paysupport",
        "Faqat o‘zingizga tegishli yoki ruxsat berilgan materiallarni yuklang. Manba qoidalariga rioya "
        "qiling. Avtomatik uzaytirish yoqilgan bo‘lsa, Premium har 30 kunda uzaytiriladi. /paysupport",
    ),
    "privacy": (
        "Бот хранит ID Telegram, имя пользователя, язык, квоты, историю загрузок, рефералов и данные "
        "оплаты. Рабочие ссылки и файлы используются для обработки запроса. История загрузок хранится "
        "{days} дн. Telegram обрабатывает сообщения и платежи. Вопросы: /support",
        "The bot stores your Telegram ID, username, language, quota, download history, referrals, and "
        "payment records. It uses submitted links and temporary files to process downloads. Download "
        "history is kept for {days} days. Telegram handles messages and payments. Questions: /support",
        "Bot Telegram ID, foydalanuvchi nomi, til, kvota, yuklash tarixi, takliflar va to‘lov "
        "ma’lumotlarini saqlaydi. Havolalar va vaqtinchalik fayllar yuklashda ishlatiladi. Yuklash tarixi "
        "{days} kun saqlanadi. Xabarlar va to‘lovlarni Telegram boshqaradi. Savollar: /support",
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
    "pay_support": (
        "По вопросам оплаты и возвратов напишите {contact}. Укажите дату и ID платежа из /premium.",
        "For payments or refunds, contact {contact} with the date and charge ID from /premium.",
        "To‘lov va qaytarish uchun {contact} bilan bog‘laning. /premium bo‘limidagi sana va to‘lov ID’ni yozing.",
    ),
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
    "profile_title": ("Мой профиль", "My profile", "Profilim"),
    "referral_title": ("Пригласить друга", "Invite a friend", "Do‘st taklif qilish"),
    "support_title": ("Поддержка", "Support", "Yordam"),
    "terms_title": ("Условия использования", "Terms of use", "Foydalanish shartlari"),
    "privacy_title": ("Конфиденциальность", "Privacy", "Maxfiylik"),
    "paysupport_title": ("Помощь с оплатой", "Payment support", "To‘lov bo‘yicha yordam"),
    "language_title": ("Язык интерфейса", "Interface language", "Interfeys tili"),
    "premium_title": ("Premium", "Premium", "Premium"),
    "free_tier": ("Базовый тариф", "Free plan", "Bepul tarif"),
    "quality": ("Качество видео", "Video quality", "Video sifati"),
    "audio_title": ("Аудио", "Audio", "Audio"),
    "open_invoice": ("Открыть счёт", "Open invoice", "Hisobni ochish"),
    "invoice_ready": (
        "Проверьте сумму и подтвердите оплату в Telegram.",
        "Review the total and confirm in Telegram.",
        "Summani tekshiring va Telegram’da tasdiqlang.",
    ),
    "payment_row": (
        "{date} · {amount} ⭐ · {state}\nID платежа: {charge}",
        "{date} · {amount} ⭐ · {state}\nCharge ID: {charge}",
        "{date} · {amount} ⭐ · {state}\nTo‘lov ID: {charge}",
    ),
    "menu_hint": (
        "Для новой загрузки отправьте ссылку сообщением.",
        "Send a link to start a new download.",
        "Yangi yuklash uchun havola yuboring.",
    ),
    "error_title": ("Загрузка не выполнена", "Download could not be completed", "Yuklash bajarilmadi"),
    "file_limit": (
        "Лимит для одного файла: {size} МБ.",
        "File size limit: {size} MB.",
        "Bitta fayl limiti: {size} MB.",
    ),
    "cancel_none": ("Активных загрузок нет.", "There are no active downloads.", "Faol yuklashlar yo‘q."),
    "profile": (
        "{tier}\nЗагрузки за сутки (UTC): {used} из {limit}\nБонусные загрузки: {credits}",
        "{tier}\nDaily usage (UTC): {used}/{limit}\nBonus downloads: {credits}",
        "{tier}\nKunlik foydalanish (UTC): {used}/{limit}\nBonus yuklashlar: {credits}",
    ),
    "referral": (
        "Ваша ссылка\n{link}\n\nПриглашено: {total} · Наград получено: {paid}\n"
        "Вы получите {reward} бонусных загрузок, когда приглашённый пользователь скачает {minimum} разных публикаций.",
        "{link}\nInvited: {total}\nRewards earned: {paid}\nEarn {reward} downloads when a new user "
        "successfully downloads {minimum} different posts.",
        "{link}\nTaklif qilinganlar: {total}\nOlingan mukofotlar: {paid}\nYangi foydalanuvchi "
        "{minimum} ta turli postni muvaffaqiyatli yuklasa, sizga {reward} ta yuklash beriladi.",
    ),
    "premium": (
        "{price} ⭐ за 30 дней\n\nДо {limit} загрузок в сутки\nФайлы до {size} МБ\n"
        "Приоритет в очереди, без рекламы\n\nАвтопродление можно отключить в этом разделе.",
        "Premium · {price} ⭐ every 30 days\nUp to {limit} downloads per day, priority, files up to "
        "{size} MB, and no ads. You can turn off auto-renewal here.",
        "Premium · har 30 kun uchun {price} ⭐\nKuniga {limit} ta yuklash, ustuvor navbat, "
        "{size} MB gacha fayllar va reklamasiz xizmat. Avtomatik uzaytirishni shu yerda o‘chiring.",
    ),
    "until": ("Действует до {date} UTC", "Active until {date} UTC", "{date} UTC gacha faol"),
    "buy": ("Купить Premium", "Buy Premium", "Premium sotib olish"),
    "renew_off": ("Отключить автопродление", "Turn off auto-renewal", "Avtomatik uzaytirishni o‘chirish"),
    "renew_on": ("Включить автопродление", "Turn on auto-renewal", "Avtomatik uzaytirishni yoqish"),
    "renew_changed": (
        "Автопродление обновлено.",
        "Renewal preference updated.",
        "Uzaytirish sozlamasi yangilandi.",
    ),
    "history": ("История платежей", "Payment history", "To‘lovlar tarixi"),
    "previous_page": ("Предыдущая", "Previous", "Oldingi"),
    "next_page": ("Следующая", "Next", "Keyingi"),
    "no_payments": ("Платежей пока нет.", "No payments yet.", "Hali to‘lov yo‘q."),
    "refunded": ("Возврат", "Refunded", "Qaytarilgan"),
    "paid": ("Оплачено", "Paid", "To‘langan"),
    "payment_ok": (
        "Платёж подтверждён. Premium активен.",
        "Payment confirmed. Premium is active.",
        "To‘lov tasdiqlandi. Premium faol.",
    ),
    "payment_error": (
        "Не удалось подтвердить счёт. Откройте /premium или обратитесь в /paysupport.",
        "The invoice could not be verified. Open /premium or contact /paysupport.",
        "Hisob tasdiqlanmadi. /premium bo‘limini oching yoki /paysupport orqali murojaat qiling.",
    ),
    "choose": (
        "Выберите качество видео или аудиоформат.",
        "Choose a video quality or an audio format.",
        "Video sifati yoki audio formatini tanlang.",
    ),
    "audio": ("{format} · аудио", "{format} · audio", "{format} · audio"),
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
        "Слишком много запросов. Попробуйте позже.",
        "Too many requests. Try again later.",
        "So‘rovlar ko‘p. Keyin qayta urining.",
    ),
    Code.LIMIT: (
        "Дневной лимит исчерпан. /profile",
        "You’ve reached your daily limit. /profile",
        "Kunlik limit tugadi. /profile",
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
        "Файл превышает лимит. Для видео с выбором формата попробуйте меньшее разрешение или аудио.",
        "The file exceeds your limit. Choose a lower resolution or check /premium.",
        "Fayl limitdan katta. Pastroq sifatni tanlang yoki /premium bo‘limini tekshiring.",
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
