# Xavfsizlik auditi

| Nazorat | Tekshiruv |
| --- | --- |
| Bot tokeni va sozlamalar | `SOURCE CODE VERIFIED`. `.env` Git’dan chiqarilgan, token va baza DSN’i pydantic `repr`idan yashirilgan. Desktop sessiya fayli o‘qilmadi. |
| Admin ruxsati | `SOURCE CODE VERIFIED`. Xususiy chat va yagona `ADMIN_USER_ID`; ushbu oqim regressiya sinovlari bilan tekshirildi. |
| URL va SSRF | `SOURCE CODE VERIFIED`. HTTP(S) marshrutlari, ruxsat etilgan platformalar, redirect tekshiruvlari, public IP filtri, aralash public/private DNS javobini rad etish va izolyatsiyalangan Compose egress. |
| Buyruq va fayl xavfsizligi | `SOURCE CODE VERIFIED`. Subprocess argumentlari ro‘yxat orqali uzatiladi. Spool ish identifikatori, fayl nomi, yo‘l va hajm tekshiruvlari mavjud. |
| Kesh va access | `SOURCE CODE VERIFIED`. Imzo va access query bilan kelgan manbalar hamda query’li bevosita/generic manbalar umumiy cache’dan chetlatildi. Regressiya testi avvalgi Redis va PostgreSQL yozuvlarini ham chetlab o‘tishni tasdiqlaydi. |
| Yuklama va loglar | `SOURCE CODE VERIFIED`. Navbat va concurrency, hajm, disk, deadline, backoff va Telegram pacing chegaralari mavjud. Diagnostika belgilangan bosqich, raqamli vaqt va request ID qayd etadi. |
| Dependency auditi | `OBSERVED`. Mahalliy 39 ta Python distributivining aniq versiyasi PyPI advisories bo‘yicha tekshirildi. Sakkizta yozuv faqat lokal `pip 26.0.1` uchun qaytdi. Lokal virtual muhit `pip 26.2.2` ga yangilandi. Ushbu relizda PyPI ro‘yxati bo‘sh va `pip check` o‘tdi. |

`UNKNOWN`. Provider darajasida himoya holati oʻzgargan oddiy URL uchun oldingi ochiq tekshiruv konfiguratsiyadagi TTL davomida ishlashi mumkin. URL query qoidasi keng tarqalgan parametrlarni qamrab oladi va providerning kelajakdagi barcha access URL shakllarini kafolatlamaydi. [Kesh konfiguratsiyasi](README.md)

PyPI tekshiruvi mahalliy Python muhitiga tegishli. Production image va operatsion tizim paketlari skanerlanmagan. [PyPI release JSON](https://docs.pypi.org/api/json/#get-a-release) va [pip 26.2.2 relizi](https://pypi.org/project/pip/26.2.2/)
