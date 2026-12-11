import asyncio
import base64
import html
import io
import json
import os
import re
import urllib.request
from datetime import datetime
from typing import Dict, Any, List, Optional

try:
    from aiogram import Bot, Dispatcher, Router, F
    from aiogram.filters import CommandStart, Command
    from aiogram.types import (
        Message,
        CallbackQuery,
        BotCommand,
        InlineKeyboardMarkup,
        InlineKeyboardButton,
        WebAppInfo,
        MenuButtonWebApp,
        MenuButtonDefault,
    )
    HAS_AIOGRAM = True
except ImportError:
    HAS_AIOGRAM = False

    class _DummyFilterField:
        def startswith(self, _prefix: str):
            return self

    class _DummyF:
        data = _DummyFilterField()
        voice = _DummyFilterField()
        text = _DummyFilterField()

    class Router:
        def __init__(self, name: str = ""):
            self.name = name

        def message(self, *_args, **_kwargs):
            def decorator(fn):
                return fn
            return decorator

        def callback_query(self, *_args, **_kwargs):
            def decorator(fn):
                return fn
            return decorator

    Bot = Dispatcher = Message = CallbackQuery = BotCommand = InlineKeyboardMarkup = InlineKeyboardButton = WebAppInfo = MenuButtonWebApp = MenuButtonDefault = object  # type: ignore
    CommandStart = Command = lambda *_a, **_kw: None  # type: ignore
    F = _DummyF()  # type: ignore

from app.config import config, logger
from app.database import (
    init_db,
    upsert_user,
    get_user_language,
    set_user_language,
    get_admin_language,
    set_admin_language,
    get_recent_chat_history,
    register_admin_chat,
    get_admin_chat_ids,
    get_appointment_by_id,
    get_date_variants,
    get_db_connection,
    reschedule_appointment_by_id,
    resolve_date_iso,
    update_appointment_status_by_id,
    authenticate_admin_login,
    log_audit_event,
)
from app.seed_data import seed_data
from app.ai_agent import (
    process_patient_message,
    process_admin_copilot_message,
    transcribe_audio_message,
    load_clinic_knowledge_base,
    CHAT_HISTORY_LIMIT,
)
from app.reminders import start_reminders_scheduler, generate_daily_owner_evening_report

# ===========================================================================
# MULTI-BOT ROUTERS (Strict Separation: Patient Bot #1 vs Admin Bot #2)
# ===========================================================================
patient_router = Router(name="patient_bot_router")
admin_router = Router(name="admin_bot_router")

_BOT_POLLING_STARTED = False
_PROCESSED_PATIENT_MESSAGES: set[tuple[int, int]] = set()
_PROCESSED_ADMIN_MESSAGES: set[tuple[int, int]] = set()


def _claim_message_once(seen_set: set[tuple[int, int]], message: Message) -> bool:
    """Prevents duplicate message handling if the same Telegram message_id arrives twice."""
    key = (int(message.chat.id), int(message.message_id))
    if key in seen_set:
        return False
    seen_set.add(key)
    if len(seen_set) > 2000:
        seen_set.clear()
        seen_set.add(key)
    return True


BOT_RUNTIME_STATUS = {
    "running": False,
    "bot_username": "@dentai_1bot",
    "mode": "initializing",
    "patient_bot": {
        "running": False,
        "username": "@dentai_1bot",
        "mode": "initializing",
    },
    "admin_bot": {
        "running": False,
        "username": "initializing",
        "mode": "initializing",
    },
    "last_error": None,
}


def get_admin_mini_app_url() -> str:
    """Returns the HTTPS URL for the Telegram Mini App (/admin-app)."""
    base = (
        os.getenv("WEBAPP_URL")
        or os.getenv("RENDER_EXTERNAL_URL")
        or os.getenv("APP_URL")
        or config.WEBAPP_URL
    ).rstrip("/")
    return f"{base}/admin-app"


# ===========================================================================
# MODULE 1: MULTILINGUAL INLINE KEYBOARDS & LOCALIZED LABELS
# ===========================================================================
def get_language_selection_keyboard(prefix: str = "lang") -> InlineKeyboardMarkup:
    """Returns the 3-language inline keyboard required by Module 1."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🇺🇿 O'zbekcha", callback_data=f"{prefix}:uz_lat"),
                InlineKeyboardButton(text="🇺🇿 Ўзбекча", callback_data=f"{prefix}:uz_cyr"),
            ],
            [
                InlineKeyboardButton(text="🇷🇺 Русский", callback_data=f"{prefix}:ru"),
            ],
        ]
    )


def get_admin_webapp_keyboard(lang: str = "uz_lat") -> InlineKeyboardMarkup:
    """Inline button for Bot #2 (Admin Bot) that opens /admin-app directly inside Telegram."""
    btn_text = {
        "uz_lat": "📊 Boshqaruv Panelini Ochish (Mini App)",
        "uz_cyr": "📊 Бошқарув Панелини Очиш (Mini App)",
        "ru": "📊 Открыть Панель Управления (Mini App)",
    }.get(lang, "📊 Boshqaruv Panelini Ochish (Mini App)")
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=btn_text,
                    web_app=WebAppInfo(url=get_admin_mini_app_url()),
                )
            ]
        ]
    )


def get_patient_reminder_keyboard(appointment_id: int, lang: str = "uz_lat") -> InlineKeyboardMarkup:
    """Inline buttons for Pre-Appointment Telegram Reminders: [Ha, kelyapman] | [Vaqtni ko'chirish]."""
    if lang == "ru":
        b1, b2, b3 = "✅ Да, иду", "🔄 Перенести время", "❌ Не смогу прийти"
    elif lang == "uz_cyr":
        b1, b2, b3 = "✅ Ҳа, келяпман", "🔄 Вақтни кўчириш", "❌ Кела олмайман"
    else:
        b1, b2, b3 = "✅ Ha, kelyapman", "🔄 Vaqtni ko'chirish", "❌ Kela olmayman"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=b1, callback_data=f"rem_confirm:{appointment_id}"),
                InlineKeyboardButton(text=b2, callback_data=f"rem_resched:{appointment_id}"),
            ],
            [
                InlineKeyboardButton(text=b3, callback_data=f"rem_cancel:{appointment_id}"),
            ],
        ]
    )


async def send_patient_appointment_reminder(
    chat_id: str,
    appointment_id: int,
    reminder_text: str,
    lang: str = "uz_lat",
) -> bool:
    """Sends the Module 5 pre-appointment reminder with inline confirmation buttons via Bot #1."""
    if not config.TELEGRAM_BOT_TOKEN or not chat_id:
        return False
    bot = Bot(token=config.TELEGRAM_BOT_TOKEN)
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=reminder_text,
            reply_markup=get_patient_reminder_keyboard(appointment_id=appointment_id, lang=lang),
        )
        return True
    except Exception as e:
        print(f"[Patient Reminder Send Warning] chat_id={chat_id}: {e}")
        return False
    finally:
        await bot.session.close()


def _should_attach_admin_webapp_button(user_text: str = "", reply_text: str = "") -> bool:
    """
    Returns True ONLY when the admin's message or context is specifically about opening/viewing
    the Management Panel (Boshqaruv paneli / Mini App / Dashboard / Jadval / Pray-list).
    Prevents spamming the inline WebApp button under every single conversational reply.
    """
    q = (user_text or "").lower().strip()
    if not q:
        return False
    panel_keywords = (
        "panel",
        "boshqaruv",
        "mini app",
        "miniapp",
        "dashboard",
        "dashbord",
        "kabinet",
        "ilova",
        "sahifa",
        "to'liq ro'yxat",
        "toliq royxat",
        "to‘liq ro‘yxat",
        "pray-list",
        "praylist",
        "панел",
        "бошқарув",
        "дашборд",
        "кабинет",
    )
    return any(k in q for k in panel_keywords)


