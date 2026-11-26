# Sinovlar

`OBSERVED`. Izolyatsiyalangan PostgreSQL 17.12 va Redis 8.10.2, Windows va Python 3.13.17 bilan mahalliy to‘liq test to‘plami 122 ta o‘tgan va 1 ta jonli test o‘tkazib yuborilgan natijani berdi. Alembic `upgrade head` va `check` ishladi. Ruff va mypy tekshiruvlaridan o‘tdi.

| Ssenariy | Kutilgan va amaldagi natija |
| --- | --- |
| Telegram entity’lari va Unicode | Emoji, ustma-ust entity va qavsli havola tartibi saqlandi. |
| Kirish parametrli havola | Oldindan yozilgan umumiy Redis/PostgreSQL fayl identifikatori ikki foydalanuvchiga berilmadi. Har so‘rov yangi protsessor ishiga aylandi. |
| Format callback javobi eskirishi | Saqlangan 720p tanlov navbatda paydo bo‘ldi. |
| Avvalgi imkoniyatlar | Admin doirasi, ruscha boshlang‘ich til, til tanlash, yo‘naltirish, lease, retry, media guruhlari, cache tiklanishi va FFmpeg sinovlari o‘tdi. |

```powershell
python -m ruff check .
python -m ruff format --check .
python -m mypy unmarked
python -m alembic upgrade head
python -m alembic check
python -m pytest -ra
```

Integratsiya testlari faqat maxsus `_test` PostgreSQL bazasi va Redis `/15` bilan ishlatiladi. Jonli provider sinovi uchun [README’dagi public fixture sozlamalari](README.md#live-smoke-tests) ishlatiladi. Mahalliy Telegram integratsiyasi boshqariladigan Bot API test double bilan bajarildi.

`OBSERVED`. Dastlab o‘tkazib yuborilgan jonli test keyin ikki marta haqiqiy media protsessor va egress bilan bajarildi. MDN CC0 MP4 va Blender’ning YouTube videosi alohida urinishlarda muvaffaqiyatli o‘tdi. [Dalillar](references/unmarked/messages/observations.md)
