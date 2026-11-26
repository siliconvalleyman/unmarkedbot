# Unmarked Robot dalillari

Sana 2026-11-26, Asia/Tashkent. Shaxsiy akkauntlarsiz izolyatsiyalangan mahalliy test muhiti ishlatildi.

| ID | Sinov | Xabarlar va boshqaruv | Dalil |
| --- | --- | --- | --- |
| UR-001 | `/start`, `/help`, havolasiz matn va til tanlash | Brend nomi bilan bitta start xabari. Yordam va til callback’lari mavjud. Manbasiz matn yuborilganda havola so‘raladi. | OBSERVED, Telegram Bot API test double va PostgreSQL/Redis. |
| UR-002 | YouTube uzun format, avtomatik qisqa post, yuklash xatosi | Holat xabari format menyusiga tahrirlanadi. Mavjud video va audio variantlari ko‘rsatiladi. Fayl yetkazilganda status o‘chiriladi. Eski callback javobi download’ni to‘xtatmadi. | OBSERVED, integratsiya testlari. |
| UR-003 | MDN CC0 MP4 va Blender YouTube videosi | Lokal protsessor MDN videosini validatsiya qildi. YouTube uchun formatlarni topdi va mavjud video variantidan fayl yaratdi. | OBSERVED, jonli provider sinovi, Bot API’ga fayl yuborilmadi. |
| UR-004 | Oldingi `file_id`, yangi so‘rov va kirish parametrli havola | Ochiq manbaning warm so‘rovi `file_id` orqali boradi. Access-parametrli ikki so‘rovning har biri yangi media tekshiruvini talab qildi. | OBSERVED, integratsiya testlari va eski kesh yozuvlari. |
