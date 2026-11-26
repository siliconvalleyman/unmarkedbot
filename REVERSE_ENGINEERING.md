# SaveAsBot tashqi kuzatuvi

Kuzatuv sanasi 2026-11-26, Asia/Tashkent. Telegram Desktop orqali mavjud Telegram sessiyasida oddiy buyruqlar va ochiq sinov havolalari yuborildi. Kuzatuv botning ochiq profili va chatdagi javoblar bilan cheklangan. Har bir holatga `SA-*` identifikatori berildi.

| Vosita | Natija | Dalil turi |
| --- | --- | --- |
| Telegram ochiq profili | Ochiq profil va ishga tushirish tugmasi o‘qildi. | OBSERVED |
| Telegram Desktop | Buyruqlar, havolasiz matn va ochiq havolalarga kelgan javoblar o‘qildi. | OBSERVED |
| REA MCP | Sessiyada REA vositasi topilmadi. Rasmiy qo‘llanmada Telegram botlari bilan oddiy chat sinovi uchun adapter topilmadi. Mavjud Desktop sessiyasi bu sinovlarni bajardi. | OBSERVED |
| Telethon | Mahalliy virtual muhitda o‘rnatilmagan. Telegram Desktop sessiyasi ishlagani uchun qo‘shimcha API ilovasi va sessiya yaratilishiga ehtiyoj bo‘lmadi. | OBSERVED |
| Python, Git va media vositalari | Python 3.13.17, Git 2.56.1, FFmpeg 9.0.2, FFprobe 4.0.2 va Deno 2.9.8 aniqlandi. | OBSERVED |
| Test va profillash | Pytest, Ruff va mypy oldindan mavjud lokal vositalardan ishlatildi. Benchmark skriptlari repozitoriyda mavjud. | OBSERVED |

Manbalar [REA rasmiy repozitoriysi](https://github.com/morluto/rea), [Telethon autentifikatsiya qo‘llanmasi](https://docs.telethon.dev/en/stable/basic/signing-in.html) va [SaveAsBot profili](https://t.me/SaveAsBot).

[Qaydlar](references/saveasbot/messages/observations.md) kuzatuv matni va ochiq sinov havolalarini saqlaydi. [Platformalar](SAVEASBOT_ANALYSIS.md), [interfeys](UI_UX_ANALYSIS.md) va [moslik jadvali](FEATURE_PARITY.md) shu identifikatorlarga tayanadi.
