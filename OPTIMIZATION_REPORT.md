# Optimizatsiya hisoboti

| Topilma | O‘zgarish | Tekshiruv |
| --- | --- | --- |
| Har bir yangi regex match uchun matn boshidan UTF-16 hisoblanardi. Telegram entity qamrovi har match uchun qaytadan skanerlanardi. | UTF-16 pozitsiyasi bo‘lakma-bo‘lak hisoblanadi, entity chegaralari bir yo‘nalishda o‘tiladi. Ortiqcha qavslar bitta kesish bilan yechiladi. | `BENCHMARK VERIFIED`. Bir xil zich xabarda oldingi va yangi versiya o‘lchandi. |
| Telegram callback javobi xato berganda qabul qilingan format dispatch tiklovchisiga qolardi. | Format navbatga tahrir yoki callback yakunlanishidan qat’i nazar chiqariladi. | `SOURCE CODE VERIFIED` va PostgreSQL/Redis regressiya testi. |
| Query orqali kirish huquqini olib yuradigan manbalar uchun umumiy kesh ishlatilishi mumkin edi. | Tegishli manbalar umumiy fayl, redirect, format va snapshot keshidan chiqarildi. | `SOURCE CODE VERIFIED` va eski kesh yozuvlari bilan regressiya testi. |
| Mos formatlar uchun stream-copy va qayta yuborilgan `file_id` mavjud edi. | Mavjud media yo‘llari va transport saqlandi. | `SOURCE CODE VERIFIED`, media testlari va boshqariladigan cold/warm benchmark. |

[O‘lchovlar](PERFORMANCE_BENCHMARK.md) va [xavfsizlik chegaralari](SECURITY_AUDIT.md).
