# SaveAsBot va Unmarked Robot mosligi

`MATCHED` aynan jadvalda yozilgan xatti-harakat har ikki tomonda dalilga ega bo‘lganida qo‘llanadi. `BETTER` faqat jadvaldagi aniq qo‘shimcha imkoniyatga tegishli. `NOT VERIFIED` uchun hali yetarli solishtirma dalil yo‘q. [SaveAsBot dalillari](references/saveasbot/messages/observations.md) va [Unmarked Robot dalillari](references/unmarked/messages/observations.md).

| Kategoriya va ssenariy | SaveAsBot | Unmarked Robot | Holat |
| --- | --- | --- | --- |
| Buyruqlar va interfeys, `/start` orqali havolani bevosita yuborish yo‘riqnomasi | Bir xabarda havola so‘raydi, `SA-002`. | Bir brendlangan xabarda havola so‘raydi, `UR-001`. | MATCHED |
| `/help` va havolasiz matn | Umumiy rad javobida platformalar ro‘yxati, `SA-003/004`. | `/help` yo‘riqnoma beradi, havolasiz matn bitta tuzatish taklifi va yordam tugmasini oladi, `UR-001`. | PARTIALLY MATCHED |
| Telegram buyruqlar menyusi, inline va reply tugmalari | Desktop’da menyu ko‘rindi, tarkibi o‘qilmadi. | Buyruq doiralari, inline format va tillar, `UR-001/002`. | NOT VERIFIED |
| Til | Tekshirilgan profil va javoblar ruscha. | Ruscha boshlang‘ich til va inglizcha/o‘zbekcha tanlov, `UR-001`. | PARTIALLY MATCHED |
| Instagram, TikTok, Pinterest, Threads | Chat javoblarida e’lon qilingan, `SA-002/003`. | Marshrutlar, nazoratli yuklash tekshiruvi va post adapterlari. | PARTIALLY MATCHED |
| YouTube format tanlovi | Sinov havolasi rad etildi, `SA-005`. | Metama’lumotdan mavjud video/audio variantlari va tanlov `UR-002`. O‘sha CC BY havoladan jonli format ajratildi, `UR-003`. | BETTER |
| Bevosita MP4 | Sinov havolasi rad etildi, `SA-006`. | Bevosita media yo‘li va MP4 testi, `UR-003`. | BETTER |
| Facebook, X, Reddit, Vimeo, SoundCloud, Dailymotion, VK, Rutube | Yuklab olish bo‘yicha yetarli dalil yo‘q. | Kodda marshrut bor, jonli natija URL va providerga bog‘liq. | NOT VERIFIED |
| Ochiq post matnini alohida olish | Instagram va Threads uchun e’lon qilingan, `SA-003`. | Chatda bunday maxsus foydalanuvchi amali mavjud emas. | MISSING |
| Media sifati, hikoyalar, aralash karusel, caption va preview | Nazoratli fayl taqqoslash ochiq. | Telegram turlari va guruhlash integratsiya sinovlarida qamrab olingan. | NOT VERIFIED |
| Loading, status tahriri va o‘chirilishi | Muvaffaqiyatli yuklash bo‘yicha vaqtli ssenariy ochiq. | Qayta ishlatiladigan status, bekor qilish va muvaffaqiyatda o‘chirish, `UR-002`. | NOT VERIFIED |
| Xatolar va tiklanish | Havolasiz matn, bevosita MP4 va YouTube rad javoblari, `SA-004/005/006`. | Xato kodi, foydalanuvchi tili, cheklangan retry va format almashtirish. | PARTIALLY MATCHED |
| Cache, tezlik va resurs sarfi | Sovuq/issiq yuklash va ichki metrikalar bo‘yicha dalil yo‘q. | PostgreSQL/Redis, `file_id`, birlashgan ishlar va mahalliy o‘lchovlar. | NOT VERIFIED |
| Xavfsizlik va admin | Ichki boshqaruv kuzatilmagan. | Owner tekshiruvi, egress, kesh va regressiya testlari. | NOT VERIFIED |
| Bir xil sharoitdagi jonli media yetkazish benchmarki | Tekshirilgan umumiy ochiq media namunalarida fayl qaytmadi. | Mahalliy integratsiya va protsessor sinovlari. | BLOCKED |