# ===========================================================================
# MODULE 3: ADMIN BOT DIRECT PUSH NOTIFICATIONS ("XO'JAYIN" PERSONA)
# ===========================================================================
def _send_telegram_admin_Sync(payload_text: str, include_webapp_button: bool = False) -> int:
    """
    Bug 4 & Admin Push Fix (DentAI Enterprise V3):
    Guaranteed Admin Notification delivery to `ADMIN_TELEGRAM_ID` and all active admins
    in the `admins` and `admin_chats` tables with exponential backoff retry (up to 3 attempts),
    `logger.error` reporting, and transactional logging to `audit_logs`.
    """
    import time

    admin_token = (config.TELEGRAM_ADMIN_BOT_TOKEN or config.ADMIN_BOT_TOKEN or "").strip()
    chat_ids = get_admin_chat_ids()
    if not admin_token or not chat_ids:
        logger.error(
            f"[Admin Bot Push Warning] Cannot dispatch admin notification: token_set={bool(admin_token)}, active_admin_chat_ids={chat_ids}. "
            "Set ADMIN_TELEGRAM_ID in .env or send /start to the Admin Bot."
        )
        log_audit_event(
            action="admin.notification_queued_offline",
            actor_id="system",
            clinic_id=1,
            payload={"text_preview": payload_text[:180], "chat_ids": chat_ids},
        )
        return 0

    mini_app_url = get_admin_mini_app_url()
    sent = 0
    for cid in chat_ids:
        lang = get_admin_language(cid) or "uz_lat"
        btn_label = {
            "uz_lat": "📊 Boshqaruv Panelini Ochish (Mini App)",
            "uz_cyr": "📊 Бошқарув Панелини Очиш (Mini App)",
            "ru": "📊 Открыть Панель Управления (Mini App)",
        }.get(lang, "📊 Boshqaruv Panelini Ochish (Mini App)")
        url = f"https://api.telegram.org/bot{admin_token}/sendMessage"
        body: Dict[str, Any] = {
            "chat_id": cid,
            "text": payload_text,
            "parse_mode": "HTML",
        }
        if include_webapp_button:
            body["reply_markup"] = {
                "inline_keyboard": [
                    [
                        {
                            "text": btn_label,
                            "web_app": {"url": mini_app_url},
                        }
                    ]
                ]
            }
        payload = json.dumps(body).encode("utf-8")
        delivered_cid = False
        last_err = ""
        for attempt in range(3):
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=6) as resp:
                    if resp.status == 200:
                        sent += 1
                        delivered_cid = True
                        break
            except Exception as e:
                last_err = str(e)
                logger.error(f"[Admin Bot send_message Error] chat_id={cid} (attempt {attempt + 1}/3): {e}")
                if attempt < 2:
                    time.sleep(0.4 * (2 ** attempt))
        if not delivered_cid:
            logger.error(f"[Admin Bot Retry Exhausted] chat_id={cid}: {last_err}")
            log_audit_event(
                action="admin.notification_retry_exhausted",
                actor_id=str(cid),
                clinic_id=1,
                payload={"error": last_err, "text_preview": payload_text[:160]},
            )
        else:
            log_audit_event(
                action="admin.notification_delivered",
                actor_id=str(cid),
                clinic_id=1,
                payload={"text_preview": payload_text[:160]},
            )
    return sent


def send_admin_bot_appointment_notification(
    appointment_id: int,
    patient_name: str,
    patient_phone: str,
    service_name: str,
    doctor_name: str,
    appointment_date: str,
    appointment_time: str,
    complaint: str = "",
    urgency: str = "normal",
    channel: str = "telegram",
) -> Dict[str, Any]:
    """
    Instant Admin Bot Notification on new appointment booking:
    🔔 Yangi bemor yozildi!
    👤 Bemor: [Name]
    📞 Tel: [Phone]
    🩺 Shifokor: [Doctor]
    📅 Vaqt: [Date & Time]
    """
    from app.database import is_valid_human_full_name

    safe_name = patient_name.strip() if is_valid_human_full_name(patient_name or "") else "Hurmatli bemor"
    doc_clean = doctor_name if doctor_name.lower().startswith("dr.") else f"Dr. {doctor_name}"
    text = (
        f"🔔 Yangi bemor yozildi!\n"
        f"👤 Bemor: {html.escape(safe_name)}\n"
        f"📞 Tel: {html.escape(patient_phone)}\n"
        f"🩺 Shifokor: {html.escape(doc_clean)}\n"
        f"📅 Vaqt: {html.escape(appointment_date)}, {html.escape(appointment_time)}"
    )
    try:
        sent_count = _send_telegram_admin_Sync(text)
    except Exception as e:
        logger.error(f"[Admin Bot send_message Fatal Error]: {e}")
        sent_count = 0
    return {"ok": sent_count > 0, "sent_count": sent_count, "preview": text}


def send_admin_bot_urgent_alert(
    patient_name: str,
    patient_phone: str,
    reason: str,
    severity: str = "critical",
    user_id: str = "",
    patient_username: str = "",
    last_messages_summary: str = "",
) -> Dict[str, Any]:
    """
    Sends a problematic question / urgent escalation directly to the Administrator's personal Telegram account
    (`ADMIN_CHAT_ID` / connected admin account) WITHOUT needing any new bot.
    Includes a direct button so the administrator can click and write to the patient immediately.
    """
    clean_user = (patient_username or "").strip()
    user_link_line = ""
    reply_markup: Optional[Dict[str, Any]] = None

    if clean_user:
        uname_no_at = clean_user.lstrip("@")
        user_link_line = f"\n💬 Telegram: @{html.escape(uname_no_at)} (https://t.me/{html.escape(uname_no_at)})"
        reply_markup = {
            "inline_keyboard": [
                [{"text": "💬 Mijozga yozish (Telegram)", "url": f"https://t.me/{uname_no_at}"}]
            ]
        }
    elif user_id and str(user_id).strip().lstrip("-").isdigit():
        uid_clean = str(user_id).strip()
        user_link_line = f'\n💬 Telegram profil: <a href="tg://user?id={uid_clean}">Mijozga yozish</a>'
        reply_markup = {
            "inline_keyboard": [
                [{"text": "💬 Mijozga yozish (Telegram)", "url": f"tg://user?id={uid_clean}"}]
            ]
        }

    summary_line = (
        f"\n📝 <b>Oxirgi xabarlar:</b> {html.escape(last_messages_summary)}"
        if last_messages_summary
        else ""
    )
    text = (
        f"🚨 <b>Administratorga murojaat (AI Agent yubordi):</b>\n"
        f"👤 Mijoz: <b>{html.escape(patient_name)}</b>\n"
        f"📞 Tel: <b>{html.escape(patient_phone or 'Kiritilmagan')}</b>"
        f"{user_link_line}\n"
        f"⚠️ <b>Muammo / Savol:</b> {html.escape(reason)}"
        f"{summary_line}"
    )

    # Send directly to the administrator's Telegram account (ADMIN_CHAT_ID / registered admin chat IDs)
    # via the existing patient bot token first (and admin token if configured) — no new bot needed!
    chat_ids = get_admin_chat_ids()
    sent_count = 0
    for cid in chat_ids:
        delivered_via_main = _send_telegram_patient_sync(chat_id=str(cid), text=text, reply_markup=reply_markup)
        if delivered_via_main:
            sent_count += 1
    if sent_count == 0:
        sent_count = _send_telegram_admin_Sync(text)

    admin_handle = (config.ADMIN_TELEGRAM_USERNAME or "@orzu_admin").strip()
    admin_url = f"https://t.me/{admin_handle.lstrip('@')}"
    return {
        "ok": sent_count > 0,
        "sent_count": sent_count,
        "admin_telegram_username": admin_handle if admin_handle.startswith("@") else f"@{admin_handle}",
        "admin_telegram_url": admin_url,
        "preview": text,
    }


