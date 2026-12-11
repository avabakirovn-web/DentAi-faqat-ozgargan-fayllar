import asyncio
import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Optional, Any
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# Ensure project root is on sys.path whether invoked via `python app/main.py`,
# `python -m app.main`, or `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.database import (
    get_db_connection,
    init_db,
    get_all_users,
    get_recent_chat_history,
)
from app.seed_data import seed_data
from app import security
from app.ai_agent import (
    process_patient_message,
    process_admin_copilot_message,
    transcribe_audio_message,
)
from app.reminders import (
    run_ghosted_leads_followup,
    generate_daily_morning_doctor_schedules,
    generate_daily_owner_evening_report,
)
from app.telegram_bot import start_telegram_bot, BOT_RUNTIME_STATUS


async def _background_startup():
    """Ikkala Telegram botni fonda ishga tushiradi (baza lifespan'da allaqachon tayyorlangan)."""
    await start_telegram_bot(handle_signals=False)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Render.com Web Service Lifespan:
    Immediately spawns the DB initialization and dual Telegram bots (Patient Bot #1 + Admin Bot #2)
    as a non-blocking background asyncio task so Uvicorn opens 0.0.0.0:$PORT instantaneously.
    """
    init_db()
    seed_data()
    bot_task = asyncio.create_task(_background_startup())
    app.state.bot_task = bot_task
    try:
        yield
    finally:
        if not bot_task.done():
            bot_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await bot_task


app = FastAPI(
    title="DentAI Clinic Agent — Unified Web, SQLite Memory & Dual Telegram Bot Server",
    version="2.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",") if o.strip()],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _bearer(authorization: Optional[str]) -> str:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def require_admin(authorization: Optional[str] = Header(default=None)) -> dict:
    """Admin API himoyasi: `Authorization: Bearer <token>` (token /api/admin/login dan olinadi)."""
    data = security.verify_admin_token(_bearer(authorization))
    if not data:
        raise HTTPException(status_code=401, detail="Avtorizatsiya talab qilinadi. Qaytadan kiring.")
    return data


def _ensure_session_access(session_id: str, authorization: Optional[str], webhook_secret: Optional[str] = None) -> None:
    """Veb-demo sessiyalari ochiq; Telegram/Instagram foydalanuvchi sessiyalari faqat admin tokeni
    yoki WEBHOOK_SECRET (Make.com/ManyChat uchun) bilan."""
    if security.is_public_session(session_id) or security.verify_webhook_secret(webhook_secret):
        return
    if not security.verify_admin_token(_bearer(authorization)):
        raise HTTPException(status_code=403, detail="Bu sessiyaga kirish taqiqlangan")



# ---------------------------------------------------------------------------
# Pydantic Request Models
# ---------------------------------------------------------------------------
class ChatRequest(BaseModel):
    session_id: str = "web_demo_main"
    message: str
    channel: str = "web_demo"
    user_full_name: Optional[str] = ""


class VoiceRequest(BaseModel):
    session_id: str = "web_demo_main"
    audio_base64: Optional[str] = None
    mime_type: str = "audio/webm"
    preset_transcript: Optional[str] = None


class ResetSessionRequest(BaseModel):
    session_id: str = "web_demo_main"


class ClinicUpdateRequest(BaseModel):
    name: str
    address: str
    landmark: str
    working_hours: str
    phone: str
    installment_info: str
    warranty_info: str
    telegram_bot_username: Optional[str] = "@dentai_1bot"


class ServiceSaveRequest(BaseModel):
    id: Optional[int] = None
    category: str
    name_uz: str
    name_ru: str
    starting_price_uzs: int
    duration_min: Optional[int] = 45
    warranty: Optional[str] = "3 yil kafolat"
    description_uz: Optional[str] = ""


class DoctorSaveRequest(BaseModel):
    id: Optional[int] = None
    name: str
    specialty_uz: str
    specialty_ru: Optional[str] = None
    experience_years: Optional[int] = 5
    work_days: Optional[str] = "Dushanba - Shanba"
    available_slots: Any = ["09:30", "11:00", "15:00"]


class StatusUpdateRequest(BaseModel):
    status: str


class FollowupRequest(BaseModel):
    session_id: Optional[str] = None


class AdminLoginRequest(BaseModel):
    login: str
    password: str


class AdminServicePriceUpdate(BaseModel):
    starting_price_uzs: int
    name_uz: Optional[str] = None
    category: Optional[str] = None


class AdminCopilotRequest(BaseModel):
    chat_id: str = "admin_web"
    message: str
    admin_name: Optional[str] = "Xo'jayin"


class AdminAppointmentMutation(BaseModel):
    status: Optional[str] = None
    appointment_date: Optional[str] = None
    appointment_time: Optional[str] = None
    doctor_name: Optional[str] = None
    notes: Optional[str] = None


# ---------------------------------------------------------------------------
# 1. Health Check Endpoints for Render.com (/ and /health and /api/health)
# ---------------------------------------------------------------------------
@app.get("/")
@app.head("/")
def root_health_check():
    """Render.com root health-check endpoint."""
    return {"status": "ok"}


@app.get("/health")
@app.head("/health")
def health_check():
    """Render.com /health endpoint."""
    return {"status": "ok"}


@app.get("/api/health")
def detailed_health_check():
    """Detailed health check endpoint for monitoring and dashboard status."""
    bot_task = getattr(app.state, "bot_task", None)
    bot_task_alive = bool(bot_task and not bot_task.done())
    users_count = len(get_all_users())
    return {
        "status": "ok",
        "service": "DentAI Pro Clinic Agent",
        "database": "sqlite_wal_active",
        "registered_users": users_count,
        "port": int(os.environ.get("PORT", 10000)),
        "telegram_bot": {
            "task_alive": bot_task_alive,
            **BOT_RUNTIME_STATUS,
        },
    }


# ---------------------------------------------------------------------------
# 1.5 Telegram Mini App (B2B Klinika Boshqaruv Paneli) Endpoints
# ---------------------------------------------------------------------------
TEMPLATES_DIR = PROJECT_ROOT / "templates"


@app.get("/admin-app")
@app.get("/mini-app")
def serve_admin_mini_app():
    """Serves the fullscreen Telegram Mini App (B2B Clinic Management Panel) HTML."""
    mini_html = TEMPLATES_DIR / "mini_app.html"
    if mini_html.is_file():
        return FileResponse(str(mini_html), media_type="text/html")
    raise HTTPException(status_code=404, detail="templates/mini_app.html not found")


@app.post("/api/admin/login")
def admin_login(req: AdminLoginRequest):
    """Klinika kodi (yoki ADMIN_LOGIN) va parol bilan kirish. Muvaffaqiyatda imzolangan vaqtinchalik token qaytaradi."""
    from app.database import authenticate_admin_login

    expected_login = os.environ.get("ADMIN_LOGIN", "admin")
    login_clean = req.login.strip()
    pwd_clean = req.password.strip()

    if not security.admin_password():
        import logging

        logging.getLogger("dentai.security").warning(
            "ADMIN_PASSWORD o'rnatilmagan: faqat bazadagi xeshlangan parollar ishlaydi"
        )

    auth_res = authenticate_admin_login("web_admin", login_clean, pwd_clean, "Xo'jayin")
    env_ok = login_clean in {expected_login, "ORZU01"} and security.password_matches_env(pwd_clean)
    if auth_res or env_ok:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT * FROM clinics WHERE id = 1")
        row = cur.fetchone()
        conn.close()
        return {
            "ok": True,
            "token": security.create_admin_token(login_clean.upper()),
            "clinic": dict(row) if row else {"name": "Orzu Stom Clinic", "code": "ORZU01"},
        }
    raise HTTPException(status_code=401, detail="Klinika kodi yoki parol noto'g'ri!")


@app.get("/api/admin/audit-logs", dependencies=[Depends(require_admin)])
def get_admin_audit_logs():
    """Returns the latest multi-tenant security & operational audit logs."""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 50")
    logs = [dict(r) for r in cur.fetchall()]
    conn.close()
    return {"audit_logs": logs}


@app.get("/api/admin/stats", dependencies=[Depends(require_admin)])
def get_admin_stats():
    """Returns real-time B2B clinic statistics for the Module 4 2x2 KPI Summary Grid."""
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("SELECT * FROM clinics WHERE id = 1")
    clinic_row = cur.fetchone()
    clinic = dict(clinic_row) if clinic_row else {}

    cur.execute("SELECT COUNT(*) AS cnt FROM leads")
    leads_count = int(cur.fetchone()["cnt"])

    cur.execute("SELECT COUNT(*) AS cnt FROM users")
    users_count = int(cur.fetchone()["cnt"])

    total_inquiries = max(leads_count, users_count)

    cur.execute("SELECT COUNT(*) AS cnt FROM leads WHERE date(last_active_at) = date('now')")
    today_leads = int(cur.fetchone()["cnt"])
    today_inquiries = today_leads if today_leads > 0 else total_inquiries

    cur.execute("SELECT COUNT(*) AS cnt FROM appointments WHERE status != 'cancelled'")
    booked_appointments = int(cur.fetchone()["cnt"])

    cur.execute(
        "SELECT COUNT(*) AS cnt FROM appointments WHERE status NOT IN ('cancelled', 'no_show') AND (appointment_date LIKE 'Bugun%' OR appointment_date = date('now') OR date(created_at) = date('now'))"
    )
    today_appointments = int(cur.fetchone()["cnt"])
    if today_appointments == 0 and booked_appointments > 0:
        today_appointments = booked_appointments

    cur.execute("SELECT COUNT(*) AS cnt FROM appointments WHERE status = 'booked'")
    pending_appointments = int(cur.fetchone()["cnt"])

    cur.execute("SELECT COUNT(*) AS cnt FROM appointments WHERE status = 'attended'")
    attended_appointments = int(cur.fetchone()["cnt"])

    cur.execute("SELECT COUNT(*) AS cnt FROM appointments WHERE status IN ('no_show', 'cancelled')")
    no_show_appointments = int(cur.fetchone()["cnt"])

    cur.execute("SELECT COUNT(*) AS cnt FROM escalations WHERE status = 'open'")
    open_escalations = int(cur.fetchone()["cnt"])

    conn.close()

    conversion_rate = (
        round((booked_appointments / total_inquiries) * 100)
        if total_inquiries > 0
        else 0
    )
    estimated_revenue_uzs = (pending_appointments + attended_appointments) * 650000

    return {
        "today_inquiries": today_inquiries,
        "total_inquiries": total_inquiries,
        "booked_appointments": booked_appointments,
        "today_appointments": today_appointments,
        "pending_appointments": pending_appointments,
        "attended_appointments": attended_appointments,
        "no_show_appointments": no_show_appointments,
        "conversion_rate": conversion_rate,
        "open_escalations": open_escalations,
        "estimated_revenue_uzs": estimated_revenue_uzs,
        "clinic": clinic,
    }


@app.get("/api/admin/appointments", dependencies=[Depends(require_admin)])
def get_admin_appointments():
    """Returns the latest booked patients from the SQLite `appointments` table plus doctors list."""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM appointments ORDER BY id DESC")
    appointments = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT * FROM doctors WHERE clinic_id = 1 ORDER BY id ASC")
    doctors = [dict(r) for r in cur.fetchall()]
    conn.close()
    return {"appointments": appointments, "doctors": doctors}


@app.patch("/api/admin/appointments/{appointment_id}", dependencies=[Depends(require_admin)])
def mutate_admin_appointment(appointment_id: int, req: AdminAppointmentMutation):
    """
    MODULE 4 Quick Actions from Patient Detail Drawer:
    - ✅ Keldi (Bajarildi) -> status = 'attended'
    - 🔄 Vaqtni ko'chirish -> updates appointment_date & appointment_time
    - ❌ Kelmadi / Bekor -> status = 'no_show' or 'cancelled'
    """
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM appointments WHERE id = ?", (appointment_id,))
    row = cur.fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Qabul yozuvi topilmadi")

    existing = dict(row)
    new_status = (req.status or existing.get("status") or "booked").strip()
    new_date = (req.appointment_date or existing.get("appointment_date") or "").strip()
    new_time = (req.appointment_time or existing.get("appointment_time") or "").strip()
    new_doc = (req.doctor_name or existing.get("doctor_name") or "").strip()
    new_notes = req.notes if req.notes is not None else existing.get("notes", "")

    cur.execute(
        """
        UPDATE appointments
        SET status = ?, appointment_date = ?, appointment_time = ?, doctor_name = ?, notes = ?
        WHERE id = ?
        """,
        (new_status, new_date, new_time, new_doc, new_notes, appointment_id),
    )
    conn.commit()
    cur.execute("SELECT * FROM appointments WHERE id = ?", (appointment_id,))
    updated = dict(cur.fetchone())
    conn.close()
    return {"ok": True, "appointment": updated}


@app.post("/api/admin/reminders/run", dependencies=[Depends(require_admin)])
async def trigger_admin_pre_appointment_reminders():
    """Triggers Module 5 Pre-Appointment Telegram + SMS reminders for upcoming appointments."""
    from app.reminders import check_and_send_upcoming_appointment_reminders

    result = await check_and_send_upcoming_appointment_reminders(force_check_all_booked=True)
    return {"ok": True, **result}


@app.get("/api/admin/services", dependencies=[Depends(require_admin)])
def get_admin_services():
    """Returns all clinic services and starting prices for the Mini App."""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM services WHERE clinic_id = 1 ORDER BY id ASC")
    services = [dict(r) for r in cur.fetchall()]
    conn.close()
    return {"services": services}


@app.put("/api/admin/services/{service_id}", dependencies=[Depends(require_admin)])
def update_admin_service_price(service_id: int, req: AdminServicePriceUpdate):
    """Updates a clinic service's starting price in SQLite from the Mini App."""
    conn = get_db_connection()
    cur = conn.cursor()
    if req.name_uz and req.category:
        cur.execute(
            "UPDATE services SET starting_price_uzs = ?, name_uz = ?, category = ? WHERE id = ?",
            (int(req.starting_price_uzs), req.name_uz, req.category, service_id),
        )
    else:
        cur.execute(
            "UPDATE services SET starting_price_uzs = ? WHERE id = ?",
            (int(req.starting_price_uzs), service_id),
        )
    conn.commit()
    conn.close()
    return {"status": "updated", "id": service_id, "starting_price_uzs": int(req.starting_price_uzs)}


@app.post("/api/admin/copilot", dependencies=[Depends(require_admin)])

async def admin_copilot_endpoint(req: AdminCopilotRequest):
    """AI Business Copilot endpoint for Clinic Owner queries grounded in live SQLite data."""
    if not req.message or not req.message.strip():
        raise HTTPException(status_code=400, detail="Savol matni kiritilishi shart")
    result = await asyncio.to_thread(
        process_admin_copilot_message,
        chat_id=req.chat_id,
        admin_message=req.message,
        admin_name=req.admin_name or "Klinika Rahbari",
    )
    return result


# ---------------------------------------------------------------------------
# 2. Full Dashboard, Users, Appointments & Chat History API Endpoints
# ---------------------------------------------------------------------------
@app.get("/api/users", dependencies=[Depends(require_admin)])
def list_users():
    """Returns all registered patients from the `users` table with message and appointment counts."""
    return {"users": get_all_users()}


@app.get("/api/history/{session_id}")
def get_session_history(
    session_id: str,
    limit: int = Query(default=10, ge=1, le=50),
    authorization: Optional[str] = Header(default=None),
):
    """Returns the last `limit` (default 10) chat messages for a given user/session."""
    _ensure_session_access(session_id, authorization)
    return {
        "session_id": session_id,
        "limit": limit,
        "messages": get_recent_chat_history(session_id=session_id, limit=limit),
    }


@app.get("/api/dashboard", dependencies=[Depends(require_admin)])
def get_dashboard(session_id: str = Query(default="web_demo_main")):
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("SELECT * FROM clinics WHERE id = 1")
    clinic_row = cur.fetchone()
    clinic = dict(clinic_row) if clinic_row else {}

    cur.execute("SELECT * FROM doctors WHERE clinic_id = 1 ORDER BY id ASC")
    doctors = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT * FROM services WHERE clinic_id = 1 ORDER BY id ASC")
    services = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT * FROM appointments ORDER BY id DESC")
    appointments = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT * FROM leads ORDER BY id DESC")
    leads = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT * FROM escalations ORDER BY id DESC")
    escalations = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT * FROM webhook_logs ORDER BY id DESC LIMIT 25")
    webhook_logs = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT * FROM scheduled_tasks ORDER BY id DESC LIMIT 30")
    scheduled_tasks = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT * FROM nps_reviews ORDER BY id DESC LIMIT 30")
    nps_reviews = [dict(r) for r in cur.fetchall()]

    cur.execute(
        "SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id ASC",
        (session_id,),
    )
    chat_messages = [dict(r) for r in cur.fetchall()]
    conn.close()

    return {
        "clinic": clinic,
        "users": get_all_users(),
        "doctors": doctors,
        "services": services,
        "appointments": appointments,
        "leads": leads,
        "escalations": escalations,
        "webhookLogs": webhook_logs,
        "scheduledTasks": scheduled_tasks,
        "npsReviews": nps_reviews,
        "chatMessages": chat_messages,
        "doctorReports": generate_daily_morning_doctor_schedules(),
        "ownerReport": generate_daily_owner_evening_report(),
    }


@app.post("/api/chat")
async def chat_endpoint(
    req: ChatRequest,
    authorization: Optional[str] = Header(default=None),
    x_webhook_secret: Optional[str] = Header(default=None),
):
    _ensure_session_access(req.session_id, authorization, x_webhook_secret)
    if not req.message or not req.message.strip():
        raise HTTPException(status_code=400, detail="Message is required")
    result = await asyncio.to_thread(
        process_patient_message,
        session_id=req.session_id,
        user_message=req.message,
        channel=req.channel,
        is_voice=False,
        user_full_name=req.user_full_name or "",
    )
    return result


@app.post("/api/voice")
async def voice_endpoint(
    req: VoiceRequest,
    authorization: Optional[str] = Header(default=None),
    x_webhook_secret: Optional[str] = Header(default=None),
):
    _ensure_session_access(req.session_id, authorization, x_webhook_secret)
    transcript = (req.preset_transcript or "").strip()
    if not transcript:
        transcript = (
            await asyncio.to_thread(
                transcribe_audio_message,
                req.audio_base64 or "",
                req.mime_type,
            )
        ).strip()
    if not transcript:
        empty_reply = "Ovozingiz unchalik aniq eshitilmadi, iltimos, qayta yozib yuboring yoki yozma shaklda bildiring."
        return {
            "transcript": "",
            "reply": empty_reply,
            "language": "uz_lat",
            "toolCalls": [],
            "tool_calls": [],
            "mode": "voice_unintelligible",
        }
    result = await asyncio.to_thread(
        process_patient_message,
        session_id=req.session_id,
        user_message=transcript,
        channel="voice",
        is_voice=True,
    )
    return {"transcript": transcript, **result}


@app.post("/api/chat/reset")
def reset_chat_session(req: ResetSessionRequest, authorization: Optional[str] = Header(default=None)):
    _ensure_session_access(req.session_id, authorization)
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM chat_messages WHERE session_id = ?", (req.session_id,))
    conn.commit()
    conn.close()
    return {"status": "cleared"}


@app.put("/api/clinic", dependencies=[Depends(require_admin)])
def update_clinic(req: ClinicUpdateRequest):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE clinics
        SET name = ?, address = ?, landmark = ?, working_hours = ?, phone = ?,
            installment_info = ?, warranty_info = ?, telegram_bot_username = ?
        WHERE id = 1
        """,
        (
            req.name,
            req.address,
            req.landmark,
            req.working_hours,
            req.phone,
            req.installment_info,
            req.warranty_info,
            req.telegram_bot_username or "@dentai_1bot",
        ),
    )
    conn.commit()
    conn.close()
    return {"status": "updated"}


@app.post("/api/services", dependencies=[Depends(require_admin)])
def save_service(req: ServiceSaveRequest):
    conn = get_db_connection()
    cur = conn.cursor()
    if req.id:
        cur.execute(
            """
            UPDATE services
            SET category = ?, name_uz = ?, name_ru = ?, starting_price_uzs = ?,
                duration_min = ?, warranty = ?, description_uz = ?
            WHERE id = ?
            """,
            (
                req.category,
                req.name_uz,
                req.name_ru,
                int(req.starting_price_uzs),
                int(req.duration_min or 45),
                req.warranty or "3 yil kafolat",
                req.description_uz or "",
                int(req.id),
            ),
        )
    else:
        cur.execute(
            """
            INSERT INTO services (clinic_id, category, name_uz, name_ru, starting_price_uzs, duration_min, warranty, description_uz)
            VALUES (1, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                req.category,
                req.name_uz,
                req.name_ru,
                int(req.starting_price_uzs),
                int(req.duration_min or 45),
                req.warranty or "3 yil kafolat",
                req.description_uz or "",
            ),
        )
    conn.commit()
    conn.close()
    return {"status": "saved"}


