# DentAI Clinic Agent — AI Receptionist, Dental Doctor Advisor & Appointment Automation

O'zbekiston stomatologiya va xususiy tibbiyot klinikalari uchun **24/7 AI Administrator, Shifokor-Maslahatchi, Qabulga Yozish (CRM) va B2B ROI Hisoblagich** tizimi (`Orzu Stom Clinic` namunaviy ma'lumotlar bazasi bilan).

---

## 🚀 Render.com Web Service (Free Tier) da Bepul Ishga Tushirish Qo'llanmasi

Render.com bepul tarifida (**Free Web Service**) ilova uzluksiz ishlashi uchun veb-server Render beradigan `$PORT` ni ochishi va shu jarayonning o'zida orqa fonda (`asyncio.create_task`) Telegram botni ishga tushirishi shart. Loyiha buning uchun **100% tayyorlangan**.

### 1. Asosiy Arxitektura (`main.py` + `app/telegram_bot.py`)
- **`main.py` (Asosiy kirish nuqtasi):**
  - FastAPI orqali `0.0.0.0:$PORT` portini ochadi.
  - `GET /health` va `GET /api/health` manzillarida `200 OK` (`{"status": "ok", "telegram_bot": ...}`) qaytaradi.
  - FastAPI `lifespan` ichida `asyncio.create_task(start_telegram_bot(handle_signals=False))` yordamida `app/telegram_bot.py` ni orqa fonda bir vaqtda ishga tushiradi.
  - Barcha `/api/*` endpointlarni va qurilgan Web Dashboard (`dist/`) interfeysini xizmat qiladi.
- **`requirements.txt`:** `fastapi`, `uvicorn[standard]`, `aiogram`, `google-genai`, `python-dotenv`, `pydantic`, `httpx`, `aiofiles`, `python-multipart` kutubxonalarini o'z ichiga oladi.
- **`render.yaml`:** Render Blueprint orqali 1-klikda avtomatik sozlash fayli.

---

### 2. Render.com Sozlamalari (Build & Start Commands)

Render.com da **New + $\rightarrow$ Web Service** bo'limiga kirib, GitHub repozitoriyangizni ulang va quyidagi qiymatlarni kiriting:

| Sozlama (Field) | Qiymat (Value) |
| :--- | :--- |
| **Runtime / Environment** | `Python 3` |
| **Region** | `Frankfurt (EU Central)` yoki `Singapore` |
| **Instance Type** | `Free` ($0 / month) |
| **Build Command** | `pip install -r requirements.txt` |
| **Start Command** | `uvicorn main:app --host 0.0.0.0 --port $PORT` |
| **Health Check Path** | `/health` |

> **Maslahat (Web UI + Python birgalikda):** Agar Render serverida React Web UI (`dist/`) ham avtomatik qurilishini xohlasangiz, Build Command sifatida quyidagini yozishingiz mumkin:
> `npm install && npm run build && pip install -r requirements.txt`

---

### 3. Environment Variables (Render Dashboard $\rightarrow$ Environment)

Render.com ning **Environment** bo'limiga quyidagi o'zgaruvchilarni qo'shing:

| Key | Value (Misol) | Tavsif |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | `AIzaSy...` | Google AI Studio (Gemini) API kaliti |
| `TELEGRAM_BOT_TOKEN` | `<@BotFather tokeni>` | Bemorlar boti tokeni (kodga yozilmaydi!) |
| `TELEGRAM_ADMIN_BOT_TOKEN` | `<@BotFather tokeni>` | Klinika egasi boti tokeni |
| `ADMIN_PASSWORD` | `<kuchli parol>` | Klinika egasi paroli. O'rnatilmasa admin panel yopiq |
| `ADMIN_TOKEN_SECRET` | `<uzun tasodifiy qator>` | Admin tokenlarini imzolash |
| `WEBHOOK_SECRET` | `<tasodifiy qator>` | Make.com/ManyChat `X-Webhook-Secret` sarlavhasi |
| `USE_AGENTS` | `1` | Ko'p-agentli miyani yoqish (`0` = eski mantiq) |
| `PYTHON_VERSION` | `3.11.9` | Tavsiya etilgan Python versiyasi |
| `DATABASE_PATH` | `dentai.db` | SQLite ma'lumotlar bazasi fayli |

---

### 4. Lokal Tekshirish (Local Run)

```bash
# 1. Python kutubxonalarini o'rnatish
pip install -r requirements.txt

# 2. Server va Telegram Botni bir vaqtda ishga tushirish
uvicorn main:app --host 0.0.0.0 --port 10000
# yoki:
python main.py
```


---

## Ko'p-agentli miya (`app/agents/`)

Bitta katta promptli AI o'rniga ish bo'lib berilgan: **Router** xabar niyatini aniqlaydi va uni mutaxassis agentga beradi
(shoshilinch holat, operator, qabulni boshqarish, lokatsiya, e'tirozlar, qabulga yozish, narx/ma'lumot).
Har bir AI javobi yuborilishidan oldin **guard** tomonidan tekshiriladi (til, uzunlik, to'qilgan narx/vaqt/shifokor, dori maslahati,
yolg'on "yozib qo'ydim"). Yoqish: `USE_AGENTS=1`. Batafsil: `QOLLANMA.md`.

Sinovlar: `python -m unittest discover -s tests -v`