def send_admin_bot_reminder_response_alert(
    patient_name: str,
    patient_phone: str,
    doctor_name: str,
    appointment_time: str,
    action_label: str,
) -> Dict[str, Any]:
    """Alerts the Admin Bot when a patient clicks [✅ Ha, boraman], [🔄 Vaqtni o'zgartirish], or [❌ Kela olmayman]."""
    text = (
        f"🔔 <b>Xo'jayin, eslatma bo'yicha bemor javobi:</b>\n"
        f"👤 Bemor: <b>{html.escape(patient_name)}</b> ({html.escape(patient_phone)})\n"
        f"🩺 Shifokor: <b>{html.escape(doctor_name)}</b> (soat {html.escape(appointment_time)})\n"
        f"📌 Holat: <b>{html.escape(action_label)}</b>"
    )
    sent_count = _send_telegram_admin_Sync(text)
    return {"ok": sent_count > 0, "sent_count": sent_count}


def _resolve_patient_telegram_chat_id(appointment: Dict[str, Any]) -> str:
    """Finds a valid numeric Telegram chat_id for an appointment via `user_id` or `users` phone lookup."""
    uid = str(appointment.get("user_id") or "").strip()
    if uid.lstrip("-").isdigit():
        return uid

    phone = (appointment.get("patient_phone") or "").strip()
    if phone:
        try:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute(
                "SELECT user_id FROM users WHERE phone LIKE ? ORDER BY last_active_at DESC LIMIT 1",
                (f"%{phone[-7:]}%",),
            )
            row = cur.fetchone()
            conn.close()
            if row and str(row["user_id"]).strip().lstrip("-").isdigit():
                return str(row["user_id"]).strip()
        except Exception:
            pass
    return ""


def _send_telegram_patient_sync(
    chat_id: str,
    text: str,
    reply_markup: Optional[Dict[str, Any]] = None,
) -> bool:
    """Synchronously sends a Telegram message via Patient Bot #1 (`TELEGRAM_BOT_TOKEN`)."""
    token = (config.TELEGRAM_BOT_TOKEN or "").strip()
    if not token or not str(chat_id).strip().lstrip("-").isdigit():
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body: Dict[str, Any] = {
        "chat_id": str(chat_id).strip(),
        "text": text,
        "parse_mode": "HTML",
    }
    if reply_markup:
        body["reply_markup"] = reply_markup

    payload = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            return resp.status == 200
    except Exception as e:
        print(f"[1-Bot Patient Notification Warning] chat_id={chat_id}: {e}")
        return False


def send_patient_location_pin_sync(
    chat_id: str,
    latitude: float,
    longitude: float,
    title: str = "Orzu Stom Clinic",
    address: str = "",
) -> Dict[str, Any]:
    """
    Sends a native Telegram Geo-Location pin (`sendLocation`) followed by a clear landmark caption
    via Patient Bot #1 (`TELEGRAM_BOT_TOKEN`).
    """
    token = (config.TELEGRAM_BOT_TOKEN or "").strip()
    cid = str(chat_id or "").strip()
    if not token or not cid.lstrip("-").isdigit():
        return {
            "delivered": False,
            "simulated": True,
            "latitude": latitude,
            "longitude": longitude,
            "title": title,
            "address": address,
        }

    url = f"https://api.telegram.org/bot{token}/sendLocation"
    body: Dict[str, Any] = {
        "chat_id": cid,
        "latitude": float(latitude),
        "longitude": float(longitude),
    }
    payload = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    pin_sent = False
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            pin_sent = resp.status == 200
    except Exception as e:
        logger.error(f"[Telegram sendLocation Error] chat_id={cid}: {e}")

    return {
        "delivered": pin_sent,
        "chat_id": cid,
        "latitude": latitude,
        "longitude": longitude,
    }


def send_patient_nps_survey_sync(
    chat_id: str,
    appointment_id: int,
    patient_name: str,
    doctor_name: str,
    lang: str = "uz_lat",
) -> Dict[str, Any]:
    """
    Sends the post-visit 1-5 star NPS survey via Patient Bot (`TELEGRAM_BOT_TOKEN`)
    2-3 hours after the appointment ends.
    """
    doc_display = doctor_name if doctor_name.lower().startswith("dr") else f"Dr. {doctor_name}"
    if lang == "ru":
        text = (
            f"Здравствуйте, <b>{html.escape(patient_name)}</b>! 🌸\n"
            f"Как прошло ваше посещение у <b>{html.escape(doc_display)}</b>? "
            f"Пожалуйста, оцените качество обслуживания от 1 до 5 звёзд:"
        )
    elif lang == "uz_cyr":
        text = (
            f"Ассалому алайкум, <b>{html.escape(patient_name)}</b>! 🌸\n"
            f"<b>{html.escape(doc_display)}</b> қабули қандай ўтди, ўзингизни яхши ҳис қиляпсизми? "
            f"Хизматимизни 1 дан 5 гача юлдузча билан баҳоланг:"
        )
    else:
        text = (
            f"Assalomu alaykum, <b>{html.escape(patient_name)}</b>! 🌸\n"
            f"<b>{html.escape(doc_display)}</b> qabuli qanday o'tdi, o'zingizni yaxshi his qilyapsizmi? "
            f"Xizmatimiz sifatini 1 dan 5 gacha yulduzcha bilan baholang:"
        )

    inline_kb = {
        "inline_keyboard": [
            [
                {"text": "⭐️ 1", "callback_data": f"nps_rate:{appointment_id}:1"},
                {"text": "⭐️ 2", "callback_data": f"nps_rate:{appointment_id}:2"},
                {"text": "⭐️ 3", "callback_data": f"nps_rate:{appointment_id}:3"},
                {"text": "⭐️ 4", "callback_data": f"nps_rate:{appointment_id}:4"},
                {"text": "🌟 5", "callback_data": f"nps_rate:{appointment_id}:5"},
            ]
        ]
    }
    delivered = _send_telegram_patient_sync(chat_id=chat_id, text=text, reply_markup=inline_kb)
    return {
        "ok": True,
        "appointment_id": appointment_id,
        "chat_id": chat_id,
        "delivered": delivered,
        "preview": text,
    }


def send_patient_reschedule_offer_notification(
    appointment: Dict[str, Any],
    suggested_date: str,
    suggested_time: str = "",
    custom_message: str = "",
) -> Dict[str, Any]:
    """
    Sends an automated rescheduling offer via Patient Bot (`TELEGRAM_BOT_TOKEN`) when a doctor's
    schedule is blocked or moved by the Clinic Owner:
    'Assalomu alaykum, [Bemor ismi]! Texnik/uzrli sabablarga ko‘ra Dr. [Shifokor] qabulingiz belgilangan vaqtda bo‘la olmaydi. Qabulingizni ertadan keyinga ([Yangi sana]) ko‘chirishni taklif qilamiz.\n\nIltimos, tanlang:'
    with inline buttons: [✅ Yangi vaqtga roziman] | [🔄 Boshqa vaqt tanlash] | [❌ Bekor qilish]
    """
    appt_id = int(appointment.get("id") or 0)
    patient_name = appointment.get("patient_name") or "Hurmatli mijoz"
    doctor_name = appointment.get("doctor_name") or "Shifokor"
    doc_display = doctor_name if doctor_name.lower().startswith("dr") else f"Dr. {doctor_name}"
    time_suffix = f" soat {suggested_time}" if suggested_time else ""

    if custom_message and custom_message.strip():
        text = custom_message.strip()
    else:
        text = (
            f"Assalomu alaykum, <b>{html.escape(patient_name)}</b>! "
            f"Texnik/uzrli sabablarga ko‘ra <b>{html.escape(doc_display)}</b> qabulingiz belgilangan vaqtda bo‘la olmaydi. "
            f"Qabulingizni ertadan keyinga (<b>{html.escape(suggested_date)}{html.escape(time_suffix)}</b>) ko‘chirishni taklif qilamiz.\n\n"
            f"Iltimos, tanlang:"
        )

    inline_kb = {
        "inline_keyboard": [
            [
                {
                    "text": "✅ Yangi vaqtga roziman",
                    "callback_data": f"doc_resched_accept:{appt_id}",
                }
            ],
            [
                {
                    "text": "🔄 Boshqa vaqt tanlash",
                    "callback_data": f"doc_resched_other:{appt_id}",
                },
                {
                    "text": "❌ Bekor qilish",
                    "callback_data": f"doc_resched_cancel:{appt_id}",
                },
            ],
        ]
    }

    chat_id = _resolve_patient_telegram_chat_id(appointment)
    delivered = False
    if chat_id:
        delivered = _send_telegram_patient_sync(chat_id=chat_id, text=text, reply_markup=inline_kb)

    return {
        "ok": True,
        "appointment_id": appt_id,
        "chat_id": chat_id,
        "delivered": delivered,
        "queued": True,
        "preview": text,
    }