@app.delete("/api/services/{service_id}", dependencies=[Depends(require_admin)])
def delete_service(service_id: int):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM services WHERE id = ?", (service_id,))
    conn.commit()
    conn.close()
    return {"status": "deleted"}


@app.post("/api/doctors", dependencies=[Depends(require_admin)])
def save_doctor(req: DoctorSaveRequest):
    slots_str = (
        req.available_slots
        if isinstance(req.available_slots, str)
        else json.dumps(req.available_slots or ["09:30", "11:00", "15:00"])
    )
    conn = get_db_connection()
    cur = conn.cursor()
    if req.id:
        cur.execute(
            """
            UPDATE doctors
            SET name = ?, specialty_uz = ?, specialty_ru = ?, experience_years = ?,
                work_days = ?, available_slots = ?
            WHERE id = ?
            """,
            (
                req.name,
                req.specialty_uz,
                req.specialty_ru or req.specialty_uz,
                int(req.experience_years or 5),
                req.work_days or "Dushanba - Shanba",
                slots_str,
                int(req.id),
            ),
        )
    else:
        cur.execute(
            """
            INSERT INTO doctors (clinic_id, name, specialty_uz, specialty_ru, experience_years, work_days, available_slots)
            VALUES (1, ?, ?, ?, ?, ?, ?)
            """,
            (
                req.name,
                req.specialty_uz,
                req.specialty_ru or req.specialty_uz,
                int(req.experience_years or 5),
                req.work_days or "Dushanba - Shanba",
                slots_str,
            ),
        )
    conn.commit()
    conn.close()
    return {"status": "saved"}


