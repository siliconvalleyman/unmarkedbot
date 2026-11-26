# Ish holati

| Ish | Holat |
| --- | --- |
| Muhit, repo va me’moriy audit | Bajarildi. Windows runtime, Docker topologiyasi va mahalliy xizmatlar aniqlandi. |
| SaveAsBot tashqi tahlili va dalillar | Qisman bajarildi. Profil, `/start`, `/help`, havolasiz matn, YouTube va bevosita MP4 kuzatildi. Keyingi Desktop tekshiruvida oyna kichraygan va foydalanuvchi kiritishi aniqlangan. |
| Moslik va UI/UX | Jadval yaratildi. Unmarked Robot boshlash va yordam matni uch tilda yaxshilandi. |
| URL parsing, kesh va format ishonchliligi | O‘zgartirish va regressiya testlari bajarildi. |
| Media processing va Telegram upload | Mavjud stream-copy, disk-backed multipart va `file_id` yo‘llari nazoratli muhitda tekshirildi. Ikki jonli provider fayli lokal protsessorda yakunlandi. Jonli Telegram upload bu bosqichda bajarilmadi. |
| Admin va izolyatsiyalangan testlar | PostgreSQL/Redis bilan owner panel va regressiya testlari o‘tdi. |
| Bir xil sharoitdagi SaveAsBot va Unmarked Robot jonli benchmarki | Ochiq. Muvofiq ruxsatli manba ikkala botda muvaffaqiyatli yetkazilishi kerak. |
| Platformalar va vizual moslik | Ochiq. Ochiq platformalardagi haqiqiy media, karusel, audio, menyu, caption, preview va retry ssenariylari uchun qo‘shimcha dalil kerak. |

[Moslik](FEATURE_PARITY.md), [xavfsizlik](SECURITY_AUDIT.md), [testlar](TESTING.md) va [benchmark](PERFORMANCE_BENCHMARK.md).
