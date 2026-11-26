# Unmarked Robot benchmarki

`BENCHMARK VERIFIED` · 2026-11-26, Asia/Tashkent. Bazaviy commit `4901c04`. Windows, Python 3.13.17, PostgreSQL 17.12 va Redis 8.10.2. Har ikki versiya uch martadan ishlatildi. Jadvalda uch bosqichda olingan percentillarning medianasi keltirilgan.

## UR-B01 · Havolani tanish

Har ishlatishda 4 000 o‘lchov olindi. Zich xabarda 100 ta URL, 50 ta Telegram entity va emoji bor. Ko‘rsatkichlar mikrosekundda.

| Xabar | Oldingi p50 / p95 / p99 | Yangilangan p50 / p95 / p99 |
| --- | ---: | ---: |
| Bitta havola | 4,50 / 6,50 / 9,10 | 3,90 / 5,30 / 9,80 |
| 100 ta havola | 979,15 / 1 565,74 / 2 055,15 | 265,75 / 389,30 / 555,74 |

Zich xabar medianasi 73% qisqardi. Bitta havola uchun p99 0,70 µs ko‘tarildi. [Xom o‘lchovlar](references/unmarked/benchmarks/url-recognition.jsonl)

## UR-B02 · Mahalliy cold va warm oqimlari

Navbat, Redis va PostgreSQL haqiqiy xizmatlarda ishladi. Processor va Telegram javoblari nazorat qilinadigan local test double orqali o‘lchandi. Status javobiga 130 ms kechikish qo‘yildi. Jami 1 320 vazifada yetkazish yakunlandi. Barcha delivery percentillari millisekundda.

| Holat | Oldingi p50 / p95 / p99 | Yangilangan p50 / p95 / p99 | Birinchi status p50, oldin → keyin |
| --- | ---: | ---: | ---: |
| 10 cold | 632 / 681 / 681 | 606 / 662 / 662 | 331 → 306 |
| 10 warm | 196 / 229 / 229 | 154 / 172 / 172 | Bitta media xabari |
| 50 cold | 1 886 / 2 536 / 2 689 | 1 562 / 2 348 / 2 627 | 521 → 492 |
| 50 warm | 715 / 881 / 978 | 678 / 873 / 917 | Bitta media xabari |
| 100 ta so‘rov, bitta cold manba | 1 490 / 1 820 / 2 121 | 1 703 / 2 032 / 2 168 | 691 → 844 |

100 ta bir xil URL yuklamasida ikkala versiya bitta protsessor so‘rovi, bitta upload va 99 ta `file_id` yuborishni bajardi. Yangilangan versiyada bu yuklamaning median delivery vaqti 14% oshdi. 50 cold holatida Python CPU 2,48 → 2,12 s va peak RSS 230,1 → 229,9 MB bo‘ldi. Bir xil manba yuklamasida 1,75 → 2,03 s va 231,2 → 231,6 MB bo‘ldi. O‘zgarishlarni alohida ajratish uchun uchta yugurish yetarli emas. [Xom o‘lchovlar](references/unmarked/benchmarks/pipeline.jsonl)

## UR-B03 · Media bosqichlari

Har platforma uchun sakkiztadan lokal MP4 sinovi ikkala versiyada muvaffaqiyatli o‘tdi. Provider metadata 25 ms bilan modellashtirildi. Video haqiqiy loopback HTTP orqali o‘qildi. Jadvaldagi p50 ko‘rsatkichlari millisekundda, alohida bosqich medianalari total medianasi bilan aynan yig‘ilmasligi mumkin.

| Marshrut | Yangilangan metadata / download / processing | Umumiy p50, oldin → keyin |
| --- | ---: | ---: |
| Instagram | 25,33 / 5,31 / 49,44 | 93,56 → 82,83 |
| TikTok | 25,47 / 4,19 / 48,67 | 84,36 → 98,96 |
| YouTube 360p | 25,30 / 18,33 / 53,89 | 82,94 → 95,13 |
| Facebook | 25,24 / 4,61 / 47,62 | 100,84 → 80,23 |
| Pinterest | 25,27 / 5,82 / 48,90 | 95,30 → 87,90 |

Mos MP4 barcha sinovda FFprobe orqali tekshirildi va FFmpeg konvertatsiyasi ishga tushmadi. Media subprocess boshlanishi va importi nazoratli sinovda 682,24 → 803,10 ms p50 bo‘ldi. Alohida p95/p99, disk yozish va nazoratli DNS/TCP natijalari o‘lchov faylida bor. [Xom o‘lchovlar](references/unmarked/benchmarks/processor-stages.jsonl)

## Jonli manbalar

`OBSERVED`. Mahalliy worker tashqarisida haqiqiy egress va protsessor orqali MDN CC0 MP4 1/1 va Blender’ning YouTube CC BY videosi uchun metama’lumot hamda tanlangan variant 1/1 o‘tdi. Pytest sessiya vaqti mos ravishda 5,50 s va 38,75 s. Bu vaqtlarga sinov setup’i va disk tozalash ham kiradi. [Jonli test](tests/test_live.py) va [sinov dalili](references/unmarked/messages/observations.md)

`UNKNOWN`. SaveAsBot shu ikkita manbani rad etdi. Umumiy muvaffaqiyatli media fixture bo‘lmagani uchun uning delivery vaqti, comparative p50/p95/p99 va upload throughput aniqlanmadi. Mahalliy jadval test double orqali yuborishni o‘lchaydi. Jonli Telegram upload va joriy provider ichki bosqichlari bo‘yicha alohida o‘lchov yo‘q. Avvalgi release o‘lchovlarini [mavjud hisobot](benchmarks/instant-delivery-report.md) saqlaydi. [SaveAsBot kuzatuv vaqti](references/saveasbot/benchmarks/observed.md)

```powershell
python -m benchmarks.url_recognition --runs 4000
python -m benchmarks.run --users 10 50 --shared --ack-ms 130
python -m benchmarks.lifecycle --runs 8
```