def send_patient_single_cancel_notification(
    appointment: Dict[str, Any],
    reason: str = "Shifokor jadvali o'zgarganligi sababli",
) -> Dict[str, Any]:
    """Sends a polite cancellation notice to a single patient via Patient Bot (`TELEGRAM_BOT_TOKEN`)."""
    patient_name = appointment.get("patient_name") or "Hurmatli mijoz"
    doctor_name = appointment.get("doctor_name") or "Shifokor"
    doc_display = doctor_name if doctor_name.lower().startswith("dr") else f"Dr. {doctor_name}"
    appt_date = appointment.get("appointment_date") or ""
    appt_time = appointment.get("appointment_time") or ""

    text = (
        f"Assalomu alaykum, <b>{html.escape(patient_name)}</b>!\n"
        f"Uzr so‘raymiz, <b>{html.escape(reason)}</b> tufayli <b>{html.escape(doc_display)}</b> qabulingiz "
        f"({html.escape(appt_date)} soat {html.escape(appt_time)}) bekor qilindi.\n\n"
        f"Boshqa qulay kunga yozilish uchun shu yerga o‘z vaqtingizni yozib qoldirishingiz mumkin."
    )
    chat_id = _resolve_patient_telegram_chat_id(appointment)
    delivered = _send_telegram_patient_sync(chat_id=chat_id, text=text) if chat_id else False
    return {"ok": True, "chat_id": chat_id, "delivered": delivered, "preview": text}


def send_patient_broadcast_messages(message_text: str, target: str = "all") -> Dict[str, Any]:
    """
    Broadcasts `message_text` via Patient Bot (`TELEGRAM_BOT_TOKEN`) to all registered Telegram patients
    or a filtered subset (`today`, `tomorrow`, `unbooked`, or specific date).
    """
    conn = get_db_connection()
    cur = conn.cursor()
    tgt = (target or "all").strip().lower()

    chat_ids: List[str] = []
    if tgt in {"today", "bugun", "tomorrow", "ertaga"} or re.match(r"^20\d{2}-\d{2}-\d{2}$", tgt):
        date_iso = resolve_date_iso(tgt)
        variants = get_date_variants(date_iso)
        placeholders = ",".join(["?"] * len(variants))
        cur.execute(
            f"SELECT user_id, patient_phone FROM appointments WHERE appointment_date IN ({placeholders}) AND status != 'cancelled'",
            variants,
        )
        for r in cur.fetchall():
            cid = _resolve_patient_telegram_chat_id(dict(r))
            if cid and cid not in chat_ids:
                chat_ids.append(cid)
    else:
        cur.execute("SELECT user_id FROM users ORDER BY last_active_at DESC")
        for r in cur.fetchall():
            uid = str(r["user_id"] or "").strip()
            if uid.lstrip("-").isdigit() and uid not in chat_ids:
                chat_ids.append(uid)

        cur.execute("SELECT DISTINCT user_id FROM appointments WHERE user_id != ''")
        for r in cur.fetchall():
            uid = str(r["user_id"] or "").strip()
            if uid.lstrip("-").isdigit() and uid not in chat_ids:
                chat_ids.append(uid)

    conn.close()

    delivered = 0
    formatted_msg = f"🏥 <b>Orzu Stom Clinic xabarnomasi:</b>\n\n{html.escape(message_text.strip())}"
    for cid in chat_ids:
        if _send_telegram_patient_sync(chat_id=cid, text=formatted_msg):
            delivered += 1

    return {
        "ok": True,
        "target": target,
        "recipients_count": len(chat_ids),
        "delivered_count": delivered,
    }


def build_gemini_history_from_db(session_id: str, limit: int = CHAT_HISTORY_LIMIT) -> List[Dict[str, str]]:
    """
    Fetches the last `limit` (10) messages for `chat_id` from SQLite and converts them
    into alternating `user` and `model` roles for Gemini API.
    """
    rows = get_recent_chat_history(session_id=session_id, limit=limit)
    formatted: List[Dict[str, str]] = []
    for r in rows:
        role = "user" if r.get("sender") == "user" else "model"
        text = (r.get("message") or "").strip()
        if not text:
            continue
        if formatted and formatted[-1]["role"] == role:
            formatted[-1]["text"] = f"{formatted[-1]['text']}\n{text}".strip()
        else:
            formatted.append({"role": role, "text": text})

    while formatted and formatted[0]["role"] == "model":
        formatted.pop(0)

    return formatted


# ===========================================================================
# 1-BOT: PATIENT BOT HANDLERS (Multilingual Onboarding + Sales Engine + Reminders)
# ===========================================================================
def _get_patient_welcome_text(first_name: str, clinic_name: str, lang: str) -> str:
    if lang == "ru":
        return (
            f"Здравствуйте, {first_name}! Меня зовут Малика, я координатор пациентов клиники {clinic_name}.\n"
            f"Подскажите, пожалуйста, что вас беспокоит или чем я могу вам помочь?"
        )
    if lang == "uz_cyr":
        return (
            f"Ассалому алайкум, {first_name}! Мен Малика, {clinic_name} клиникасининг бош координаториман.\n"
            f"Сизни қайси тишингиз безовта қиляпти ёки қандай ёрдам бера оламан?"
        )
    return (
        f"Assalomu alaykum, {first_name}! Men Malika, {clinic_name} klinikasining bosh koordinatoriman.\n"
        f"Sizni qaysi tishingiz bezovta qilyapti yoki qanday yordam bera olaman?"
    )


@patient_router.message(CommandStart())
async def handle_patient_start(message: Message):
    session_id = str(message.chat.id)
    first_name = message.from_user.first_name or "Hurmatli mijoz"
    full_name = (
        f"{message.from_user.first_name or ''} {message.from_user.last_name or ''}".strip()
        or first_name
    )
    username = f"@{message.from_user.username}" if message.from_user.username else ""

    await asyncio.to_thread(
        upsert_user,
        session_id,
        full_name,
        "",
        username,
        "",
        "telegram",
    )

    saved_lang = await asyncio.to_thread(get_user_language, session_id)
    if not saved_lang:
        await message.answer(
            "🇺🇿 Muloqot tilini tanlang:\n"
            "🇺🇿 Мулоқот тилини танланг:\n"
            "🇷🇺 Пожалуйста, выберите язык общения:",
            reply_markup=get_language_selection_keyboard(prefix="lang"),
        )
        return

    kb = await asyncio.to_thread(load_clinic_knowledge_base)
    clinic_name = kb["clinic"].get("name", "Orzu Stom Clinic")
    await message.answer(_get_patient_welcome_text(first_name, clinic_name, saved_lang))


@patient_router.message(Command("lang"))
async def handle_patient_lang(message: Message):
    await message.answer(
        "🇺🇿 Muloqot tilini tanlang:\n"
        "🇺🇿 Мулоқот тилини танланг:\n"
        "🇷🇺 Выберите язык общения:",
        reply_markup=get_language_selection_keyboard(prefix="lang"),
    )