@app.patch("/api/appointments/{appointment_id}", dependencies=[Depends(require_admin)])
def update_appointment_status(appointment_id: int, req: StatusUpdateRequest):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("UPDATE appointments SET status = ? WHERE id = ?", (req.status, appointment_id))
    conn.commit()
    conn.close()
    return {"status": "updated"}


@app.patch("/api/escalations/{escalation_id}", dependencies=[Depends(require_admin)])
def update_escalation_status(escalation_id: int, req: StatusUpdateRequest):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        "UPDATE escalations SET status = ? WHERE id = ?",
        (req.status or "resolved", escalation_id),
    )
    conn.commit()
    conn.close()
    return {"status": "resolved"}


@app.post("/api/reminders/followup", dependencies=[Depends(require_admin)])
def trigger_followup(req: Optional[FollowupRequest] = None):
    session_id = req.session_id if req else None
    return run_ghosted_leads_followup(session_id)


class NpsSurveyTriggerRequest(BaseModel):
    appointment_id: Optional[int] = None


class NpsSubmitRequest(BaseModel):
    appointment_id: str = "1"
    user_id: str = "web_demo_main"
    patient_name: str = "Sardor Alimov"
    rating: int = 5
    feedback: str = ""
    channel: str = "telegram"


@app.post("/api/nps/survey", dependencies=[Depends(require_admin)])
def trigger_nps_survey(req: Optional[NpsSurveyTriggerRequest] = None):
    from app.reminders import run_post_visit_nps_surveys

    appt_id = req.appointment_id if req else None
    return run_post_visit_nps_surveys(force_all=True, appointment_id=appt_id)


