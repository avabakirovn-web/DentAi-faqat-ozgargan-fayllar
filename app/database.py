import json
import os
import sqlite3
from datetime import datetime
from typing import Optional, List, Dict, Any
from app.config import config


def get_db_connection() -> sqlite3.Connection:
    """
    Returns a thread-safe SQLite connection with WAL mode enabled so FastAPI
    and the background Aiogram Telegram Bot can read/write concurrently on Render.com.
    """
    conn = sqlite3.connect(config.DATABASE_PATH, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db() -> None:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS clinics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            address TEXT NOT NULL,
            landmark TEXT NOT NULL,
            working_hours TEXT NOT NULL,
            phone TEXT NOT NULL,
            installment_info TEXT NOT NULL,
            warranty_info TEXT NOT NULL,
            telegram_bot_username TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL UNIQUE,
            full_name TEXT NOT NULL DEFAULT 'Yangi Mijoz',
            username TEXT NOT NULL DEFAULT '',
            phone TEXT NOT NULL DEFAULT '',
            language TEXT NOT NULL DEFAULT 'uz_lat',
            channel TEXT NOT NULL DEFAULT 'telegram',
            registered_at TEXT NOT NULL,
            last_active_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS doctors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            clinic_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            specialty_uz TEXT NOT NULL,
            specialty_ru TEXT NOT NULL,
            experience_years INTEGER NOT NULL,
            work_days TEXT NOT NULL,
            available_slots TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS services (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            clinic_id INTEGER NOT NULL,
            category TEXT NOT NULL,
            name_uz TEXT NOT NULL,
            name_ru TEXT NOT NULL,
            starting_price_uzs INTEGER NOT NULL,
            duration_min INTEGER NOT NULL,
            warranty TEXT NOT NULL,
            description_uz TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS appointments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            clinic_id INTEGER NOT NULL DEFAULT 1,
            user_id TEXT NOT NULL DEFAULT '',
            patient_name TEXT NOT NULL,
            patient_phone TEXT NOT NULL,
            service_name TEXT NOT NULL,
            complaint TEXT NOT NULL DEFAULT '',
            doctor_name TEXT NOT NULL,
            appointment_date TEXT NOT NULL,
            appointment_time TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'booked',
            urgency TEXT NOT NULL DEFAULT 'normal',
            channel TEXT NOT NULL DEFAULT 'telegram',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            sender TEXT NOT NULL,
            message TEXT NOT NULL,
            language TEXT NOT NULL DEFAULT 'uz_lat',
            tool_calls_json TEXT NOT NULL DEFAULT '[]',
            is_voice INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL UNIQUE,
            patient_name TEXT NOT NULL DEFAULT 'Noma''lum bemor',
            patient_phone TEXT NOT NULL DEFAULT '',
            language TEXT NOT NULL DEFAULT 'uz_lat',
            interested_service TEXT NOT NULL DEFAULT 'Umumiy konsultatsiya',
            asked_price INTEGER NOT NULL DEFAULT 0,
            has_booked INTEGER NOT NULL DEFAULT 0,
            followup_sent INTEGER NOT NULL DEFAULT 0,
            last_message TEXT NOT NULL DEFAULT '',
            last_active_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS escalations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            patient_name TEXT NOT NULL,
            patient_phone TEXT NOT NULL,
            reason TEXT NOT NULL,
            severity TEXT NOT NULL DEFAULT 'high',
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS webhook_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target TEXT NOT NULL,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            status_code INTEGER NOT NULL DEFAULT 200,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS admin_chats (
            chat_id TEXT PRIMARY KEY,
            full_name TEXT NOT NULL DEFAULT 'Klinika Rahbari',
            username TEXT NOT NULL DEFAULT '',
            registered_at TEXT NOT NULL,
            last_active_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS doctor_availability (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doctor_name TEXT NOT NULL,
            date TEXT NOT NULL,
            is_available INTEGER NOT NULL DEFAULT 1,
            start_time TEXT NOT NULL DEFAULT '',
            end_time TEXT NOT NULL DEFAULT '',
            blocked_slots_json TEXT NOT NULL DEFAULT '[]',
            reason TEXT NOT NULL DEFAULT '',
            suggested_date TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            UNIQUE(doctor_name, date)
        );

        CREATE TABLE IF NOT EXISTS schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doctor_name TEXT NOT NULL,
            date TEXT NOT NULL,
            is_available INTEGER NOT NULL DEFAULT 1,
            start_time TEXT NOT NULL DEFAULT '',
            end_time TEXT NOT NULL DEFAULT '',
            blocked_slots_json TEXT NOT NULL DEFAULT '[]',
            reason TEXT NOT NULL DEFAULT '',
            suggested_date TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            UNIQUE(doctor_name, date)
        );

        CREATE TABLE IF NOT EXISTS scheduled_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_type TEXT NOT NULL,
            appointment_id TEXT NOT NULL DEFAULT '',
            user_id TEXT NOT NULL DEFAULT '',
            channel TEXT NOT NULL DEFAULT 'telegram',
            scheduled_for TEXT NOT NULL,
            delay_hours INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS nps_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            appointment_id INTEGER NOT NULL DEFAULT 0,
            user_id TEXT NOT NULL DEFAULT '',
            patient_name TEXT NOT NULL DEFAULT '',
            doctor_name TEXT NOT NULL DEFAULT '',
            rating INTEGER NOT NULL DEFAULT 5,
            feedback_text TEXT NOT NULL DEFAULT '',
            channel TEXT NOT NULL DEFAULT 'telegram',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS admins (
            id TEXT PRIMARY KEY,
            clinic_id INTEGER NOT NULL DEFAULT 1,
            clinic_code TEXT NOT NULL DEFAULT 'ORZU01',
            telegram_id TEXT UNIQUE,
            role TEXT NOT NULL DEFAULT 'OWNER',
            password_hash TEXT NOT NULL DEFAULT '',
            full_name TEXT NOT NULL DEFAULT 'Xo''jayin (Orzu Stom Clinic)',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS patients (
            id TEXT PRIMARY KEY,
            clinic_id INTEGER NOT NULL DEFAULT 1,
            telegram_id TEXT,
            instagram_id TEXT,
            full_name TEXT NOT NULL,
            phone_number TEXT NOT NULL,
            language TEXT NOT NULL DEFAULT 'uz_lat',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS audit_logs (
            id TEXT PRIMARY KEY,
            clinic_id TEXT NOT NULL DEFAULT '1',
            actor TEXT NOT NULL DEFAULT 'system',
            action TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """
    )

    # Safe schema migrations if database existed from an earlier version
    cur.execute("PRAGMA table_info(clinics)")
    clinic_cols = {row["name"] for row in cur.fetchall()}
    if "code" not in clinic_cols:
        cur.execute("ALTER TABLE clinics ADD COLUMN code TEXT NOT NULL DEFAULT 'ORZU01'")
    if "lat" not in clinic_cols:
        cur.execute(f"ALTER TABLE clinics ADD COLUMN lat REAL NOT NULL DEFAULT {config.CLINIC_LATITUDE}")
    if "lon" not in clinic_cols:
        cur.execute(f"ALTER TABLE clinics ADD COLUMN lon REAL NOT NULL DEFAULT {config.CLINIC_LONGITUDE}")
    if "is_active" not in clinic_cols:
        cur.execute("ALTER TABLE clinics ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")
    if "created_at" not in clinic_cols:
        cur.execute("ALTER TABLE clinics ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
    if "latitude" not in clinic_cols:
        cur.execute(f"ALTER TABLE clinics ADD COLUMN latitude REAL NOT NULL DEFAULT {config.CLINIC_LATITUDE}")
    if "longitude" not in clinic_cols:
        cur.execute(f"ALTER TABLE clinics ADD COLUMN longitude REAL NOT NULL DEFAULT {config.CLINIC_LONGITUDE}")
    if "google_maps_url" not in clinic_cols:
        cur.execute(
            "ALTER TABLE clinics ADD COLUMN google_maps_url TEXT NOT NULL DEFAULT 'https://maps.google.com/?q=41.3385,69.2845'"
        )
    if "yandex_maps_url" not in clinic_cols:
        cur.execute(
            "ALTER TABLE clinics ADD COLUMN yandex_maps_url TEXT NOT NULL DEFAULT 'https://yandex.uz/maps/?pt=69.2845,41.3385&z=17&l=map'"
        )

    cur.execute("PRAGMA table_info(admins)")
    admin_cols = {row["name"] for row in cur.fetchall()}
    if "full_name" not in admin_cols:
        cur.execute("ALTER TABLE admins ADD COLUMN full_name TEXT NOT NULL DEFAULT 'Xo''jayin (Orzu Stom Clinic)'")

    cur.execute("PRAGMA table_info(audit_logs)")
    audit_cols = {row["name"] for row in cur.fetchall()}
    if "actor" not in audit_cols:
        cur.execute("ALTER TABLE audit_logs ADD COLUMN actor TEXT NOT NULL DEFAULT 'system'")
    if "details_json" not in audit_cols:
        cur.execute("ALTER TABLE audit_logs ADD COLUMN details_json TEXT NOT NULL DEFAULT '{}'")
    if "actor_id" not in audit_cols:
        cur.execute("ALTER TABLE audit_logs ADD COLUMN actor_id TEXT NOT NULL DEFAULT 'system'")
    if "payload_json" not in audit_cols:
        cur.execute("ALTER TABLE audit_logs ADD COLUMN payload_json TEXT NOT NULL DEFAULT '{}'")

    # Ensure tooth extraction (Tish oldirish - 150,000 UZS) and default admins exist if clinics are already seeded
    cur.execute("SELECT COUNT(*) AS cnt FROM clinics")
    if int(cur.fetchone()["cnt"] or 0) > 0:
        cur.execute("SELECT COUNT(*) AS cnt FROM services WHERE LOWER(name_uz) LIKE '%tish oldirish%'")
        if int(cur.fetchone()["cnt"] or 0) == 0:
            cur.execute(
                """
                INSERT INTO services (clinic_id, category, name_uz, name_ru, starting_price_uzs, duration_min, warranty, description_uz)
                VALUES (1, 'Jarrohlik', 'Tish oldirish va aql tishi jarrohligi', 'Удаление зуба и зуба мудрости', 150000, 30, 'Steril jarrohlik kafolati', 'Og''riqsiz anesteziya ostida oddiy va murakkab aql tishlarini ehtiyotkorlik bilan olish.')
                """
            )
        cur.execute("SELECT COUNT(*) AS cnt FROM doctors WHERE LOWER(name) LIKE '%jamshid%'")
        if int(cur.fetchone()["cnt"] or 0) == 0:
            cur.execute(
                """
                INSERT INTO doctors (clinic_id, name, specialty_uz, specialty_ru, experience_years, work_days, available_slots)
                VALUES (1, 'Dr. Jamshid Nurmatov', 'Jarroh-Stomatolog va Ortoped', 'Хирург-стоматолог и ортопед', 10, 'Dushanba - Shanba', '["09:30", "11:00", "14:00", "16:30"]')
                """
            )
        cur.execute("SELECT COUNT(*) AS cnt FROM admins")
        if int(cur.fetchone()["cnt"] or 0) == 0:
            cur.execute(
                """
                INSERT INTO admins (id, clinic_id, clinic_code, telegram_id, role, password_hash, is_active, created_at)
                VALUES ('adm_orzu_1', 1, 'ORZU01', NULL, 'OWNER', '', 1, ?)
                """,
                (datetime.utcnow().isoformat(),),
            )

    cur.execute("PRAGMA table_info(users)")
    user_cols = {row["name"] for row in cur.fetchall()}
    if "language_selected" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN language_selected INTEGER NOT NULL DEFAULT 0")
    if "clinic_id" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN clinic_id INTEGER NOT NULL DEFAULT 1")
    if "location_sent" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN location_sent INTEGER NOT NULL DEFAULT 0")
    if "pending_confirmation_json" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN pending_confirmation_json TEXT NOT NULL DEFAULT ''")
    if "booking_state_json" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN booking_state_json TEXT NOT NULL DEFAULT ''")
    # Xavfsizlik: ochiq repoda ma'lum bo'lgan standart parol endi hech qayerda amal qilmaydi
    cur.execute("UPDATE admins SET password_hash = '' WHERE password_hash = 'dentai2026'")

    cur.execute("PRAGMA table_info(admin_chats)")
    admin_cols = {row["name"] for row in cur.fetchall()}
    if "language" not in admin_cols:
        cur.execute("ALTER TABLE admin_chats ADD COLUMN language TEXT NOT NULL DEFAULT 'uz_lat'")
    if "language_selected" not in admin_cols:
        cur.execute("ALTER TABLE admin_chats ADD COLUMN language_selected INTEGER NOT NULL DEFAULT 0")
    if "clinic_id" not in admin_cols:
        cur.execute("ALTER TABLE admin_chats ADD COLUMN clinic_id INTEGER NOT NULL DEFAULT 1")
    if "clinic_code" not in admin_cols:
        cur.execute("ALTER TABLE admin_chats ADD COLUMN clinic_code TEXT NOT NULL DEFAULT 'ORZU01'")
    if "is_authenticated" not in admin_cols:
        cur.execute("ALTER TABLE admin_chats ADD COLUMN is_authenticated INTEGER NOT NULL DEFAULT 1")

    cur.execute("PRAGMA table_info(appointments)")
    appt_cols = {row["name"] for row in cur.fetchall()}
    if "user_id" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN user_id TEXT NOT NULL DEFAULT ''")
    if "complaint" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN complaint TEXT NOT NULL DEFAULT ''")
    if "patient_age" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN patient_age INTEGER NOT NULL DEFAULT 29")
    if "ai_summary" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN ai_summary TEXT NOT NULL DEFAULT ''")
    if "location_sent" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN location_sent INTEGER NOT NULL DEFAULT 0")
    if "reminder_sent" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN reminder_sent INTEGER NOT NULL DEFAULT 0")
    if "survey_sent" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN survey_sent INTEGER NOT NULL DEFAULT 0")
    if "scheduled_at" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN scheduled_at TEXT NOT NULL DEFAULT ''")
    if "patient_id" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN patient_id TEXT NOT NULL DEFAULT ''")
    if "doctor_id" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN doctor_id TEXT NOT NULL DEFAULT ''")
    if "service_id" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN service_id TEXT NOT NULL DEFAULT ''")
    if "reminder_response" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN reminder_response TEXT NOT NULL DEFAULT 'pending'")
    if "estimated_price_uzs" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN estimated_price_uzs INTEGER NOT NULL DEFAULT 450000")
    if "pending_reschedule_date" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN pending_reschedule_date TEXT NOT NULL DEFAULT ''")
    if "pending_reschedule_time" not in appt_cols:
        cur.execute("ALTER TABLE appointments ADD COLUMN pending_reschedule_time TEXT NOT NULL DEFAULT ''")

    for tbl in ("doctor_availability", "schedules"):
        cur.execute(f"PRAGMA table_info({tbl})")
        t_cols = {row["name"] for row in cur.fetchall()}
        if "start_time" not in t_cols:
            cur.execute(f"ALTER TABLE {tbl} ADD COLUMN start_time TEXT NOT NULL DEFAULT ''")
        if "end_time" not in t_cols:
            cur.execute(f"ALTER TABLE {tbl} ADD COLUMN end_time TEXT NOT NULL DEFAULT ''")
        if "blocked_slots_json" not in t_cols:
            cur.execute(f"ALTER TABLE {tbl} ADD COLUMN blocked_slots_json TEXT NOT NULL DEFAULT '[]'")
        if "clinic_id" not in t_cols:
            cur.execute(f"ALTER TABLE {tbl} ADD COLUMN clinic_id INTEGER NOT NULL DEFAULT 1")

    conn.commit()
    conn.close()


def is_valid_human_full_name(name: str) -> bool:
    """
    Validates that a candidate name is a real human name (First name + optional Last name)
    and NOT a Telegram/Instagram handle (@storm_99, Black_Prince, User_102) or generic placeholder.
    """
    import re as _re

    clean = (name or "").strip()
    if not clean or len(clean) < 3 or len(clean) > 65:
        return False
    if "@" in clean or "_" in clean or any(ch.isdigit() for ch in clean):
        return False

    generic_or_fake = {
        "yangi mijoz",
        "telegram mijoz",
        "web demo mijoz",
        "noma'lum bemor",
        "nomalum bemor",
        "bemor",
        "yangi bemor (chat)",
        "yangi bemor",
        "hurmatli mijoz",
        "hurmatli bemor",
        "mijoz",
        "уважаемый пациент",
        "ҳурматли мижоз",
        "ҳурматли бемор",
        "пациент",
        "клиент",
        "user",
        "admin",
        "test",
        "black prince",
        "storm",
        "shoshilinch bemor",
        "instagram mijoz",
        "ertanga tibbiy",
        "ertaga tibbiy",
        "tibbiy ko'rik",
        "tibbiy korik",
    }
    low = clean.lower()
    if low in generic_or_fake:
        return False

    words = [w for w in clean.split() if w]
    if not (1 <= len(words) <= 4):
        return False

    forbidden_tokens = {
        "user",
        "bot",
        "admin",
        "prince",
        "king",
        "queen",
        "storm",
        "wolf",
        "dark",
        "black",
        "vip",
        "pro",
        "official",
        "mijoz",
        "bemor",
        "hurmatli",
        "tish",
        "tishim",
        "ogriq",
        "og'riq",
        "ogriyapti",
        "og'riyapti",
        "implant",
        "plomba",
        "breket",
        "ertaga",
        "ertanga",
        "ertangi",
        "bugun",
        "bugungi",
        "indinga",
        "tibbiy",
        "korik",
        "ko'rik",
        "ko‘rik",
        "ko'rikka",
        "korikka",
        "qabul",
        "qabulga",
        "yozing",
        "yozilaman",
        "yozilmoqchiman",
        "shifokor",
        "shifokorga",
        "doktor",
        "stomatolog",
        "konsultatsiya",
        "maslahat",
        "boraman",
        "kelaman",
        "soat",
        "vaqt",
        "kun",
        "kuni",
        "telefon",
        "telefonim",
        "raqam",
        "raqamim",
        "kerak",
        "uchun",
        "narx",
        "narxi",
        "qancha",
        "iltimos",
        "rahmat",
        "salom",
        "assalomu",
        "alaykum",
        "ha",
        "haa",
        "xa",
        "yoq",
        "yo'q",
        "mayli",
        "albatta",
        "tasdiqlayman",
        "oldirish",
        "tozalash",
        "oqartirish",
        "klinika",
        "manzil",
        "lokatsiya",
    }
    for w in words:
        w_low = w.lower().strip(".,!?:;()\"'")
        if w_low in forbidden_tokens:
            return False
        if any(w_low.startswith(pref) for pref in ("ertag", "ertan", "tibbi", "qabul", "shifokor", "stomat", "konsult", "yozil", "tish")):
            return False
        if not _re.match(r"^[A-Za-zА-Яа-яЁёЎўҚқҒғҲҳʼ'‘’\-]{2,}$", w):
            return False

    return True


def register_admin_chat(chat_id: str, full_name: str = "", username: str = "", language: str = "") -> None:
    """Stores or updates an admin/doctor chat_id from Bot #2 in both `admin_chats` and `admins` tables."""
    if not chat_id:
        return
    init_db()
    cid = str(chat_id).strip()
    conn = get_db_connection()
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()
    lang_val = language if language in {"uz_lat", "uz_cyr", "ru"} else "uz_lat"
    lang_sel = 1 if language in {"uz_lat", "uz_cyr", "ru"} else 0
    cur.execute(
        """
        INSERT INTO admin_chats (chat_id, full_name, username, language, language_selected, registered_at, last_active_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(chat_id) DO UPDATE SET
            full_name = CASE WHEN excluded.full_name != '' THEN excluded.full_name ELSE admin_chats.full_name END,
            username = CASE WHEN excluded.username != '' THEN excluded.username ELSE admin_chats.username END,
            language = CASE WHEN ? != '' THEN excluded.language ELSE admin_chats.language END,
            language_selected = CASE WHEN ? = 1 THEN 1 ELSE admin_chats.language_selected END,
            last_active_at = excluded.last_active_at
        """,
        (
            cid,
            (full_name or "Xo'jayin").strip(),
            (username or "").strip(),
            lang_val,
            lang_sel,
            now,
            now,
            language,
            lang_sel,
        ),
    )
    if cid.lstrip("-").isdigit():
        cur.execute(
            """
            INSERT OR REPLACE INTO admins (id, clinic_id, clinic_code, telegram_id, role, password_hash, full_name, is_active, created_at)
            VALUES (?, 1, 'ORZU01', ?, 'OWNER', '', ?, 1, ?)
            """,
            (f"adm_tg_{cid}", cid, (full_name or "Xo'jayin").strip(), now),
        )
    conn.commit()
    conn.close()


def get_admin_language(chat_id: str) -> Optional[str]:
    """Returns the saved language for an admin chat_id if explicitly selected, or None if not yet chosen."""
    if not chat_id:
        return None
    init_db()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT language, language_selected FROM admin_chats WHERE chat_id = ?", (str(chat_id).strip(),))
    row = cur.fetchone()
    conn.close()
    if row and int(row["language_selected"] or 0) == 1:
        return row["language"] or "uz_lat"
    return None


def set_admin_language(chat_id: str, language: str, full_name: str = "", username: str = "") -> str:
    """Saves the chosen language ('uz_lat', 'uz_cyr', 'ru') for an admin chat_id."""
    lang = language if language in {"uz_lat", "uz_cyr", "ru"} else "uz_lat"
    register_admin_chat(chat_id=chat_id, full_name=full_name, username=username, language=lang)
    return lang


def get_user_language(user_id: str) -> Optional[str]:
    """Returns the saved language for a patient chat_id if explicitly selected, or None if not yet chosen."""
    if not user_id:
        return None
    init_db()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT language, language_selected FROM users WHERE user_id = ?", (str(user_id).strip(),))
    row = cur.fetchone()
    conn.close()
    if row and int(row["language_selected"] or 0) == 1:
        return row["language"] or "uz_lat"
    return None


def set_user_language(user_id: str, language: str, full_name: str = "", username: str = "") -> str:
    """Explicitly saves the user's chosen language ('uz_lat', 'uz_cyr', 'ru') and sets language_selected = 1."""
    lang = language if language in {"uz_lat", "uz_cyr", "ru"} else "uz_lat"
    upsert_user(
        user_id=str(user_id).strip(),
        full_name=full_name,
        username=username,
        language=lang,
        language_selected=True,
    )
    return lang


def get_admin_chat_ids() -> List[str]:
    """
    Returns all active admin Telegram chat IDs from:
    1) `.env` (`ADMIN_TELEGRAM_ID` / `ADMIN_CHAT_ID`)
    2) `admins` table (`WHERE is_active = 1 AND telegram_id IS NOT NULL`)
    3) `admin_chats` table (registered via `/start` or `/login` on the Admin Bot)
    """
    init_db()
    ids: List[str] = []

    def _add_candidate(raw_val: Any) -> None:
        val = str(raw_val or "").strip()
        if not val or val in {"owner_default", "adm_orzu_1", "None", "null"}:
            return
        # Accept numeric Telegram chat IDs (or @channel usernames)
        if (val.lstrip("-").isdigit() or val.startswith("@")) and val not in ids:
            ids.append(val)

    for env_val in (
        os.getenv("ADMIN_TELEGRAM_ID", ""),
        os.getenv("ADMIN_CHAT_ID", ""),
        getattr(config, "ADMIN_TELEGRAM_ID", ""),
        getattr(config, "ADMIN_CHAT_ID", ""),
    ):
        for part in str(env_val or "").split(","):
            _add_candidate(part)

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT telegram_id FROM admins WHERE is_active = 1 AND telegram_id IS NOT NULL")
        for r in cur.fetchall():
            _add_candidate(r["telegram_id"])
    except Exception:
        pass
    try:
        cur.execute("SELECT chat_id FROM admin_chats ORDER BY last_active_at DESC")
        for r in cur.fetchall():
            _add_candidate(r["chat_id"])
    except Exception:
        pass
    conn.close()
    return ids


def upsert_user(
    user_id: str,
    full_name: str = "",
    phone: str = "",
    username: str = "",
    language: str = "",
    channel: str = "telegram",
    language_selected: bool = False,
) -> Dict[str, Any]:
    """
    Automatically registers a new user in the `users` table or updates their existing
    profile (name, phone, username, language, last_active_at) whenever they message the bot.
    If the user has already explicitly selected a language via `/start` or `/lang`, their choice is preserved.
    """
    init_db()
    conn = get_db_connection()
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()

    cur.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()

    clean_name = (full_name or "").strip()
    if clean_name and not is_valid_human_full_name(clean_name):
        clean_name = ""
    clean_phone = (phone or "").strip()
    clean_username = (username or "").strip()

    if not row:
        final_name = clean_name if clean_name else ("Web Demo Mijoz" if "web" in user_id else "Yangi Mijoz")
        initial_lang = language if language in {"uz_lat", "uz_cyr", "ru"} else "uz_lat"
        cur.execute(
            """
            INSERT INTO users (user_id, full_name, username, phone, language, language_selected, channel, registered_at, last_active_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                final_name,
                clean_username,
                clean_phone,
                initial_lang,
                1 if language_selected else 0,
                channel,
                now,
                now,
            ),
        )
    else:
        existing = dict(row)
        generic_names = {"Yangi Mijoz", "Web Demo Mijoz", "Noma'lum bemor", "Bemor", "Yangi Bemor (Chat)", "Telegram Mijoz"}
        updated_name = (
            clean_name
            if (clean_name and (existing["full_name"] in generic_names or not is_valid_human_full_name(existing["full_name"]) or len(clean_name) > 2))
            else existing["full_name"]
        )
        updated_phone = clean_phone if clean_phone else existing["phone"]
        updated_username = clean_username if clean_username else existing["username"]
        already_selected = int(existing.get("language_selected") or 0) == 1
        if language_selected and language in {"uz_lat", "uz_cyr", "ru"}:
            updated_lang = language
            new_selected_flag = 1
        elif already_selected:
            updated_lang = existing["language"]
            new_selected_flag = 1
        else:
            updated_lang = language if language in {"uz_lat", "uz_cyr", "ru"} else existing["language"]
            new_selected_flag = 0

        cur.execute(
            """
            UPDATE users
            SET full_name = ?, username = ?, phone = ?, language = ?, language_selected = ?, last_active_at = ?
            WHERE user_id = ?
            """,
            (updated_name, updated_username, updated_phone, updated_lang, new_selected_flag, now, user_id),
        )

    conn.commit()
    cur.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    user_dict = dict(cur.fetchone())
    conn.close()
    return user_dict


def get_user(user_id: str) -> Optional[Dict[str, Any]]:
    init_db()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def get_appointment_by_id(appointment_id: int) -> Optional[Dict[str, Any]]:
    init_db()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM appointments WHERE id = ?", (int(appointment_id),))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def update_appointment_status_by_id(
    appointment_id: int,
    status: str,
    reminder_response: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    init_db()
    conn = get_db_connection()
    cur = conn.cursor()
    if reminder_response is not None:
        cur.execute(
            "UPDATE appointments SET status = ?, reminder_response = ? WHERE id = ?",
            (status, reminder_response, int(appointment_id)),
        )
    else:
        cur.execute(
            "UPDATE appointments SET status = ? WHERE id = ?",
            (status, int(appointment_id)),
        )
    conn.commit()
    cur.execute("SELECT * FROM appointments WHERE id = ?", (int(appointment_id),))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def reschedule_appointment_by_id(
    appointment_id: int,
    new_date: str,
    new_time: str,
    doctor_name: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    init_db()
    conn = get_db_connection()
    cur = conn.cursor()
    if doctor_name:
        cur.execute(
            """
            UPDATE appointments
            SET appointment_date = ?, appointment_time = ?, doctor_name = ?, status = 'booked', reminder_sent = 0
            WHERE id = ?
            """,
            (new_date.strip(), new_time.strip(), doctor_name.strip(), int(appointment_id)),
        )
    else:
        cur.execute(
            """
            UPDATE appointments
            SET appointment_date = ?, appointment_time = ?, status = 'booked', reminder_sent = 0
            WHERE id = ?
            """,
            (new_date.strip(), new_time.strip(), int(appointment_id)),
        )
    conn.commit()
    cur.execute("SELECT * FROM appointments WHERE id = ?", (int(appointment_id),))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None



def get_all_users() -> List[Dict[str, Any]]:
    init_db()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT u.*,
               (SELECT COUNT(*) FROM chat_messages c WHERE c.session_id = u.user_id) AS messages_count,
               (SELECT COUNT(*) FROM appointments a WHERE a.user_id = u.user_id OR (u.phone != '' AND a.patient_phone = u.phone)) AS appointments_count
        FROM users u
        ORDER BY u.last_active_at DESC, u.id DESC
        """
    )
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def save_chat_message(
    session_id: str,
    sender: str,
    message: str,
    language: str = "uz_lat",
    tool_calls_json: str = "[]",
    is_voice: int = 0,
) -> None:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO chat_messages (session_id, sender, message, language, tool_calls_json, is_voice, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (session_id, sender, message, language, tool_calls_json, is_voice, datetime.utcnow().isoformat()),
    )
    conn.commit()
    conn.close()


def get_recent_chat_history(session_id: str, limit: int = 10) -> List[Dict[str, Any]]:
    """
    Returns the last `limit` (default 10) messages for `session_id` in chronological order
    (oldest to newest among the last 10) so the AI remembers the ongoing conversation.
    """
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, session_id, sender, message, language, tool_calls_json, is_voice, created_at
        FROM (
            SELECT * FROM chat_messages
            WHERE session_id = ?
            ORDER BY id DESC
            LIMIT ?
        )
        ORDER BY id ASC
        """,
        (session_id, limit),
    )
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def resolve_doctor_name(doctor_query: str) -> str:
    """
    Resolves partial or informal doctor names (e.g. 'Sardor', 'Dr. Sardor', 'Malika', 'Timur', 'Nilufar')
    to the canonical name stored in the `doctors` table.
    """
    init_db()
    q = (doctor_query or "").strip()
    if not q:
        return "Dr. Sardor Rahimov"

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT name, specialty_uz, specialty_ru FROM doctors ORDER BY id ASC")
    docs = [dict(r) for r in cur.fetchall()]
    conn.close()

    q_low = q.lower().replace("doktor", "").replace("shifokor", "").replace("dr.", "").replace("dr", "").strip()
    for d in docs:
        d_name = d["name"]
        d_low = d_name.lower()
        if q.lower() == d_low or (q_low and q_low in d_low):
            return d_name
        tokens = [t.lower() for t in d_name.replace(".", " ").split() if len(t) > 2 and t.lower() != "dr"]
        if any(tok in q_low for tok in tokens):
            return d_name

    # Cyrillic -> Latin fallback matching for doctor names
    cyr_map = {
        "сардор": "Dr. Sardor Rahimov",
        "рахимов": "Dr. Sardor Rahimov",
        "раҳимов": "Dr. Sardor Rahimov",
        "малика": "Dr. Malika Karimova",
        "каримова": "Dr. Malika Karimova",
        "тимур": "Dr. Timur Aliyev",
        "алиев": "Dr. Timur Aliyev",
        "нилуфар": "Dr. Nilufar Rustamova",
        "рустамова": "Dr. Nilufar Rustamova",
    }
    for cyr_tok, canon in cyr_map.items():
        if cyr_tok in q.lower():
            return canon

    if q.lower().startswith("dr"):
        return q
    return f"Dr. {q.title()}"


def resolve_date_iso(date_str: str) -> str:
    """
    Normalizes relative date strings ('ertaga', 'bugun', 'ertadan keyin', 'завтра', 'послезавтра')
    or ISO dates ('YYYY-MM-DD') into canonical ISO date string ('YYYY-MM-DD').
    """
    from datetime import timedelta
    import re

    raw = (date_str or "").strip()
    low = raw.lower()
    now = datetime.utcnow()
    today_iso = now.strftime("%Y-%m-%d")
    tomorrow_iso = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    day_after_iso = (now + timedelta(days=2)).strftime("%Y-%m-%d")

    iso_match = re.search(r"(20\d{2}-\d{2}-\d{2})", raw)
    if iso_match:
        return iso_match.group(1)

    if any(k in low for k in ["ertadan keyin", "indin", "послезавтра", "эртадан кейин", "индин"]):
        return day_after_iso
    if any(k in low for k in ["ertaga", "ertangi", "завтра", "эртага", "эртанги"]):
        return tomorrow_iso
    if any(k in low for k in ["bugun", "сегодня", "бугун"]):
        return today_iso
    return raw if raw else tomorrow_iso


def get_date_variants(date_str: str) -> List[str]:
    """
    Returns all equivalent representations of a date (e.g., ['2026-11-03', 'Ertaga', 'ertaga'])
    so queries against `appointments` and `doctor_availability` match regardless of how the date was stored.
    """
    from datetime import timedelta

    now = datetime.utcnow()
    today_iso = now.strftime("%Y-%m-%d")
    tomorrow_iso = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    day_after_iso = (now + timedelta(days=2)).strftime("%Y-%m-%d")

    iso = resolve_date_iso(date_str)
    variants = [iso]
    if iso == today_iso:
        variants.extend(["Bugun", "bugun", "Сегодня"])
    elif iso == tomorrow_iso:
        variants.extend(["Ertaga", "ertaga", "Завтра"])
    elif iso == day_after_iso:
        variants.extend(["Ertadan keyin", "ertadan keyin", "Indinga"])
    if date_str and date_str.strip() not in variants:
        variants.append(date_str.strip())
    return variants


def set_doctor_schedule_block(
    doctor_name: str,
    date_str: str,
    reason: str = "Uzrli sabab",
    is_available: bool = False,
    suggested_date: str = "",
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Blocks whole day or specific time range [start_time, end_time] for one doctor or all doctors ('all')
    in BOTH `doctor_availability` and `schedules` tables.
    """
    from datetime import timedelta

    init_db()
    canon_date = resolve_date_iso(date_str)
    if not suggested_date:
        try:
            dt_obj = datetime.strptime(canon_date, "%Y-%m-%d")
            suggested_date = (dt_obj + timedelta(days=1)).strftime("%Y-%m-%d")
        except Exception:
            suggested_date = (datetime.utcnow() + timedelta(days=2)).strftime("%Y-%m-%d")
    else:
        suggested_date = resolve_date_iso(suggested_date)

    raw_doc = (doctor_name or "").strip().lower()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT name, available_slots FROM doctors ORDER BY id ASC")
    all_docs = [dict(r) for r in cur.fetchall()]

    if raw_doc in {"all", "barcha", "hamma", "klinika", "hammasi", "все", "барча"}:
        target_docs = all_docs
    else:
        canon_doc = resolve_doctor_name(doctor_name)
        matched = [d for d in all_docs if d["name"].lower() == canon_doc.lower()]
        target_docs = matched if matched else [{"name": canon_doc, "available_slots": '["09:00","10:00","11:00","14:00","15:00","16:00","17:00"]'}]

    st_clean = (start_time or "").strip()
    et_clean = (end_time or "").strip()
    if st_clean and ":" not in st_clean and st_clean.isdigit():
        st_clean = f"{int(st_clean):02d}:00"
    if et_clean and ":" not in et_clean and et_clean.isdigit():
        et_clean = f"{int(et_clean):02d}:00"
    if st_clean and not et_clean:
        et_clean = "23:59"

    now = datetime.utcnow().isoformat()
    blocked_records: List[Dict[str, Any]] = []

    for doc_row in target_docs:
        d_name = doc_row["name"]
        try:
            doc_slots = json.loads(doc_row.get("available_slots") or "[]")
        except Exception:
            doc_slots = ["09:00", "10:00", "11:00", "14:00", "15:00", "16:00", "17:00"]

        # Load existing blocked slots if any
        cur.execute(
            "SELECT is_available, blocked_slots_json FROM doctor_availability WHERE lower(doctor_name) = lower(?) AND date = ?",
            (d_name, canon_date),
        )
        existing = cur.fetchone()
        existing_blocked: List[str] = []
        if existing:
            try:
                existing_blocked = json.loads(existing["blocked_slots_json"] or "[]")
            except Exception:
                existing_blocked = []

        if not is_available:
            if st_clean:
                newly_blocked = [s for s in doc_slots if st_clean <= s <= et_clean]
                if not newly_blocked:
                    newly_blocked = [st_clean]
                merged_blocked = sorted(list(set(existing_blocked + newly_blocked)))
                # If all standard slots are blocked, mark full day unavailable (is_available=0)
                avail_int = 0 if len(merged_blocked) >= len(doc_slots) else 1
            else:
                merged_blocked = sorted(list(set(doc_slots)))
                avail_int = 0
        else:
            merged_blocked = []
            avail_int = 1

        blocked_json = json.dumps(merged_blocked)
        for tbl in ("doctor_availability", "schedules"):
            cur.execute(
                f"""
                INSERT INTO {tbl} (doctor_name, date, is_available, start_time, end_time, blocked_slots_json, reason, suggested_date, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doctor_name, date) DO UPDATE SET
                    is_available = excluded.is_available,
                    start_time = excluded.start_time,
                    end_time = excluded.end_time,
                    blocked_slots_json = excluded.blocked_slots_json,
                    reason = excluded.reason,
                    suggested_date = excluded.suggested_date,
                    updated_at = excluded.updated_at
                """,
                (
                    d_name,
                    canon_date,
                    avail_int,
                    st_clean,
                    et_clean,
                    blocked_json,
                    (reason or "Uzrli sabab").strip(),
                    suggested_date,
                    now,
                ),
            )
        blocked_records.append(
            {
                "doctor_name": d_name,
                "date": canon_date,
                "is_available": bool(avail_int),
                "start_time": st_clean,
                "end_time": et_clean,
                "blocked_slots": merged_blocked,
                "reason": (reason or "Uzrli sabab").strip(),
                "suggested_date": suggested_date,
                "updated_at": now,
            }
        )

    conn.commit()
    conn.close()
    first = blocked_records[0] if blocked_records else {}
    first["affected_doctors"] = [r["doctor_name"] for r in blocked_records]
    return first


def unblock_doctor_schedule(
    doctor_name: str,
    date_str: str,
    time_slot: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Unblocks a doctor's schedule on `date_str` (either full day if `time_slot` is None,
    or a specific time slot / range if `time_slot` is given).
    """
    init_db()
    canon_date = resolve_date_iso(date_str)
    raw_doc = (doctor_name or "").strip().lower()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT name FROM doctors ORDER BY id ASC")
    all_doc_names = [r["name"] for r in cur.fetchall()]

    if raw_doc in {"all", "barcha", "hamma", "klinika", "hammasi", "все", "барча"}:
        target_names = all_doc_names
    else:
        target_names = [resolve_doctor_name(doctor_name)]

    t_clean = (time_slot or "").strip()
    if t_clean and ":" not in t_clean and t_clean.isdigit():
        t_clean = f"{int(t_clean):02d}:00"

    now = datetime.utcnow().isoformat()
    for d_name in target_names:
        cur.execute(
            "SELECT blocked_slots_json FROM doctor_availability WHERE lower(doctor_name) = lower(?) AND date = ?",
            (d_name, canon_date),
        )
        row = cur.fetchone()
        remaining_slots: List[str] = []
        if row and t_clean:
            try:
                prev_slots = json.loads(row["blocked_slots_json"] or "[]")
                remaining_slots = [s for s in prev_slots if s != t_clean]
            except Exception:
                remaining_slots = []

        rem_json = json.dumps(remaining_slots)
        for tbl in ("doctor_availability", "schedules"):
            cur.execute(
                f"""
                INSERT INTO {tbl} (doctor_name, date, is_available, start_time, end_time, blocked_slots_json, reason, suggested_date, updated_at)
                VALUES (?, ?, 1, '', '', ?, '', '', ?)
                ON CONFLICT(doctor_name, date) DO UPDATE SET
                    is_available = 1,
                    start_time = CASE WHEN ? = '' THEN '' ELSE start_time END,
                    end_time = CASE WHEN ? = '' THEN '' ELSE end_time END,
                    blocked_slots_json = ?,
                    reason = CASE WHEN ? = '' THEN '' ELSE reason END,
                    updated_at = ?
                """,
                (d_name, canon_date, rem_json, now, t_clean, t_clean, rem_json, t_clean, now),
            )

    conn.commit()
    conn.close()
    return {
        "doctor_name": ", ".join(target_names),
        "date": canon_date,
        "unblocked_time": t_clean or "full_day",
        "is_available": True,
    }


def get_doctor_schedule_block(doctor_name: str, date_str: str) -> Optional[Dict[str, Any]]:
    """
    Checks if `doctor_name` has any full-day or partial slot block on `date_str`
    in `doctor_availability` or `schedules`.
    """
    init_db()
    canon_doc = resolve_doctor_name(doctor_name)
    variants = get_date_variants(date_str)
    placeholders = ",".join(["?"] * len(variants))

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        f"""
        SELECT * FROM doctor_availability
        WHERE lower(doctor_name) = lower(?)
          AND date IN ({placeholders})
          AND (is_available = 0 OR (blocked_slots_json != '[]' AND blocked_slots_json != ''))
        LIMIT 1
        """,
        [canon_doc, *variants],
    )
    row = cur.fetchone()
    if not row:
        cur.execute(
            f"""
            SELECT * FROM schedules
            WHERE lower(doctor_name) = lower(?)
              AND date IN ({placeholders})
              AND (is_available = 0 OR (blocked_slots_json != '[]' AND blocked_slots_json != ''))
            LIMIT 1
            """,
            [canon_doc, *variants],
        )
        row = cur.fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    try:
        d["blocked_slots"] = json.loads(d.get("blocked_slots_json") or "[]")
    except Exception:
        d["blocked_slots"] = []
    d["is_full_day_blocked"] = int(d.get("is_available", 1)) == 0
    return d


def get_blocked_doctors_for_date(date_str: str) -> List[Dict[str, Any]]:
    """Returns all blocked or partially-blocked doctor schedule rows for the given date."""
    init_db()
    variants = get_date_variants(date_str)
    placeholders = ",".join(["?"] * len(variants))
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        f"""
        SELECT * FROM doctor_availability
        WHERE date IN ({placeholders})
          AND (is_available = 0 OR (blocked_slots_json != '[]' AND blocked_slots_json != ''))
        ORDER BY id DESC
        """,
        variants,
    )
    rows = []
    for r in cur.fetchall():
        d = dict(r)
        try:
            d["blocked_slots"] = json.loads(d.get("blocked_slots_json") or "[]")
        except Exception:
            d["blocked_slots"] = []
        d["is_full_day_blocked"] = int(d.get("is_available", 1)) == 0
        rows.append(d)
    conn.close()
    return rows


# ===========================================================================
# DENTAI ENTERPRISE V3: MULTI-TENANT AUTH, AUDIT LOGS & IDEMPOTENCY
# ===========================================================================
def log_audit_event(
    clinic_id: Any = "1",
    actor: str = "",
    action: str = "",
    details: Optional[Dict[str, Any]] = None,
    *,
    actor_id: str = "",
    payload: Optional[Dict[str, Any]] = None,
) -> str:
    """Writes an immutable event to `audit_logs` for multi-tenant compliance and retry tracking."""
    init_db()
    import uuid as _uuid

    audit_id = f"aud_{_uuid.uuid4().hex[:12]}"
    now = datetime.utcnow().isoformat()
    resolved_actor = str(actor or actor_id or "system")
    resolved_details = details if details is not None else (payload or {})
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO audit_logs (clinic_id, actor, actor_id, action, details_json, payload_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(clinic_id or "1"),
            resolved_actor,
            resolved_actor,
            str(action),
            json.dumps(resolved_details, ensure_ascii=False),
            json.dumps(resolved_details, ensure_ascii=False),
            now,
        ),
    )
    conn.commit()
    conn.close()
    return audit_id


def authenticate_admin_login(
    telegram_id: str,
    clinic_code: str,
    password: str,
    full_name: str = "Xo'jayin",
    username: str = "",
) -> Optional[Dict[str, Any]]:
    """
    Verifies `/login <clinic_code> <password>` against `admins` and `clinics` tables,
    binds `telegram_id` to that `clinic_id`, and marks the admin session as authenticated.
    """
    init_db()
    clean_code = (clinic_code or "").strip().upper()
    clean_pass = (password or "").strip()
    tid = str(telegram_id or "").strip()
    if not clean_code or not clean_pass or not tid:
        return None

    conn = get_db_connection()
    cur = conn.cursor()
    from app.security import hash_password, password_matches_env, verify_password

    cur.execute(
        """
        SELECT a.*, c.name AS clinic_name, c.address AS clinic_address
        FROM admins a
        LEFT JOIN clinics c ON c.id = a.clinic_id
        WHERE UPPER(a.clinic_code) = ? AND a.is_active = 1
        """,
        (clean_code,),
    )
    row = next((r for r in cur.fetchall() if verify_password(r["password_hash"], clean_pass)), None)
    if not row:
        # Zaxira: klinika kodi + ADMIN_PASSWORD (muhit o'zgaruvchisi). O'rnatilmagan bo'lsa, kirish yopiq.
        cur.execute("SELECT * FROM clinics WHERE UPPER(code) = ? LIMIT 1", (clean_code,))
        c_row = cur.fetchone()
        if c_row and password_matches_env(clean_pass):
            clinic_id = int(c_row["id"])
            clinic_name = c_row["name"]
            cur.execute(
                """
                INSERT OR REPLACE INTO admins (id, clinic_id, clinic_code, telegram_id, role, password_hash, is_active, created_at)
                VALUES (?, ?, ?, ?, 'OWNER', ?, 1, ?)
                """,
                (f"adm_{clean_code.lower()}_{tid}", clinic_id, clean_code, tid, hash_password(clean_pass), datetime.utcnow().isoformat()),
            )
        else:
            conn.close()
            log_audit_event("0", tid, "admin_login_failed", {"clinic_code": clean_code})
            return None
    else:
        clinic_id = int(row["clinic_id"] or 1)
        clinic_name = row["clinic_name"] or "Orzu Stom Clinic"
        cur.execute(
            "UPDATE admins SET telegram_id = ? WHERE id = ?",
            (tid, row["id"]),
        )

    now = datetime.utcnow().isoformat()
    cur.execute(
        """
        INSERT INTO admin_chats (chat_id, full_name, username, language, language_selected, clinic_id, clinic_code, is_authenticated, registered_at, last_active_at)
        VALUES (?, ?, ?, 'uz_lat', 1, ?, ?, 1, ?, ?)
        ON CONFLICT(chat_id) DO UPDATE SET
            full_name = CASE WHEN excluded.full_name != '' THEN excluded.full_name ELSE admin_chats.full_name END,
            username = CASE WHEN excluded.username != '' THEN excluded.username ELSE admin_chats.username END,
            clinic_id = excluded.clinic_id,
            clinic_code = excluded.clinic_code,
            is_authenticated = 1,
            last_active_at = excluded.last_active_at
        """,
        (tid, full_name, username, clinic_id, clean_code, now, now),
    )
    conn.commit()
    conn.close()

    log_audit_event(
        clinic_id=clinic_id,
        actor=tid,
        action="admin_login_success",
        details={"clinic_code": clean_code, "clinic_name": clinic_name, "username": username},
    )
    return {
        "authenticated": True,
        "clinic_id": clinic_id,
        "clinic_code": clean_code,
        "clinic_name": clinic_name,
        "telegram_id": tid,
    }


def get_admin_clinic_context(telegram_id: str) -> Dict[str, Any]:
    """Returns the clinic context (`clinic_id`, `clinic_code`, `is_authenticated`) for an admin chat_id."""
    init_db()
    tid = str(telegram_id or "").strip()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM admin_chats WHERE chat_id = ?", (tid,))
    row = cur.fetchone()
    conn.close()
    if row:
        d = dict(row)
        return {
            "clinic_id": int(d.get("clinic_id") or 1),
            "clinic_code": d.get("clinic_code") or "ORZU01",
            "is_authenticated": bool(int(d.get("is_authenticated", 1))),
        }
    return {"clinic_id": 1, "clinic_code": "ORZU01", "is_authenticated": False}


def is_location_already_sent(user_id: str = "", appointment_id: Any = "") -> bool:
    """
    PART 1 BUG #1 FIX: Checks whether clinic location has already been dispatched for this appointment or user session.
    """
    init_db()
    conn = get_db_connection()
    cur = conn.cursor()
    already_sent = False
    if appointment_id and str(appointment_id).strip().isdigit():
        cur.execute("SELECT location_sent FROM appointments WHERE id = ?", (int(str(appointment_id).strip()),))
        a_row = cur.fetchone()
        if a_row and int(a_row["location_sent"] or 0) == 1:
            already_sent = True
    if not already_sent and user_id:
        cur.execute("SELECT location_sent FROM users WHERE user_id = ?", (str(user_id).strip(),))
        u_row = cur.fetchone()
        if u_row and int(u_row["location_sent"] or 0) == 1:
            already_sent = True
    conn.close()
    return already_sent


def mark_location_sent(user_id: str = "", appointment_id: Any = "", reset: bool = False) -> None:
    """Sets `location_sent = 1` (or `0` when resetting for a brand new appointment) in `appointments` and `users`."""
    init_db()
    if user_id:
        upsert_user(user_id=str(user_id).strip())
    val = 0 if reset else 1
    conn = get_db_connection()
    cur = conn.cursor()
    if appointment_id and str(appointment_id).strip().isdigit():
        cur.execute("UPDATE appointments SET location_sent = ? WHERE id = ?", (val, int(str(appointment_id).strip())))
    if user_id:
        cur.execute("UPDATE users SET location_sent = ? WHERE user_id = ?", (val, str(user_id).strip()))
    conn.commit()
    conn.close()


def save_pending_booking_confirmation(user_id: str, pending_data: Optional[Dict[str, Any]]) -> None:
    """Saves or clears the pending appointment details awaiting the patient's Double Confirmation ('Ha'/'Boraman')."""
    if not user_id:
        return
    init_db()
    upsert_user(user_id=str(user_id).strip())
    conn = get_db_connection()
    cur = conn.cursor()
    payload = json.dumps(pending_data, ensure_ascii=False) if pending_data else ""
    cur.execute(
        "UPDATE users SET pending_confirmation_json = ? WHERE user_id = ?",
        (payload, str(user_id).strip()),
    )
    conn.commit()
    conn.close()


def get_pending_booking_confirmation(user_id: str) -> Optional[Dict[str, Any]]:
    """Returns pending appointment details if the AI has asked the Double Confirmation gate question."""
    if not user_id:
        return None
    init_db()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT pending_confirmation_json FROM users WHERE user_id = ?", (str(user_id).strip(),))
    row = cur.fetchone()
    conn.close()
    if row and row["pending_confirmation_json"]:
        try:
            data = json.loads(row["pending_confirmation_json"])
            if isinstance(data, dict) and data:
                return data
        except Exception:
            pass
    return None




def save_booking_state(user_id: str, state: Optional[Dict[str, Any]]) -> None:
    """Qabulga yozish jarayonida tanlangan shifokor/xizmat/sanani saqlaydi (None - tozalash).

    Eski mantiq faqat oxirgi 10 xabarga qarab shifokorni qayta taxmin qilardi va uzun suhbatda uni almashtirib yuborardi.
    """
    if not user_id:
        return
    init_db()
    upsert_user(user_id=str(user_id).strip())
    conn = get_db_connection()
    cur = conn.cursor()
    payload = json.dumps(state, ensure_ascii=False) if state else ""
    cur.execute("UPDATE users SET booking_state_json = ? WHERE user_id = ?", (payload, str(user_id).strip()))
    conn.commit()
    conn.close()


def get_booking_state(user_id: str) -> Optional[Dict[str, Any]]:
    if not user_id:
        return None
    init_db()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT booking_state_json FROM users WHERE user_id = ?", (str(user_id).strip(),))
    row = cur.fetchone()
    conn.close()
    if row and row["booking_state_json"]:
        try:
            data = json.loads(row["booking_state_json"])
            if isinstance(data, dict) and data:
                return data
        except Exception:
            pass
    return None