@patient_router.callback_query(F.data.startswith("lang:"))
async def handle_patient_lang_callback(callback: CallbackQuery):
    lang_code = callback.data.split(":", 1)[1]
    session_id = str(callback.message.chat.id)
    first_name = callback.from_user.first_name or "Mijoz"
    full_name = (
        f"{callback.from_user.first_name or ''} {callback.from_user.last_name or ''}".strip()
        or first_name
    )
    username = f"@{callback.from_user.username}" if callback.from_user.username else ""

    await asyncio.to_thread(set_user_language, session_id, lang_code, full_name, username)
    kb = await asyncio.to_thread(load_clinic_knowledge_base)
    clinic_name = kb["clinic"].get("name", "Orzu Stom Clinic")

    confirm_toast = {
        "uz_lat": "O'zbek tili tanlandi ✅",
        "uz_cyr": "Ўзбек тили танланди ✅",
        "ru": "Выбран русский язык ✅",
    }.get(lang_code, "Til saqlandi ✅")
    await callback.answer(confirm_toast)
    await callback.message.edit_text(_get_patient_welcome_text(first_name, clinic_name, lang_code))


@patient_router.callback_query(F.data.startswith("rem_"))
async def handle_patient_reminder_callback(callback: CallbackQuery):
    """MODULE 5: Handles [✅ Ha, kelyapman] | [🔄 Vaqtni ko'chirish] | [❌ Kela olmayman] buttons."""
    parts = (callback.data or "").split(":", 1)
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer()
        return

    action_key, appt_id_str = parts[0], parts[1]
    appt_id = int(appt_id_str)
    session_id = str(callback.message.chat.id)
    lang = (await asyncio.to_thread(get_user_language, session_id)) or "uz_lat"

    appt = await asyncio.to_thread(get_appointment_by_id, appt_id)
    if not appt:
        await callback.answer("Qabul topilmadi")
        return

    if action_key == "rem_confirm":
        await asyncio.to_thread(update_appointment_status_by_id, appt_id, "booked", "confirmed")
        action_label = "✅ Kelishini tasdiqladi (Ha, kelyapman)"
        reply_msg = {
            "uz_lat": f"Katta rahmat, {appt['patient_name']}! Soat {appt['appointment_time']} da {appt['doctor_name']} qabulida sizni kutamiz.",
            "uz_cyr": f"Катта раҳмат, {appt['patient_name']}! Соат {appt['appointment_time']} да {appt['doctor_name']} қабулида сизни кутамиз.",
            "ru": f"Большое спасибо, {appt['patient_name']}! Ждём вас сегодня в {appt['appointment_time']} у {appt['doctor_name']}.",
        }.get(lang)
    elif action_key == "rem_resched":
        await asyncio.to_thread(update_appointment_status_by_id, appt_id, "booked", "reschedule_requested")
        action_label = "🔄 Vaqtni ko'chirishni so'radi"
        reply_msg = {
            "uz_lat": "Tushunarli! Sizga qaysi kun va soat (masalan, ertaga 10:00 yoki 15:30) qulayroq bo'ladi?",
            "uz_cyr": "Тушунарли! Сизга қайси кун ва соат (масалан, эртага 10:00 ёки 15:30) қулайроқ бўлади?",
            "ru": "Хорошо! Подскажите, на какой день и время (например, завтра в 10:00 или 15:30) вам удобнее перенести запись?",
        }.get(lang)
    else:
        await asyncio.to_thread(update_appointment_status_by_id, appt_id, "cancelled", "cancelled_by_patient")
        action_label = "❌ Kela olmasligini bildirdi (Bekor qilindi)"
        reply_msg = {
            "uz_lat": "Xabar berganingiz uchun rahmat! Qabulni bekor qildik. Boshqa kun yozilmoqchi bo'lsangiz, shu yerga yozishingiz mumkin.",
            "uz_cyr": "Хабар берганингиз учун раҳмат! Қабулни бекор қилдик. Бошқа кун ёзилмоқчи бўлсангиз, шу ерга ёзишингиз мумкин.",
            "ru": "Спасибо, что предупредили! Мы отменили запись. Когда будете готовы записаться снова — просто напишите нам.",
        }.get(lang)

    await asyncio.to_thread(
        send_admin_bot_reminder_response_alert,
        appt["patient_name"],
        appt["patient_phone"],
        appt["doctor_name"],
        appt["appointment_time"],
        action_label,
    )
    await callback.answer("Tasdiqlandi ✅")
    await callback.message.edit_text(reply_msg)


@patient_router.callback_query(F.data.startswith("nps_rate:"))
async def handle_patient_nps_rating_callback(callback: CallbackQuery):
    """
    Handles 1-5 star post-visit NPS ratings:
    - 4 or 5 stars -> thank warmly & share public Google Maps / Yandex Maps review link
    - 1, 2, or 3 stars -> apologize sincerely, ask for feedback, and alert Admin Bot immediately
    """
    parts = (callback.data or "").split(":")
    if len(parts) < 3 or not parts[1].isdigit() or not parts[2].isdigit():
        await callback.answer()
        return

    appt_id = int(parts[1])
    rating = int(parts[2])
    session_id = str(callback.message.chat.id)
    appt = await asyncio.to_thread(get_appointment_by_id, appt_id)
    patient_name = appt["patient_name"] if appt else (callback.from_user.first_name or "Hurmatli bemor")

    from app.tools import submit_nps_review

    res = await asyncio.to_thread(
        submit_nps_review,
        appointment_id=appt_id,
        rating=rating,
        feedback_text="",
        user_id=session_id,
        channel="telegram",
    )
    await callback.answer(f"Bahoyingiz: {'⭐️' * rating}")
    await callback.message.edit_text(res.get("reply") or res.get("message_uz", "Rahmat!"))


@patient_router.callback_query(F.data.startswith("doc_resched_"))
async def handle_patient_doctor_reschedule_callback(callback: CallbackQuery):
    """
    Handles patient responses to automated doctor schedule change notifications:
    - doc_resched_accept:{appt_id} -> [✅ Yangi vaqtga roziman]
    - doc_resched_other:{appt_id}  -> [🔄 Boshqa vaqt tanlash]
    - doc_resched_cancel:{appt_id} -> [❌ Bekor qilish]
    Updates SQLite automatically and sends an instant notification to the Admin Bot ('Xo'jayin').
    """
    parts = (callback.data or "").split(":", 1)
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer()
        return

    action_key, appt_id_str = parts[0], parts[1]
    appt_id = int(appt_id_str)
    appt = await asyncio.to_thread(get_appointment_by_id, appt_id)
    if not appt:
        await callback.answer("Qabul topilmadi")
        return

    from datetime import timedelta

    new_date = (
        appt.get("pending_reschedule_date")
        or (datetime.utcnow() + timedelta(days=2)).strftime("%Y-%m-%d")
    )
    new_time = appt.get("pending_reschedule_time") or appt.get("appointment_time") or "11:00"

    if action_key == "doc_resched_accept":
        await asyncio.to_thread(
            reschedule_appointment_by_id,
            appt_id,
            new_date,
            new_time,
            appt.get("doctor_name"),
        )
        await asyncio.to_thread(update_appointment_status_by_id, appt_id, "booked", "rescheduled_accepted")
        reply_msg = (
            f"✅ Katta rahmat, {appt['patient_name']}! Qabulingiz {new_date} kuni soat {new_time} ga "
            f"({appt['doctor_name']}) muvaffaqiyatli ko‘chirildi. Sizni kutamiz!"
        )
        admin_alert = (
            f"🔔 <b>Xo'jayin, ko‘chirilgan qabul bo‘yicha bemor javobi:</b>\n"
            f"👤 Bemor: <b>{html.escape(appt['patient_name'])}</b> ({html.escape(appt['patient_phone'])})\n"
            f"🩺 Shifokor: <b>{html.escape(appt['doctor_name'])}</b>\n"
            f"📅 Yangi vaqt: <b>{html.escape(new_date)}, soat {html.escape(new_time)}</b>\n"
            f"📌 Qaror: <b>✅ Yangi vaqtga rozilik bildirdi (Bazaga saqlandi)</b>"
        )
    elif action_key == "doc_resched_other":
        await asyncio.to_thread(update_appointment_status_by_id, appt_id, "booked", "reschedule_custom_requested")
        reply_msg = (
            f"Tushunarli, {appt['patient_name']}! Sizga qaysi kun va soat (masalan, {new_date} soat 11:00 yoki 15:00) "
            f"qulayroq bo‘ladi? Shu yerga yozib yuboring, darhol band qilib qo‘yaman."
        )
        admin_alert = (
            f"🔔 <b>Xo'jayin, ko‘chirilgan qabul bo‘yicha bemor javobi:</b>\n"
            f"👤 Bemor: <b>{html.escape(appt['patient_name'])}</b> ({html.escape(appt['patient_phone'])})\n"
            f"🩺 Shifokor: <b>{html.escape(appt['doctor_name'])}</b>\n"
            f"📌 Qaror: <b>🔄 Boshqa vaqt tanlashni so‘radi (Chatda yangi vaqt kutilmoqda)</b>"
        )
    else:
        await asyncio.to_thread(update_appointment_status_by_id, appt_id, "cancelled", "cancelled_after_block")
        reply_msg = (
            f"Xabar berganingiz uchun rahmat, {appt['patient_name']}! Qabulingiz bekor qilindi. "
            f"Keyinchalik qabulga yozilmoqchi bo‘lsangiz, istalgan vaqtda yozishingiz mumkin."
        )
        admin_alert = (
            f"🔔 <b>Xo'jayin, ko‘chirilgan qabul bo‘yicha bemor javobi:</b>\n"
            f"👤 Bemor: <b>{html.escape(appt['patient_name'])}</b> ({html.escape(appt['patient_phone'])})\n"
            f"🩺 Shifokor: <b>{html.escape(appt['doctor_name'])}</b>\n"
            f"📌 Qaror: <b>❌ Qabulni bekor qildi (Bazadan o‘chirildi)</b>"
        )

    await asyncio.to_thread(_send_telegram_admin_Sync, admin_alert)
    await callback.answer("Qabul qilindi ✅")
    await callback.message.edit_text(reply_msg)