@app.post("/api/nps/submit")
def submit_nps_rating(req: NpsSubmitRequest, authorization: Optional[str] = Header(default=None)):
    if req.user_id:
        _ensure_session_access(str(req.user_id), authorization)
    from app.tools import submit_nps_review
    from app.database import save_chat_message

    appt_id_int = int(req.appointment_id) if str(req.appointment_id).isdigit() else 1
    res = submit_nps_review(
        appointment_id=appt_id_int,
        rating=req.rating,
        feedback_text=req.feedback,
        user_id=req.user_id,
        channel=req.channel,
    )
    if req.user_id:
        save_chat_message(
            session_id=req.user_id,
            sender="assistant",
            message=res.get("reply") or res.get("message_uz", ""),
            language="uz_lat",
            tool_calls_json=json.dumps([{"name": "submit_nps_review", "args": {"rating": req.rating}, "result": res}]),
            is_voice=0,
        )
    return res


@app.post("/api/seed/reset", dependencies=[Depends(require_admin)])
def reset_seed_data():
    """BARCHA ma'lumotni o'chirib, demo ma'lumotni qayta yaratadi. Faqat ALLOW_SEED_RESET=1 bo'lganda ishlaydi."""
    if os.getenv("ALLOW_SEED_RESET", "0") != "1":
        raise HTTPException(status_code=403, detail="Seed reset o'chirilgan (ALLOW_SEED_RESET=1 kerak)")
    seed_data(force=True)
    return {"status": "reset_complete"}


# ---------------------------------------------------------------------------
# 2.5 Meta (Instagram / Facebook) Webhook Verification (GET) & Events (POST)
# ---------------------------------------------------------------------------
from app.instagram_webhook import instagram_router

app.include_router(instagram_router)


# ---------------------------------------------------------------------------
# 3. Static SPA Serving (dist/) for Unified Render Deployment
# ---------------------------------------------------------------------------
DIST_DIR = PROJECT_ROOT / "dist"
if (DIST_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(DIST_DIR / "assets")), name="assets")


@app.get("/{full_path:path}")
def serve_spa_or_status(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API endpoint not found")

    if DIST_DIR.exists():
        candidate = DIST_DIR / full_path
        if full_path and candidate.is_file():
            return FileResponse(str(candidate))
        index_file = DIST_DIR / "index.html"
        if index_file.is_file():
            return FileResponse(str(index_file))

    return JSONResponse({"status": "ok"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    uvicorn.run(app, host="0.0.0.0", port=port)
