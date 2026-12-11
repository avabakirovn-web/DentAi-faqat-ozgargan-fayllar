# DentAI: yangi miya va xavfsizlik tuzatishlari. Qo'llanma

## 1. Nima o'zgardi (qisqacha)

**Miya endi bo'lingan.** Oldin bitta katta prompt va 8 ta asbob bilan bitta Gemini chaqiruvi hamma narsani hal qilardi. Endi:

```
Xabar → ROUTER (niyatni aniqlaydi) → mutaxassis agent → GUARD (javobni tekshiradi) → bemor
```

| Agent | Vazifasi | AI ishlatadimi |
|---|---|---|
| Triage | Kuchli og'riq, shish, to'xtamagan qon, isitma → darhol administratorga uzatadi, 103 eslatiladi | Yo'q (qat'iy shablon) |
| Handoff | "Operator kerak", norozilik | Yo'q |
| Manage | Qabulni bekor qilish (tasdiq bilan) / ko'chirish | Yo'q |
| Location | Manzil, xarita, lokatsiya pini | Yo'q |
| Booking | Ehtiyoj → vaqt taklifi → ism → telefon → tasdiq | Faqat vaqt taklifi matnini yozadi |
| Info | Narx, xizmat, shifokor, ish vaqti + insoniy sotuv | Ha |
| Objection | "Qimmat", "o'ylab ko'raman" | Ha |

**Guard** AI yozgan har bir javobni yuborishdan oldin tekshiradi: til (lotin/kirill/rus), 4 jumladan oshmasligi, bitta savol, to'qilgan narx/vaqt/shifokor/telefon, dori yoki tashxis, yolg'on "yozib qo'ydim". Buzilish topilsa AI'dan qayta yozish so'raladi, yana buzilsa tayyor shablon yuboriladi. Shuning uchun bemorga noto'g'ri javob yetib bormaydi.

**Bron bosqichlarini AI emas, kod boshqaradi.** AI qaysi bosqichda ekanini "unutib" qo'yishi mumkin emas.

## 2. Topilgan va tuzatilgan xatolar (eski koddagi)