@patient_router.message(Command("help"))
async def handle_patient_help(message: Message):
    session_id = str(message.chat.id)
    lang = (await asyncio.to_thread(get_user_language, session_id)) or "uz_lat"
    kb = await asyncio.to_thread(load_clinic_knowledge_base)
    clinic = kb["clinic"]
    if lang == "ru":
        txt = (
            f"🏥 {clinic.get('name')}\n"
            f"📍 Адрес: {clinic.get('address')} ({clinic.get('landmark')})\n"
            f"🕒 Время работы: {clinic.get('working_hours')}\n"
            f"📞 Телефон: {clinic.get('phone')}\n"
            f"🌐 Сменить язык: /lang"
        )
    elif lang == "uz_cyr":
        txt = (
            f"🏥 {clinic.get('name')}\n"
            f"📍 Манзил: {clinic.get('address')} ({clinic.get('landmark')})\n"
            f"🕒 Иш вақти: {clinic.get('working_hours')}\n"
            f"📞 Телефон: {clinic.get('phone')}\n"
            f"🌐 Тилни ўзгартириш: /lang"
        )
    else:
        txt = (
            f"🏥 {clinic.get('name')}\n"
            f"📍 Manzil: {clinic.get('address')} ({clinic.get('landmark')})\n"
            f"🕒 Ish vaqti: {clinic.get('working_hours')}\n"
            f"📞 Telefon: {clinic.get('phone')}\n"
            f"🌐 Tilni o'zgartirish: /lang"
        )
    await message.answer(txt)


async def handle_patient_voice(message: Message, bot: Bot):
    if not _claim_message_once(_PROCESSED_PATIENT_MESSAGES, message):
        return
    session_id = str(message.chat.id)
    full_name = (
        f"{message.from_user.first_name or ''} {message.from_user.last_name or ''}".strip()
        or "Telegram Mijoz"
    )
    username = f"@{message.from_user.username}" if message.from_user.username else ""

    try:
        await bot.send_chat_action(chat_id=message.chat.id, action="typing")
    except Exception:
        pass

    try:
        file = await bot.get_file(message.voice.file_id)
        buf = io.BytesIO()
        await bot.download_file(file.file_path, destination=buf)
        audio_b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
    except Exception as e:
        logger.error("Failed to download Telegram voice file for %s: %s", session_id, e)
        await message.answer(
            "Ovozingiz unchalik aniq eshitilmadi, iltimos, qayta yozib yuboring yoki yozma shaklda bildiring."
        )
        return

    transcript = await asyncio.to_thread(transcribe_audio_message, audio_b64, "audio/ogg")
    if not transcript or not transcript.strip():
        await message.answer(
            "Ovozingiz unchalik aniq eshitilmadi, iltimos, qayta yozib yuboring yoki yozma shaklda bildiring."
        )
        return

    prior_history = await asyncio.to_thread(build_gemini_history_from_db, session_id, CHAT_HISTORY_LIMIT)
    result = await asyncio.to_thread(
        process_patient_message,
        session_id=session_id,
        user_message=transcript.strip(),
        channel="telegram_voice",
        is_voice=True,
        user_full_name=full_name,
        username=username,
        prior_gemini_history=prior_history,
    )
    tool_names = [tc.get("name") for tc in (result.get("tool_calls") or []) if isinstance(tc, dict)]
    admin_kb = None
    if "escalate_to_human_admin" in tool_names or "escalate_to_human" in tool_names:
        admin_uname = (config.ADMIN_TELEGRAM_USERNAME or "@orzu_admin").strip().lstrip("@")
        admin_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="👩‍⚕️ Administratorga bevosita yozish", url=f"https://t.me/{admin_uname}")]
            ]
        )
    clean_reply = re.sub(r"\*\*(.*?)\*\*", r"\1", result.get("reply") or "").replace("**", "")
    await message.answer(clean_reply, reply_markup=admin_kb)

    # Dispatch geo-location pin strictly AFTER the confirmation receipt message
    await _dispatch_deferred_location_after_receipt(session_id, result)


async def _dispatch_deferred_location_after_receipt(session_id: str, result: Dict[str, Any]) -> None:
    """Ensures the native Telegram Geo-Location pin is sent strictly AFTER the confirmation receipt text."""
    t_calls = result.get("tool_calls") or result.get("toolCalls") or []
    needs_pin = False
    appt_id: Optional[int] = None
    for tc in t_calls:
        if not isinstance(tc, dict):
            continue
        t_name = tc.get("name")
        t_res = tc.get("result") if isinstance(tc.get("result"), dict) else {}
        if t_name in {"book_appointment", "book_appointment_to_crm_and_calendar"} and t_res.get("booked"):
            needs_pin = True
            raw_aid = t_res.get("appointment_id")
            if raw_aid and str(raw_aid).isdigit():
                appt_id = int(str(raw_aid))
        elif t_name == "send_clinic_location" and t_res.get("deferred_telegram_pin"):
            needs_pin = True
    if needs_pin:
        from app.tools import send_clinic_location

        await asyncio.to_thread(
            send_clinic_location,
            "telegram",
            session_id,
            appt_id,
            False,
        )


