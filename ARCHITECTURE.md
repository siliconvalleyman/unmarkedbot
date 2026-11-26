# Unmarked Robot arxitekturasi

`SOURCE CODE VERIFIED`. Windows 10.0.26300 va Python 3.13.17 mahalliy tekshiruv uchun ishlatildi. Dockerfile Python 3.12, Deno va Linux FFmpeg/FFprobe ishlatadi. Docker CLI mahalliy `PATH`da topilmadi. Repozitoriy Compose topologiyasini beradi. Amaldagi hosting provayderi va production resurslari tashqaridan tekshirilmagan. [Dockerfile](Dockerfile) va [Compose](docker-compose.yml)

| Qism | Vazifa |
| --- | --- |
| Aiogram bot | Polling yoki webhook orqali xabarlar, URL marshruti, til va owner amallari. |
| PostgreSQL va Alembic | Ish holati, lease, deadline, yuborilgan elementlar, foydalanuvchi sozlamalari, audit va fayl identifikatorlari. |
| Redis | Ishga tayyor va kechiktirilgan navbat, qabul limiti, qisqa kesh, taqsimlangan lock, yuborish tezligi, health heartbeat. |
| Async worker | Navbatni tiklash, admission va lease tekshiruvi, protsessorni chaqirish, yuklash va tarixga yozish. |
| Media protsessor | Cheklangan subprocess, yt-dlp, gallery-dl, Threads metadata, Pillow, FFmpeg/FFprobe. |
| Egress va Telegram API | Protsessorning public IP tekshiruvli proxy yo‘li. Bot va worker Telegram Bot API’ga ulanadi. Ixtiyoriy lokal Telegram Bot API Compose profili bor. |

Asosiy sozlamalar `BOT_TOKEN`, `ADMIN_USER_ID`, `DATABASE_URL`, `REDIS_URL`, `PROCESSOR_URL`, `PROXY_URL`, `BOT_API_URL` va `.env.example` dagi limitlardir. `POSTGRES_PASSWORD` Compose uchun ishlatiladi. Konfiguratsiya va haqiqiy qiymatlar o‘zgartirilmadi. [Namuna](.env.example)

`SOURCE CODE VERIFIED`. Worker va protsessor alohida concurrency chegarasiga ega. Lease va Redis lock ishning takrorlanishini kamaytiradi. HTTP sessiyalar worker va egressda qayta ishlatiladi, DNS javoblari qisqa muddatga keshlanadi, yuborish bot namespace bo‘yicha tezlikka bo‘ysunadi. PostgreSQL navbatni Redis uzilishidan keyin qayta to‘ldiradi. Ko‘p replika natijalari va production tarmoq yuklamasini tekshirish ochiq. [Yuklash mexanizmi](DOWNLOAD_ENGINE.md)
