from unmarked.errors import Code

LANGUAGES = {"ru": "Русский", "en": "English", "uz": "O‘zbekcha"}
COMMANDS = (
    ("start", "Запустить бота", "Start the bot", "Botni boshlash"),
    ("help", "Как пользоваться", "How to use the bot", "Botdan foydalanish"),
    ("language", "Выбрать язык", "Change language", "Tilni o‘zgartirish"),
    ("premium", "Подписка Premium", "Premium subscription", "Premium obuna"),
    ("profile", "Мой аккаунт", "Your account", "Mening hisobim"),
    ("referral", "Пригласить друга", "Invite a friend", "Do‘st taklif qilish"),
    ("support", "Поддержка", "Contact support", "Yordamga murojaat"),
    ("cancel", "Отменить загрузку", "Cancel downloads", "Yuklashni bekor qilish"),
    ("terms", "Условия использования", "Terms of use", "Foydalanish shartlari"),
    ("privacy", "Конфиденциальность", "Privacy policy", "Maxfiylik siyosati"),
    ("paysupport", "Помощь с оплатой", "Payment support", "To‘lov bo‘yicha yordam"),
)
ADMIN = ("admin", "Управление ботом", "Manage the bot", "Bot boshqaruvi")

MESSAGES = {
    "start": (
        "👋 Добро пожаловать в Unmarked Robot!\n\nСкачивайте видео, фото и музыку из популярных "
        "социальных сетей.\n\nПросто отправьте ссылку, а я сделаю всё остальное!",
        "👋 Welcome to Unmarked Robot!\n\nDownload videos, photos, and music from social platforms. "
        "Send a link to get started.",
        "👋 Unmarked Robot’ga xush kelibsiz!\n\nIjtimoiy tarmoqlardan video, rasm va musiqa yuklang. "
        "Boshlash uchun havolani yuboring.",
    ),
    "help": (
        "Отправьте одну или несколько ссылок на публичные публикации. Короткие видео, фото и музыка "
        "загружаются автоматически. Для длинных видео выберите доступное качество или аудио.",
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
    "language": ("Выберите язык", "Choose a language", "Tilni tanlang"),
    "language_saved": ("Язык сохранён.", "Language saved.", "Til saqlandi."),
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
    "processing": ("🔍 Обрабатываю ссылку...", "🔍 Checking the link...", "🔍 Havola tekshirilmoqda..."),
    "downloading": ("⏳ Скачиваю файл...", "⏳ Downloading...", "⏳ Fayl yuklanmoqda..."),
    "preparing": ("⚙️ Готовлю файл...", "⚙️ Preparing the file...", "⚙️ Fayl tayyorlanmoqda..."),
    "uploading": ("📤 Отправляю файл...", "📤 Sending the file...", "📤 Fayl yuborilmoqda..."),
    "retry": ("⏳ Повторяю попытку...", "⏳ Retrying...", "⏳ Qayta urinilmoqda..."),
    "done": ("✅ Готово!", "✅ Done!", "✅ Tayyor!"),
    "cancel": ("Отмена", "Cancel", "Bekor qilish"),
    "cancel_none": ("Активных загрузок нет.", "There are no active downloads.", "Faol yuklashlar yo‘q."),
    "profile": (
        "{tier}\nЛимит за день (UTC): {used}/{limit}\nБонусные загрузки: {credits}",
        "{tier}\nDaily usage (UTC): {used}/{limit}\nBonus downloads: {credits}",
        "{tier}\nKunlik foydalanish (UTC): {used}/{limit}\nBonus yuklashlar: {credits}",
    ),
    "referral": (
        "{link}\nПриглашено: {total}\nНаград получено: {paid}\nНачислим {reward} загрузок после "
        "{minimum} успешных загрузок разных публикаций у нового пользователя.",
        "{link}\nInvited: {total}\nRewards earned: {paid}\nEarn {reward} downloads when a new user "
        "successfully downloads {minimum} different posts.",
        "{link}\nTaklif qilinganlar: {total}\nOlingan mukofotlar: {paid}\nYangi foydalanuvchi "
        "{minimum} ta turli postni muvaffaqiyatli yuklasa, sizga {reward} ta yuklash beriladi.",
    ),
    "premium": (
        "Premium · {price} ⭐ за 30 дней\nДо {limit} загрузок в сутки, приоритет и загрузка файлов "
        "до {size} МБ. Без рекламы. Автопродление можно отключить здесь.",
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
    "choose": ("Выберите формат", "Choose a format", "Formatni tanlang"),
    "audio": ("{format} · аудио", "{format} · audio", "{format} · audio"),
    "convert": ("Скачать MP3", "Download MP3", "MP3 yuklash"),
    "mb": ("МБ", "MB", "MB"),
    Code.URL: ("Пришлите корректную ссылку.", "Send a valid link.", "To‘g‘ri havola yuboring."),
    Code.PLATFORM: (
        "Источник ссылки не поддерживается.",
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
        "❌ Не удалось скачать файл. Попробуйте другую ссылку.",
        "❌ Couldn’t download the file. Try another link.",
        "❌ Fayl yuklanmadi. Boshqa havolani sinab ko‘ring.",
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
        "Файл превышает лимит. Выберите меньшее качество или проверьте /premium.",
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
        "Сервис временно недоступен. Попробуйте позже.",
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