@patient_router.message(F.text)
async def handle_patient_text(message: Message):
    if not _claim_message_once(_PROCESSED_PATIENT_MESSAGES, message):
        return
    session_id = str(message.chat.id)
    full_name = (
        f"{message.from_user.first_name or ''} {message.from_user.last_name or ''}".strip()
        or "Telegram Mijoz"
    )
    username = f"@{message.from_user.username}" if message.from_user.username else ""

    try:
        await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")
        await asyncio.sleep(2.0)
    except Exception:
        pass

    prior_history = await asyncio.to_thread(build_gemini_history_from_db, session_id, CHAT_HISTORY_LIMIT)
    result = await asyncio.to_thread(
        process_patient_message,
        session_id=session_id,
        user_message=message.text,
        channel="telegram",
        is_voice=False,
        user_full_name=full_name,
        username=username,
        prior_gemini_history=prior_history,
    )
    tool_names = [tc.get("name") for tc in (result.get("tool_calls") or []) if isinstance(tc, dict)]
    admin_kb = None
    if "escalate_to_human_admin" in tool_names or "escalate_to_human" in tool_names:
        admin_uname = (config.ADMIN_TELEGRAM_USERNAME or "@orzu_admin").strip().lstrip("@")
        admin_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="👩‍⚕️ Administratorga bevosita yozish", url=f"https://t.me/{admin_uname}")]
            ]
        )
    clean_reply = re.sub(r"\*\*(.*?)\*\*", r"\1", result.get("reply") or "").replace("**", "")
    await message.answer(clean_reply, reply_markup=admin_kb)

    # Dispatch geo-location pin strictly AFTER the confirmation receipt message
    await _dispatch_deferred_location_after_receipt(session_id, result)


# ===========================================================================
# 2-BOT: ADMIN & DOCTOR B2B MANAGEMENT BOT HANDLERS ("XO'JAYIN" PERSONA)
# ===========================================================================
def _get_admin_welcome_text(lang: str) -> str:
    if lang == "ru":
        return (
            "👋 <b>Здравствуйте, Хозяин (Шеф)!</b>\n\n"
            "Добро пожаловать в B2B панель управления клиникой <b>DentAI Pro</b>.\n"
            "Команды: /today (Записи на сегодня) | /stats (Дневной отчёт) | /lang (Язык)\n\n"
            "Нажмите кнопку ниже для открытия Mini App или напишите любой бизнес-вопрос прямо в чат:"
        )
    if lang == "uz_cyr":
        return (
            "👋 <b>Ассалому алайкум, Хўжайин!</b>\n\n"
            "<b>DentAI Pro</b> клиника бошқарув тизимига хуш келибсиз.\n"
            "Тезкор буйруқлар: /today (Бугунги қабуллар) | /stats (Кунлик ҳисобот) | /lang (Тил)\n\n"
            "Пастдаги тугма орқали Mini App дашбордини очинг ёки менга исталган бизнес саволингизни ёзинг:"
        )
    return (
        "👋 <b>Assalomu alaykum, Xo'jayin!</b>\n\n"
        "<b>DentAI Pro</b> klinika boshqaruv tizimiga xush kelibsiz.\n"
        "Tezkor buyruqlar: /today (Bugungi qabullar) | /stats (Kunlik hisobot) | /lang (Tilni o'zgartirish)\n\n"
        "Pastdagi tugma orqali Mini App boshqaruv panelini oching yoki menga istalgan savolingizni yozing:"
    )


@admin_router.message(CommandStart())
async def handle_admin_bot_start(message: Message, bot: Bot):
    chat_id = str(message.chat.id)
    full_name = (message.from_user.full_name or "Xo'jayin").strip()
    username = f"@{message.from_user.username}" if message.from_user.username else ""

    await asyncio.to_thread(register_admin_chat, chat_id, full_name, username)

    try:
        await bot.set_chat_menu_button(
            chat_id=message.chat.id,
            menu_button=MenuButtonWebApp(
                text="Boshqaruv Paneli",
                web_app=WebAppInfo(url=get_admin_mini_app_url()),
            ),
        )
    except Exception as e:
        print(f"[2-Bot MenuButton Warning]: {e}")

    saved_lang = await asyncio.to_thread(get_admin_language, chat_id)
    if not saved_lang:
        await message.answer(
            "🇺🇿 Assalomu alaykum, Xo'jayin! Muloqot tilini tanlang:\n"
            "🇺🇿 Ассалому алайкум, Хўжайин! Мулоқот тилини танланг:\n"
            "🇷🇺 Здравствуйте! Пожалуйста, выберите язык интерфейса:",
            reply_markup=get_language_selection_keyboard(prefix="admin_lang"),
        )
        return

    await message.answer(
        _get_admin_welcome_text(saved_lang),
        parse_mode="HTML",
        reply_markup=get_admin_webapp_keyboard(saved_lang),
    )


@admin_router.message(Command("lang"))
async def handle_admin_lang(message: Message):
    await message.answer(
        "🇺🇿 Xo'jayin, muloqot tilini tanlang:\n"
        "🇺🇿 Хўжайин, мулоқот тилини танланг:\n"
        "🇷🇺 Выберите язык интерфейса:",
        reply_markup=get_language_selection_keyboard(prefix="admin_lang"),
    )


@admin_router.callback_query(F.data.startswith("admin_lang:"))
async def handle_admin_lang_callback(callback: CallbackQuery):
    lang_code = callback.data.split(":", 1)[1]
    chat_id = str(callback.message.chat.id)
    full_name = (callback.from_user.full_name or "Xo'jayin").strip()
    username = f"@{callback.from_user.username}" if callback.from_user.username else ""

    await asyncio.to_thread(set_admin_language, chat_id, lang_code, full_name, username)
    await callback.answer("Xo'p bo'ladi, Xo'jayin! ✅")
    await callback.message.edit_text(
        _get_admin_welcome_text(lang_code),
        parse_mode="HTML",
        reply_markup=get_admin_webapp_keyboard(lang_code),
    )


@admin_router.message(Command("login"))
async def handle_admin_login_command(message: Message):
    """
    Section 4.1 Multi-Tenant Authentication:
    `/login <clinic_code> <password>` (e.g. `/login ORZU01 <PAROL>`).
    Binds the administrator's `telegram_id` to `clinic_id`.
    """
    chat_id = str(message.chat.id)
    full_name = (message.from_user.full_name or "Xo'jayin").strip()
    username = f"@{message.from_user.username}" if message.from_user.username else ""
    parts = (message.text or "").strip().split()
    if len(parts) < 3:
        await message.answer(
            "🔐 <b>Assalomu alaykum, Xo'jayin!</b>\n"
            "Klinika boshqaruv tizimiga kirish uchun quyidagi formatda yozing:\n"
            "<code>/login ORZU01 PAROLINGIZ</code>",
            parse_mode="HTML",
        )
        return

    clinic_code, password = parts[1], parts[2]
    auth_res = await asyncio.to_thread(
        authenticate_admin_login,
        chat_id,
        clinic_code,
        password,
        full_name,
        username,
    )
    if not auth_res.get("ok"):
        await message.answer(
            f"❌ <b>Xatolik:</b> {html.escape(auth_res.get('message', 'Parol xato'))}",
            parse_mode="HTML",
        )
        return

    lang = (await asyncio.to_thread(get_admin_language, chat_id)) or "uz_lat"
    await message.answer(
        f"✅ <b>Assalomu alaykum, Xo'jayin!</b>\n"
        f"Siz <b>{html.escape(auth_res.get('clinic_name', 'Orzu Stom Clinic'))}</b> (Kod: <code>{html.escape(auth_res.get('clinic_code', 'ORZU01'))}</code>) "
        f"boshqaruv tizimiga muvaffaqiyatli ulandingiz!\n\n"
        f"Barcha tabiiy tildagi buyruqlar va bildirishnomalar faol.",
        parse_mode="HTML",
        reply_markup=get_admin_webapp_keyboard(lang),
    )


@admin_router.message(Command("today"))
async def handle_admin_today_command(message: Message):
    chat_id = str(message.chat.id)
    result = await asyncio.to_thread(
        process_admin_copilot_message,
        chat_id=chat_id,
        admin_message="Bugungi qabullar ro'yxatini ko'rsat",
        admin_name=message.from_user.full_name or "Xo'jayin",
    )
    await message.answer(
        _format_admin_reply_html(result["reply"]),
        parse_mode="HTML",
    )


