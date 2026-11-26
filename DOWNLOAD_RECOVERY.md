# Yuklash mexanizmi tiklanish hisoboti

2026-11-26, Asia/Tashkent. Bazaviy versiya `629e5a1`. Jonli sinovlarda bir xil to‘rtta ochiq litsenziyali manba mahalliy egress va protsessordan o‘tkazildi. To‘liq media fayli hosil bo‘lishi bo‘yicha natija **2/4 → 3/4**.

## Asl sabab va taqqoslash

`Code.RESTRICTED` mahalliylashtirishda «Материал закрыт или требует доступа» deb ko‘rsatilardi. Oldin oddiy HTTP 401 va 403, CAPTCHA belgisi, haqiqiy yopiq post, noto‘g‘ri redirect va extractor ichki login talabi shu kodga tushardi. gallery-dl shu kodni qaytarsa, yt-dlp fallback’i ishlamasdi. Media CDN 403 qaytarganda eski variant qayta olinmasdi. [Xatolar](unmarked/errors.py) · [Yuklash oqimi](unmarked/media_child.py)

| Manba | SaveAsBot natijasi | Bazaviy protsessor | Yangilangan protsessor |
| --- | --- | --- | --- |
| Instagram Messier 2, `/p/` rasm | 1080×1080 foto, 07:32 | `restricted`, metadata, 2,312 s | gallery-dl 401. Ommaviy embed shu postni `GraphImage` sifatida tasdiqladi. 1080×1080 rasm, 401 836 bayt, 3,977 s. |
| Vimeo Big Buck Bunny | Platforma rad javobi, 07:33 | `restricted`, 3,002 s | yt-dlp web klienti login talab qildi. Rasmiy oEmbed orqali player bir urinishda 401, keyingi urinishda 720p/360p/272p tanlovini 7,484 s ichida berdi. 360p fayl urinishining 120 s sinov vaqti tugadi. |
| YouTube Big Buck Bunny, `watch` | Shu havola avvalgi kuzatuvda rad etilgan | 360p fayl, 51,892 s, format tekshiruvi 8,271 s | 360p fayl, 62,144 s, format tekshiruvi 9,114 s. |
| MDN bevosita CC0 MP4 | Shu havola avvalgi kuzatuvda rad etilgan | MP4, 5,832 s | MP4, 5,282 s. |

SaveAsBot uchun Telegram’dagi tashqi javoblar qayd etildi. Telegram vaqt belgisi daqiqa aniqligida. Instagram rasm manbasi va krediti ESA/Hubble & NASA, G. Piotto et al. [Instagram posti](https://www.instagram.com/p/Bv4z-61lpON/) · [Rasm manbasi](https://esahubble.org/images/potw1913a/) · [Foydalanish shartlari](https://esahubble.org/copyright/) · [Vimeo filmi](https://vimeo.com/1084537) · [Avvalgi kuzatuvlar](references/saveasbot/messages/observations.md)

## Tuzatishlar

- HTTP 401, oddiy 403, aniq yopiq media, CAPTCHA, 404, 410, 429, 503, timeout, extractor va fayl yuklash xatolari alohida qayd etiladi. Eski `restricted` tarixi va uch tildagi xabarlar ishlaydi.
- gallery-dl ochiq Instagram videosi uchun `merged` HTTP variantini so‘raydi. Yopiq media, tasdiqlangan autentifikatsiya talabi va CAPTCHA dalili fallback’ni to‘xtatadi. Galereya endpointining oddiy HTTP 401/403 javobida ommaviy embed tekshiriladi. Effektiv rasm faqat mos post identifikatori, bitta `GraphImage` va Instagram CDN manzili tasdiqlanganda olinadi. Standart HTTP klienti bilan embed shu rasmni ko‘rsatdi, avvalgi brauzerga o‘xshash User-Agent bilan shu HTML’da media elementi yo‘q edi.
- CDN yoki format snapshot variantlari 403/404/410 da yangilanadi. Eski va yangi manzil bir xil bo‘lsa, aynan o‘sha variantga ikkinchi yuklash ketmaydi. Provider so‘ragan `Retry-After` va ish muddatlari saqlanadi.
- Vimeo uchun extractor darajasidagi xatodan so‘ng rasmiy oEmbed shu video identifikatoriga e’lon qilgan ochiq player tekshiriladi. Maxfiy hashli variantlar bu yo‘lga kirmaydi. [Vimeo embed qoidalari](https://help.vimeo.com/hc/en-us/articles/12426259908881-How-to-embed-my-video/)
- Diagnostika platforma, request ID, bosqich va vaqti, extractor ketma-ketligi, fallback sababi, HTTP status, urinish va yakuniy natijani qayd etadi. 429 qaytganda worker tegishli providerga yangi yuklashni kutdiradi. Ishlaydigan `file_id` yo‘li saqlandi.
- Pindagi yt-dlp `2026.11.23` va gallery-dl `1.32.21` rasmiy barqaror relizlarga mos. `pip check` o‘tdi. Ochiq Instagram embed oddiy HTTP orqali ishladi. [yt-dlp relizi](https://github.com/yt-dlp/yt-dlp/releases/tag/2026.11.23) · [gallery-dl relizi](https://github.com/mikf/gallery-dl/releases/tag/v1.32.21)

## Benchmark

Nazoratli sinovda ochiq media uchun birinchi yo‘l qasddan ishlamagan 200 holat bor edi. Oddiy gallery 403 bergan 100 holat boshqa ochiq extractor orqali tiklandi. Eski CDN 403 bergan qolgan 100 holat yangi variant orqali tiklandi. Xato `restricted` tasnifi **200/200 → 0/200**, tiklanish **0/200 → 200/200**. Avtorizatsiya yoki rate limit qaytargan 200 nazorat holatida yuklash boshlanmadi.

| Mahalliy Telegram yetkazish yuklamasi | Oldingi p50 / p95 | Yangilangan p50 / p95 | `file_id` |
| --- | ---: | ---: | ---: |
| 10 cold | 735 / 773 ms | 705 / 751 ms | 0/10 |
| 10 warm | 250 / 294 ms | 360 / 410 ms | 10/10 |
| 50 cold | 2 103 / 2 858 ms | 2 210 / 3 178 ms | 0/50 |
| 50 warm | 1 136 / 1 440 ms | 928 / 1 107 ms | 50/50 |
| 100 ta bir xil manba | 2 007 / 2 627 ms | 2 123 / 2 611 ms | 99/100 |

Jami 1 320 ta mahalliy vazifa yakunlandi. Jadval har bir versiyadagi uch percentil o‘lchovining medianasini ko‘rsatadi. PostgreSQL va Redis haqiqiy, provider hamda Telegram transporti nazoratli test maketi bo‘lgan. 10 warm va 50 cold yuklamalarida sekinlashish kuzatildi. Saqlangan `file_id` ulushi ikkala versiyada bir xil. [Xom o‘lchovlar](references/unmarked/benchmarks/recovery.jsonl)

Jonli Telegram orqali Unmarked Robot’dan fayl yuborish va hosting tarmog‘ida qayta o‘lchash ochiq. Facebook, TikTok, Pinterest, X, Reddit, Threads, SoundCloud va Dailymotion uchun joriy hostingdagi muvaffaqiyat foizi aniqlanmagan. Ularning mavjud yo‘llari regressiya sinovlari bilan tekshirildi.

```powershell
python -m benchmarks.recovery_paths --runs 100
python -m benchmarks.public_recovery http://127.0.0.1:8090 --follow
python -m benchmarks.run --users 10 50 --shared --ack-ms 130
```
