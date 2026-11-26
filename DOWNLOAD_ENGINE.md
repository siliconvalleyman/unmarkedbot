# Yuklash va yetkazish

1. Telegram matni va entity’lari display tartibida o‘qiladi. UTF-16 hisoblash matn bo‘laklari bo‘yicha yuradi. Normalizatsiya tasdiqlangan tracking parametrlarni olib tashlaydi va access query’larni hisobga oladi.
2. Share havolasi worker va protsessor orqali yechiladi. Egress har bir ulanishda public manzilni tekshiradi. Aniqlangan platforma va account ruxsati navbatdan ishlovga o‘tishda yana tekshiriladi.
3. Ochiq manbada qisqa Redis kesh tekshiruvi, keyin PostgreSQL’da tasdiqlangan manba va fayl ID birikmasi tekshiriladi. Yangi ishlar bir xil manba va format bo‘yicha lock orqali birlashadi.
4. Bevosita media stream orqali vaqtinchalik faylga yoziladi. Platforma media fayllari gallery-dl, Threads metadata yoki yt-dlp orqali aniqlanadi. Format menyusida faqat extractor qaytargan variantlar chiqariladi.
5. Oqimga tayyor mos MP4 FFmpeg chaqirmasdan o‘tkazilishi mumkin. Boshqa mos video stream-copy orqali remux qilinadi. Telegramga moslash yoki hajmga sig‘dirish kerak bo‘lsa konvertatsiya ishlatiladi.
6. Worker faylni Telegram’ga `file_id` yoki diskdan multipart orqali yuboradi. Caption, media turi va albom guruhlanishi Telegram chegaralariga mos. Muvaffaqiyatdan keyin holat xabari o‘chiriladi va vaqtinchalik fayllar tozalanadi.

`SOURCE CODE VERIFIED`. Imzo, access parametri yoki bevosita/generic havolada query bo‘lsa, ish provayderda yangidan tekshiriladi. U umumiy `file_id`, format menyusi, snapshot yoki redirect keshidan foydalanmaydi. Oddiy ochiq havolalar oldingi kesh kalitlarini ishlatadi. [Kesh qoidasi](unmarked/urls.py), [worker](unmarked/worker.py) va [protsessor](unmarked/processor.py)

`SOURCE CODE VERIFIED`. Vaqtinchalik xatolar cheklangan eksponensial kechikish bilan qayta uriniladi. Telegram callback javobi eskirsa, qabul qilingan format navbatga chiqadi. Telegram fayl yuborishni qabul qilib, ish checkpoint’i saqlanguncha jarayon uzilsa, alohida fayl yana yuborilishi mumkin.