@admin_router.message(Command("stats"))
async def handle_admin_stats_command(message: Message):
    chat_id = str(message.chat.id)
    lang = (await asyncio.to_thread(get_admin_language, chat_id)) or "uz_lat"
    report = await asyncio.to_thread(generate_daily_owner_evening_report)
    await message.answer(
        _format_admin_reply_html(report["telegram_preview"]),
        parse_mode="HTML",
        reply_markup=get_admin_webapp_keyboard(lang),
    )


def _format_admin_reply_html(raw_text: str) -> str:
    """Safely formats AI output into valid Telegram HTML while preserving <b> and <i> tags."""
    text = (raw_text or "").strip()
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    escaped = html.escape(text)
    escaped = (
        escaped.replace("&lt;b&gt;", "<b>")
        .replace("&lt;/b&gt;", "</b>")
        .replace("&lt;i&gt;", "<i>")
        .replace("&lt;/i&gt;", "</i>")
    )
    return escaped


@admin_router.message(F.text)
async def handle_admin_bot_message(message: Message):
    """
    MODULE 3: Conversational Business Copilot ("XO'JAYIN" Persona) for the Clinic Owner in Admin Chat.
    Single handler for all non-command text messages on Admin Bot.
    Only attaches the Mini App inline button when the topic/query is specifically about the panel/dashboard.
    """
    if message.text and message.text.strip().startswith("/"):
        return
    if not _claim_message_once(_PROCESSED_ADMIN_MESSAGES, message):
        return

    chat_id = str(message.chat.id)
    full_name = (message.from_user.full_name or "Xo'jayin").strip()
    username = f"@{message.from_user.username}" if message.from_user.username else ""
    await asyncio.to_thread(register_admin_chat, chat_id, full_name, username)

    lang = (await asyncio.to_thread(get_admin_language, chat_id)) or "uz_lat"
    result = await asyncio.to_thread(
        process_admin_copilot_message,
        chat_id=chat_id,
        admin_message=message.text,
        admin_name=full_name,
    )
    formatted_reply = _format_admin_reply_html(result["reply"])
    show_panel_btn = _should_attach_admin_webapp_button(message.text, result["reply"])
    await message.answer(
        formatted_reply,
        parse_mode="HTML",
        reply_markup=get_admin_webapp_keyboard(lang) if show_panel_btn else None,
    )


# ===========================================================================
# PARALLEL MULTI-BOT + 5-MIN REMINDER RUNNER ON SINGLE FASTAPI PROCESS
# ===========================================================================
async def _run_patient_bot(handle_signals: bool = False):
    if not config.TELEGRAM_BOT_TOKEN:
        BOT_RUNTIME_STATUS["patient_bot"]["mode"] = "standby_no_token"
        return

    import app.bot_patient  # noqa: F401 — ensures @dp.message(F.voice) in bot_patient.py is registered

    bot = Bot(token=config.TELEGRAM_BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(patient_router)

    try:
        me = await bot.get_me()
        BOT_RUNTIME_STATUS["bot_username"] = f"@{me.username}" if me.username else "@dentai_1bot"
        BOT_RUNTIME_STATUS["patient_bot"] = {
            "running": True,
            "username": f"@{me.username}" if me.username else "@dentai_1bot",
            "mode": "polling",
        }
        BOT_RUNTIME_STATUS["running"] = True
        BOT_RUNTIME_STATUS["mode"] = "polling"

        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Suhbatni boshlash / Начать"),
                BotCommand(command="lang", description="Tilni o'zgartirish / Сменить язык"),
                BotCommand(command="help", description="Klinika va manzil / Контакты"),
            ]
        )
        try:
            await bot.set_chat_menu_button(menu_button=MenuButtonDefault())
        except Exception:
            pass

        await bot.delete_webhook(drop_pending_updates=True)
        print(f"✅ [1-Bot: Patient Bot] ({BOT_RUNTIME_STATUS['bot_username']}) started polling.")
        await dp.start_polling(bot, handle_signals=handle_signals)
    except asyncio.CancelledError:
        BOT_RUNTIME_STATUS["patient_bot"]["running"] = False
        raise
    except Exception as e:
        BOT_RUNTIME_STATUS["patient_bot"]["running"] = False
        BOT_RUNTIME_STATUS["patient_bot"]["mode"] = "error"
        BOT_RUNTIME_STATUS["last_error"] = str(e)
        print(f"⚠️ [1-Bot: Patient Bot] error: {e}")
    finally:
        await bot.session.close()


async def _run_admin_bot(handle_signals: bool = False):
    if not config.TELEGRAM_ADMIN_BOT_TOKEN:
        BOT_RUNTIME_STATUS["admin_bot"]["mode"] = "standby_no_token"
        return

    bot = Bot(token=config.TELEGRAM_ADMIN_BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(admin_router)

    try:
        me = await bot.get_me()
        BOT_RUNTIME_STATUS["admin_bot"] = {
            "running": True,
            "username": f"@{me.username}" if me.username else "admin_bot",
            "mode": "polling",
        }

        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Klinika Boshqaruv Paneli (Mini App)"),
                BotCommand(command="today", description="Bugungi qabullar (Xo'jayin)"),
                BotCommand(command="stats", description="Kunlik hisobot (Xo'jayin)"),
                BotCommand(command="lang", description="Tilni o'zgartirish / Язык"),
            ]
        )
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(
                    text="Boshqaruv Paneli",
                    web_app=WebAppInfo(url=get_admin_mini_app_url()),
                )
            )
        except Exception as e:
            print(f"[2-Bot: Admin Bot] Global MenuButton warning: {e}")

        await bot.delete_webhook(drop_pending_updates=True)
        print(f"✅ [2-Bot: Admin & Doctor Bot] ({BOT_RUNTIME_STATUS['admin_bot']['username']}) started polling.")
        await dp.start_polling(bot, handle_signals=handle_signals)
    except asyncio.CancelledError:
        BOT_RUNTIME_STATUS["admin_bot"]["running"] = False
        raise
    except Exception as e:
        BOT_RUNTIME_STATUS["admin_bot"]["running"] = False
        BOT_RUNTIME_STATUS["admin_bot"]["mode"] = "error"
        BOT_RUNTIME_STATUS["last_error"] = str(e)
        print(f"⚠️ [2-Bot: Admin Bot] error: {e}")
    finally:
        await bot.session.close()


async def start_telegram_bot(handle_signals: bool = False):
    """
    Starts both Telegram bots AND the 5-minute Pre-Appointment Reminder scheduler concurrently
    in the background on the FastAPI server without blocking port binding:
    - Bot #1 (`TELEGRAM_BOT_TOKEN`): Patient conversational & sales bot
    - Bot #2 (`TELEGRAM_ADMIN_BOT_TOKEN`): Clinic Owner "Xo'jayin" assistant bot + Mini App
    - Scheduler (`start_reminders_scheduler`): Checks appointments every 5 minutes for 1-2h reminders
    """
    global _BOT_POLLING_STARTED
    if _BOT_POLLING_STARTED:
        return
    _BOT_POLLING_STARTED = True

    try:
        await asyncio.sleep(0.5)
        await asyncio.to_thread(init_db)
        await asyncio.to_thread(seed_data)
        await asyncio.gather(
            _run_patient_bot(handle_signals=handle_signals),
            _run_admin_bot(handle_signals=False),
            start_reminders_scheduler(),
            return_exceptions=True,
        )
    except asyncio.CancelledError:
        pass
    except Exception as e:
        BOT_RUNTIME_STATUS["last_error"] = str(e)
        print(f"⚠️ [Telegram Bots Background Task Error]: {e}")
    finally:
        _BOT_POLLING_STARTED = False


if __name__ == "__main__":
    import sys
    from pathlib import Path
    import uvicorn

    root_dir = str(Path(__file__).resolve().parent.parent)
    if root_dir not in sys.path:
        sys.path.insert(0, root_dir)

    from app.main import app

    port = int(os.environ.get("PORT", 10000))
    uvicorn.run(app, host="0.0.0.0", port=port)