1. **Bot tokenlari kodda ochiq yozilgan edi** (`config.py`, `server/telegram_bot.ts`). Olib tashlandi.
2. **Admin API'lar parolsiz ochiq edi** (bemorlar ro'yxati, yozishmalar, narxlarni o'zgartirish, hatto bazani tozalash). Endi imzolangan token talab qilinadi, `/api/seed/reset` o'chirilgan.
3. **Standart parol `dentai2026`** hamma joyda va ochiq matnda edi. Olib tashlandi, parol endi `ADMIN_PASSWORD` dan olinadi va bazada xeshlanadi.
4. **`/api/chat` har qanday sessiyaga ochiq edi.** Boshqa bemor nomidan yozish va yozishmasini o'qish mumkin edi. Endi faqat veb-demo (`web_...`) ochiq.
5. **Instagram webhook imzosiz edi.** Endi `META_APP_SECRET` yoki `WEBHOOK_SECRET` bilan tekshiriladi. Instagram tokeni URL'dan sarlavhaga ko'chirildi.
6. **Bir shifokorga bir vaqtga ikki bemor yozilishi mumkin edi.** Endi band vaqt rad etiladi.
7. **Shifokorning jadvalida yo'q soatga bron qilish mumkin edi.** Endi rad etiladi.
8. **Bron muvaffaqiyatsiz bo'lsa ham "tasdiqlandi" cheki yuborilardi.** Tuzatildi.
9. **Bemor familiyasi shifokornikiga o'xshasa shifokor almashib ketardi** (masalan "Jasur Aliyev" → "Dr. Timur Aliyev"). Tuzatildi.
10. **Uzun suhbatda shifokor tasodifan almashardi** (bot faqat oxirgi 10 xabarni ko'rardi). Tanlangan shifokor/sana endi bazada saqlanadi (`USE_AGENTS=1` da).
11. **"Ha" deb yozgan qaytgan bemor eski ma'lumot bilan yangi bron yaratib yuborishi mumkin edi.** Endi bron faqat ikki bosqichli tasdiqdan keyin (`USE_AGENTS=1` da).
12. "Ertaga" sanasi UTC bo'yicha hisoblanardi (Toshkent vaqtidan 5 soat farq). Toshkent vaqtiga o'tkazildi.
13. Har bir xabarda `seed_data()` qayta ishlardi (sekinlik). Tuzatildi.
14. `dentai.db` (bemorlar ma'lumoti bilan) repoga tushgan edi. `.gitignore` ga qo'shildi, fayl o'chiriladi.

## 3. SIZ QILISHINGIZ KERAK BO'LGAN ISHLAR (shu tartibda)

### Qadam 1. Tokenlarni almashtiring (eng muhimi, 5 daqiqa)
Eski tokenlar ochiq repoda bo'lgan, shuning uchun ular buzilgan deb hisoblang.
1. Telegram'da **@BotFather** → `/mybots` → bemorlar boti → **API Token → Revoke current token**. Yangi token oling.
2. Xuddi shuni ikkinchi (admin) bot uchun qiling.
3. Imkon bo'lsa, GitHub reposini **Private** qiling (Settings → General → Danger Zone → Change visibility).

### Qadam 2. GitHub'ga yuklang
Eng oson yo'l: **`DentAi-faqat-ozgargan-fayllar.zip`** ni kompyuteringizda oching va ichidagi fayllarni GitHub'da **Add file → Upload files** orqali o'z joylariga (papkalari bilan) yuklang. Yoki reponi butunlay yangilash uchun **`DentAi-toliq-loyiha.zip`** dan foydalaning.

GitHub'da qo'lda **o'chiring** (fayl ustiga kirib → ⋯ → Delete file):
- `dentai.db`, `dentai.db-shm`, `dentai.db-wal`
- `logs/clinic.log`
- `templates/admin_app.html` (mini_app.html bilan bir xil nusxa edi)

### Qadam 3. Render'da o'zgaruvchilarni kiriting
Render → servis → **Environment** → qo'shing:

| Kalit | Qiymat |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Yangi bemorlar boti tokeni |
| `TELEGRAM_ADMIN_BOT_TOKEN` | Yangi admin bot tokeni |
| `GEMINI_API_KEY` | Gemini kaliti (o'zgarmaydi) |
| `ADMIN_PASSWORD` | O'zingiz o'ylab topgan kuchli parol. **Bo'lmasa, admin panelga hech kim kira olmaydi** |
| `ADMIN_TOKEN_SECRET` | Uzun tasodifiy qator (30+ belgi) |
| `WEBHOOK_SECRET` | Tasodifiy qator (masalan 24 belgi), 4-qadamda ishlatiladi |
| `USE_AGENTS` | Avval `0`, sinagandan keyin `1` |

Ixtiyoriy: `META_APP_SECRET` (Meta dasturchilar paneli → App → Settings → Basic → App Secret), `ADMIN_TELEGRAM_ID`.

### Qadam 4. Make.com / ManyChat'ni yangilang
Instagram webhook'ga yuboradigan so'rovga **sarlavha** qo'shing:
`X-Webhook-Secret: <WEBHOOK_SECRET qiymati>`

- **Make.com:** HTTP moduli → Headers → Add item.
- **ManyChat:** External Request → Headers.

Shundan keyin sirsiz so'rovlar rad etiladi (403). Agar sarlavha qo'shmasdan `WEBHOOK_SECRET` ni o'rnatsangiz, Instagram uzilib qoladi, shuning uchun avval Make/ManyChat'ni yangilab, keyin Render'da kalitni kiriting.

### Qadam 5. Yangi miyani SINAB ko'ring (xavfsiz usul)
**A) Kompyuterda, haqiqiy Gemini bilan (tavsiya):**
```bash
pip install -r requirements.txt
export GEMINI_API_KEY="sizning_kalit"
python scripts/eval_dialogs.py
```
Skript vaqtinchalik baza ishlatadi (haqiqiy ma'lumotga tegmaydi) va har suhbat uchun nima bo'lganini chiqaradi: qaysi agent javob berdi, AI yozdimi yoki zaxira shablonmi, guard nimani ushladi. `tests/dialogs.json` ga **o'zingizning chalkashgan suhbatlaringizni** qo'shib, o'zgarishdan keyin qayta ishga tushiring.

**B) Render'da:** `USE_AGENTS=1` qiling va **alohida test botda** yozishib ko'ring. Hammasi to'g'ri bo'lsa, asosiy botda yoqing.

**Orqaga qaytarish:** `USE_AGENTS=0` ga o'zgartirsangiz, 1 daqiqada eski mantiq qaytadi (xavfsizlik tuzatishlari qoladi).

### Qadam 6. Ma'lumotlar bazasi (muhim cheklov)
`render.yaml` da `plan: free` turibdi. **Render Free'da disk vaqtinchalik:** har deploy va qayta ishga tushishda SQLite bazasi tozalanadi (bemorlar, qabullar, suhbatlar yo'qoladi). Haqiqiy klinikada ishlatishdan oldin pulli tarif + **Disk** (masalan `/var/data`, `DATABASE_PATH=/var/data/dentai.db`) yoki tashqi baza kerak.

## 4. Miyani o'zingiz sozlash

- **Qoidalar/ohang:** `app/agents/prompts/base.md` (umumiy), `info_sales.md` (sotuv tartibi), `objection.md` (e'tirozlar). Oddiy matn, kod yozish shart emas.
- **Qat'iy javoblar (3 tilda):** `app/agents/i18n.py`.
- **Tekshiruv qoidalari** (taqiqlangan so'zlar, jumla chegarasi): `app/agents/guard.py`.
- **Qaysi xabar qaysi agentga ketishi** (kalit so'zlar): `app/agents/router.py`.
- **Yangi qoida qo'shgandan keyin:** `python -m unittest discover -s tests -t . -v` (52 ta sinov, internet kerak emas).

## 5. Halol ogohlantirishlar

- Men bu yerda **haqiqiy Gemini, Telegram, Instagram va Render'ga ulana olmadim**. Agentlarning mantig'i va xavfsizlik funksiyalari 52 ta avtomatik sinovda (soxta AI bilan) tekshirilgan. Lekin **`app/main.py` dagi API himoyasi** (FastAPI kutubxonasi bu yerda o'rnatilmagan) faqat kompilyatsiya va kod ko'rigidan o'tdi, ishga tushirib ko'rilmadi. Birinchi deployda quyidagilarni tekshiring: (1) `/mini-app` ga kirib, parol bilan login qilish; (2) tokensiz `https://SIZNING-SAYT/api/users` → **401** qaytishi kerak; (3) Instagram webhook sarlavha bilan ishlashi.
- Haqiqiy Gemini javoblari sifati (ohang, tabiiylik) sinov skripti orqali sizning ko'zingiz bilan baholanishi kerak. Guard faqat xatoni to'sadi, yaxshi matnni kafolatlamaydi.
- Gemini model nomlari (`gemini-2.5-flash`, `gemini-2.0-flash`, `gemini-3-flash-preview`) eski koddan olingan. Biri o'chirilsa, `AGENT_MODELS` o'zgaruvchisi bilan almashtiring.
- Bir bemorda "kuchli og'riq" kabi so'zlar adminga xabar yuboradi. Bu SPEC.md talabi. Tish yuvganda qon ketishi shoshilinch hisoblanmaydi, "qon to'xtamayapti" esa hisoblanadi.

## 6. Atayin o'zgartirmaganlarim

- `server.ts` va `server/` (Node varianti): AI Studio preview shu bilan ishlashi mumkin. Faqat ichidagi ochiq token va parol olib tashlandi.
- `app/ai_agent.py` dagi eski ~550 qatorli zaxira "micro-dialogue" va rahbar boti (admin copilot): ishlayapti, tegilmadi. Yangi miya yaxshi ishlashiga ishonch hosil qilgach, eski zaxirani olib tashlash mumkin.
- Ko'p klinika (multi-tenant): kodda hamma narsa `clinic_id = 1` ga bog'langan. Ikkinchi klinika qo'shish uchun alohida ish kerak.
- Instagram webhook javobni shu so'rov ichida kutadi. Meta 20 soniyada javob olmasa qayta yuboradi, takroriy javob chiqishi mumkin (alohida ish).
