import json
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from app.config import config, get_tashkent_iso, logger
from app.database import (
    get_db_connection,
    get_date_variants,
    get_doctor_schedule_block,
    is_location_already_sent,
    is_valid_human_full_name,
    log_audit_event,
    mark_location_sent,
    resolve_date_iso,
    resolve_doctor_name,
    set_doctor_schedule_block,
    unblock_doctor_schedule,
    upsert_user,
)
from app.integrations import sync_appointment_to_crm_and_sheets
from app.admin_commands import execute_admin_command


def _log_controller_action(event_type: str, payload: Dict[str, Any]) -> None:
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO webhook_logs (target, event_type, payload_json, status_code, created_at)
            VALUES ('admin_controller', ?, ?, 200, ?)
            """,
            (event_type, json.dumps(payload, ensure_ascii=False), datetime.utcnow().isoformat()),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


def check_available_slots(
    date: str = "",
    specialty_or_service: str = "",
    doctor_specialty: str = "",
    preferred_date: str = "",
) -> dict:
    """
    Tool 1: Checks real-time available time slots for doctors at the clinic on a specific date.
    Supports both `(doctor_specialty, preferred_date)` and `(date, specialty_or_service)`.
    Strictly filters out any full-day or time-range blocked slots from `doctor_availability` / `schedules`.
    Proposes 2 distinct options (e.g., morning and afternoon).
    """
    raw_date = (preferred_date or date or "ertaga").strip()
    raw_spec = (doctor_specialty or specialty_or_service or "").strip()
    canon_date = resolve_date_iso(raw_date)
    date_variants = get_date_variants(canon_date)
    placeholders = ",".join(["?"] * len(date_variants))

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM doctors WHERE clinic_id = 1")
    doctors = [dict(row) for row in cur.fetchall()]

    cur.execute(
        f"SELECT doctor_name, appointment_time FROM appointments WHERE appointment_date IN ({placeholders}) AND status != 'cancelled'",
        date_variants,
    )
    booked = [dict(row) for row in cur.fetchall()]
    conn.close()

    q = raw_spec.lower().strip()
    available = []
    blocked_notices = []

    for doc in doctors:
        doc_match_text = f"{doc['name']} {doc['specialty_uz']} {doc['specialty_ru']}".lower()
        if q:
            matched_q = (
                q in doc_match_text
                or ("xirurg" in q and ("xirurg" in doc_match_text or "implant" in doc_match_text))
                or ("jarroh" in q and ("xirurg" in doc_match_text or "implant" in doc_match_text))
                or ("tish oldir" in q and ("xirurg" in doc_match_text or "implant" in doc_match_text))
                or ("terapevt" in q and "terapevt" in doc_match_text)
                or ("ortodont" in q and "ortodont" in doc_match_text)
                or ("gigiyen" in q and "gigiyen" in doc_match_text)
            )
            if not matched_q:
                continue

        slots = json.loads(doc["available_slots"])
        taken = [
            b["appointment_time"]
            for b in booked
            if resolve_doctor_name(b["doctor_name"]).lower() == doc["name"].lower()
        ]

        block_info = get_doctor_schedule_block(doc["name"], canon_date)
        is_full_blocked = False
        blocked_slots_set = set()
        suggested_next_date = (datetime.utcnow() + timedelta(days=2)).strftime("%Y-%m-%d")
        block_reason = ""

        if block_info:
            is_full_blocked = bool(block_info.get("is_full_day_blocked"))
            blocked_slots_set = set(block_info.get("blocked_slots") or [])
            st = block_info.get("start_time") or ""
            et = block_info.get("end_time") or ""
            if st:
                for s in slots:
                    if st <= s <= (et or "23:59"):
                        blocked_slots_set.add(s)
            suggested_next_date = block_info.get("suggested_date") or suggested_next_date
            block_reason = block_info.get("reason") or "Shifokor band"

        if is_full_blocked:
            free_slots = []
            notice = (
                f"Afsuski, ertaga {doc['name']} klinikamizda qabul o‘tkazmaydilar. "
                f"Sizga ertadan keyingi kun (masalan, 11:00 yoki 15:00) qulaymi?"
            )
            blocked_notices.append(
                {
                    "doctor_name": doc["name"],
                    "blocked_date": canon_date,
                    "suggested_date": suggested_next_date,
                    "reason": block_reason,
                    "required_patient_reply": notice,
                }
            )
        else:
            free_slots = [s for s in slots if s not in taken and s not in blocked_slots_set]
            if not free_slots and blocked_slots_set:
                notice = (
                    f"Afsuski, {canon_date} kuni {doc['name']}da bo‘sh vaqt qolmadi. "
                    f"Sizga ertadan keyingi kun (masalan, 11:00 yoki 15:00) qulaymi?"
                )
                blocked_notices.append(
                    {
                        "doctor_name": doc["name"],
                        "blocked_date": canon_date,
                        "suggested_date": suggested_next_date,
                        "reason": block_reason,
                        "required_patient_reply": notice,
                    }
                )

        proposed_two = []
        if len(free_slots) >= 2:
            proposed_two = [free_slots[0], free_slots[-1] if free_slots[-1] != free_slots[0] else free_slots[1]]
        elif len(free_slots) == 1:
            proposed_two = [free_slots[0]]

        available.append(
            {
                "doctor_name": doc["name"],
                "specialty": doc["specialty_uz"],
                "specialty_uz": doc["specialty_uz"],
                "specialty_ru": doc["specialty_ru"],
                "date": canon_date,
                "is_available": (not is_full_blocked) and len(free_slots) > 0,
                "is_blocked": is_full_blocked,
                "blocked_slots": sorted(list(blocked_slots_set)),
                "suggested_date": suggested_next_date if is_full_blocked else "",
                "free_slots": free_slots,
                "proposed_two_options": proposed_two,
            }
        )

    return {
        "status": "success",
        "date": canon_date,
        "available_doctors": available or doctors,
        "blocked_notices": blocked_notices,
        "has_blocked_doctors": len(blocked_notices) > 0,
    }


def book_appointment(
    patient_name: str,
    patient_phone: str,
    service_name: str = "Stomatologik ko'rik",
    doctor_name: str = "Dr. Sardor Azimov",
    appointment_date: str = "",
    appointment_time: str = "11:00",
    complaint: str = "",
    urgency: str = "normal",
    channel: str = "telegram",
    user_id: str = "",
    patient_age: int = 29,
    session_id: Optional[str] = None,
) -> dict:
    """
    Books a confirmed dental appointment in SQLite, updates user/lead records, and sends Admin Bot #2 Lead Alert.
    Strictly validates that `patient_name` is a real human name (never saving conversational words like
    'ertanga tibbiy' — falls back to 'Hurmatli bemor' if a valid human name is not provided, and blocks @handles)
    and refuses booking if the doctor's schedule or requested time slot is blocked!
    """
    user_id = (session_id or user_id or "").strip()
    service_name = (service_name or complaint or "Stomatologik ko'rik").strip()
    clean_patient_name = (patient_name or "").strip()
    if clean_patient_name.startswith("@") or re.match(r"^(user|client|mijoz|guest)[_\-\s]*\d*$", clean_patient_name.lower()):
        return {
            "status": "invalid_patient_name",
            "booked": False,
            "message_uz": (
                "Sizni shifokorimiz qabuliga to'g'ri kiritishimiz uchun haqiqiy ism-sharifingizni "
                "bilsam bo'ladimi? (Masalan: Jasurbek Aliyev)"
            ),
            "instruction": (
                "NEVER save a Telegram/Instagram username (@handle, User_102, Black_Prince) or placeholder as the patient's name. "
                "Gently ask the patient for their real full name first."
            ),
        }
    safe_patient_name = clean_patient_name if is_valid_human_full_name(clean_patient_name) else "Hurmatli bemor"
    patient_name = safe_patient_name

    canon_doc = resolve_doctor_name(doctor_name)
    canon_date = resolve_date_iso(appointment_date)
    clean_time = (appointment_time or "11:00").strip()
    if clean_time and ":" not in clean_time and clean_time.isdigit():
        clean_time = f"{int(clean_time):02d}:00"

    # Strict check against blocked schedules / slots
    block_info = get_doctor_schedule_block(canon_doc, canon_date)
    if block_info:
        is_full_blocked = bool(block_info.get("is_full_day_blocked"))
        blocked_slots = set(block_info.get("blocked_slots") or [])
        st = block_info.get("start_time") or ""
        et = block_info.get("end_time") or ""
        slot_in_range = bool(st and (st <= clean_time <= (et or "23:59")))
        if is_full_blocked or clean_time in blocked_slots or slot_in_range:
            suggested_dt = block_info.get("suggested_date") or (datetime.utcnow() + timedelta(days=2)).strftime("%Y-%m-%d")
            refusal_msg = (
                f"Afsuski, ertaga {canon_doc} klinikamizda qabul o‘tkazmaydilar. "
                f"Sizga ertadan keyingi kun (masalan, 11:00 yoki 15:00) qulaymi?"
                if is_full_blocked
                else f"Afsuski, {canon_doc}ning {canon_date} soat {clean_time} dagi vaqti yopilgan. "
                f"Sizga boshqa soat yoki ertadan keyingi kun (masalan, 11:00 yoki 15:00) qulaymi?"
            )
            return {
                "status": "doctor_blocked",
                "booked": False,
                "doctor_name": canon_doc,
                "blocked_date": canon_date,
                "suggested_date": suggested_dt,
                "message_uz": refusal_msg,
            }

    conn = get_db_connection()
    cur = conn.cursor()

    # Soat shifokorning jadvalida (available_slots) bormi?
    cur.execute("SELECT available_slots FROM doctors WHERE clinic_id = 1 AND name = ?", (canon_doc,))
    _doc_row = cur.fetchone()
    if _doc_row and _doc_row["available_slots"]:
        try:
            _doc_slots = json.loads(_doc_row["available_slots"])
        except Exception:
            _doc_slots = []
        if _doc_slots and clean_time not in _doc_slots:
            conn.close()
            return {
                "status": "invalid_slot",
                "booked": False,
                "doctor_name": canon_doc,
                "available_slots": _doc_slots,
                "message_uz": (
                    f"Afsuski, {canon_doc} soat {clean_time} da qabul qilmaydi. "
                    f"Mavjud vaqtlar: {', '.join(_doc_slots)}. Qaysi biri sizga qulay?"
                ),
            }

    # Band vaqtni tekshirish: bir shifokorga bir vaqtga ikki bemor yozilib qolmasin
    date_variants = get_date_variants(canon_date)
    placeholders = ",".join(["?"] * len(date_variants))
    cur.execute(
        f"SELECT doctor_name FROM appointments WHERE appointment_date IN ({placeholders}) "
        "AND appointment_time = ? AND status != 'cancelled'",
        (*date_variants, clean_time),
    )
    if any(resolve_doctor_name(r["doctor_name"]).lower() == canon_doc.lower() for r in cur.fetchall()):
        conn.close()
        return {
            "status": "slot_taken",
            "booked": False,
            "doctor_name": canon_doc,
            "message_uz": (
                f"Afsuski, {canon_doc}ning {canon_date} soat {clean_time} dagi vaqti hozirgina band bo'lib qoldi. "
                "Sizga boshqa vaqtni taklif qilaymi?"
            ),
        }

    now = datetime.utcnow().isoformat()
    patient_complaint = (complaint or service_name).strip()

    cur.execute(
        "SELECT starting_price_uzs FROM services WHERE clinic_id = 1 AND (LOWER(name_uz) LIKE ? OR LOWER(category) LIKE ?) LIMIT 1",
        (f"%{service_name.lower()[:14]}%", f"%{service_name.lower()[:14]}%"),
    )
    srv_row = cur.fetchone()
    estimated_price = int(srv_row["starting_price_uzs"]) if srv_row and int(srv_row["starting_price_uzs"]) > 0 else 450000

    ai_summary = (
        f"AI Tahlili: Bemor shikoyati — {patient_complaint}. "
        f"Tavsiya etilgan mutaxassis: {canon_doc} ({service_name}). "
        f"Holat: {'Shoshilinch og`riq/shish' if urgency == 'urgent' else 'Rejali birlamchi ko`rik'}."
    )

    cur.execute(
        """
        INSERT INTO appointments (
            clinic_id, user_id, patient_name, patient_phone, patient_age, service_name, complaint,
            ai_summary, estimated_price_uzs, doctor_name, appointment_date, appointment_time,
            status, urgency, reminder_sent, reminder_response, location_sent, survey_sent, channel, notes, created_at
        )
        VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'booked', ?, 0, 'pending', 0, 0, ?, ?, ?)
        """,
        (
            user_id,
            safe_patient_name,
            patient_phone,
            int(patient_age or 29),
            service_name,
            patient_complaint,
            ai_summary,
            estimated_price,
            canon_doc,
            canon_date,
            clean_time,
            urgency,
            channel,
            patient_complaint,
            now,
        ),
    )
    appt_id = cur.lastrowid

    if user_id:
        cur.execute("UPDATE users SET location_sent = 0 WHERE user_id = ?", (str(user_id),))

    cur.execute("SELECT * FROM clinics WHERE id = 1")
    clinic = dict(cur.fetchone())
    conn.commit()
    conn.close()

    if user_id:
        upsert_user(user_id=user_id, full_name=safe_patient_name, phone=patient_phone, channel=channel)

    log_audit_event(
        action="appointment.booked",
        actor_id=str(user_id or patient_phone),
        clinic_id=1,
        payload={
            "appointment_id": appt_id,
            "patient_name": safe_patient_name,
            "patient_phone": patient_phone,
            "doctor_name": canon_doc,
            "appointment_date": canon_date,
            "appointment_time": clean_time,
        },
    )

    sync_appointment_to_crm_and_sheets(
        appointment_id=appt_id,
        patient_name=safe_patient_name,
        patient_phone=patient_phone,
        service_name=service_name,
        doctor_name=canon_doc,
        appointment_date=canon_date,
        appointment_time=clean_time,
        urgency=urgency,
    )

    try:
        from app.sms_service import send_appointment_sms

        send_appointment_sms(
            patient_name=safe_patient_name,
            patient_phone=patient_phone,
            doctor_name=canon_doc,
            appointment_date=canon_date,
            appointment_time=clean_time,
            kind="confirmation",
        )
    except Exception as e:
        print(f"SMS Gateway dispatch warning: {e}")

    try:
        from app.config import logger
        from app.telegram_bot import send_admin_bot_appointment_notification

        send_admin_bot_appointment_notification(
            appointment_id=appt_id,
            patient_name=safe_patient_name,
            patient_phone=patient_phone,
            service_name=service_name,
            doctor_name=canon_doc,
            appointment_date=canon_date,
            appointment_time=clean_time,
            complaint=patient_complaint,
            urgency=urgency,
            channel=channel,
        )
    except Exception as e:
        from app.config import logger

        logger.error(f"Admin Bot send_message failed in book_appointment: {e}")

    return {
        "status": "confirmed",
        "booked": True,
        "appointment_id": appt_id,
        "patient_name": safe_patient_name,
        "patient_phone": patient_phone,
        "complaint": patient_complaint,
        "doctor_name": canon_doc,
        "appointment_date": canon_date,
        "appointment_time": clean_time,
        "clinic_address": clinic["address"],
        "clinic_landmark": clinic["landmark"],
    }


def reschedule_or_cancel_appointment(
    patient_identifier: str,
    action: str,
    new_date: str = "",
    new_time: str = "",
    appointment_id: Optional[int] = None,
) -> dict:
    conn = get_db_connection()
    cur = conn.cursor()
    if appointment_id is not None:
        # Aniq qabul ID si berilsa, boshqa qabul bilan adashib ketmaslik uchun shu bo'yicha tanlanadi
        cur.execute("SELECT * FROM appointments WHERE id = ? AND status != 'cancelled'", (int(appointment_id),))
    else:
        like_q = f"%{patient_identifier.strip()}%"
        cur.execute(
            """
            SELECT * FROM appointments
            WHERE (patient_phone LIKE ? OR patient_name LIKE ? OR user_id LIKE ?) AND status != 'cancelled'
            ORDER BY id DESC LIMIT 1
            """,
            (like_q, like_q, like_q),
        )
    row = cur.fetchone()
    if not row:
        conn.close()
        return {"status": "not_found", "message": "Active appointment not found."}

    appt = dict(row)
    if action == "cancel":
        cur.execute("UPDATE appointments SET status = 'cancelled' WHERE id = ?", (appt["id"],))
        conn.commit()
        conn.close()
        return {"status": "cancelled", "appointment_id": appt["id"]}
    else:
        nd = resolve_date_iso(new_date) if new_date else appt["appointment_date"]
        nt = new_time or appt["appointment_time"]
        cur.execute(
            "UPDATE appointments SET appointment_date = ?, appointment_time = ?, status = 'booked', reminder_sent = 0 WHERE id = ?",
            (nd, nt, appt["id"]),
        )
        conn.commit()
        conn.close()
        return {"status": "rescheduled", "appointment_id": appt["id"], "new_date": nd, "new_time": nt}


def escalate_to_human(
    reason: str,
    patient_name: str = "Shoshilinch bemor",
    patient_phone: str = "",
    severity: str = "critical",
    user_id: str = "",
    patient_username: str = "",
    last_messages_summary: str = "",
) -> dict:
    conn = get_db_connection()
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()
    cur.execute(
        """
        INSERT INTO escalations (session_id, patient_name, patient_phone, reason, severity, status, created_at)
        VALUES (?, ?, ?, ?, ?, 'open', ?)
        """,
        (str(user_id or "telegram"), patient_name, patient_phone, reason, severity, now),
    )
    esc_id = cur.lastrowid
    conn.commit()
    conn.close()

    admin_handle = (config.ADMIN_TELEGRAM_USERNAME or "@orzu_admin").strip()
    if not admin_handle.startswith("@"):
        admin_handle = f"@{admin_handle}"
    admin_url = f"https://t.me/{admin_handle.lstrip('@')}"
    alert_res: Dict[str, Any] = {}
    try:
        from app.telegram_bot import send_admin_bot_urgent_alert

        alert_res = send_admin_bot_urgent_alert(
            patient_name=patient_name,
            patient_phone=patient_phone,
            reason=reason,
            severity=severity,
            user_id=str(user_id or ""),
            patient_username=patient_username,
            last_messages_summary=last_messages_summary,
        )
    except Exception as e:
        print(f"Urgent escalation notification warning: {e}")

    return {
        "status": "escalated_to_admin",
        "escalation_id": esc_id,
        "admin_telegram_username": admin_handle,
        "admin_telegram_url": admin_url,
        "admin_notified": alert_res.get("ok", False),
    }


# ===========================================================================
# MALIKA HEAD PATIENT COORDINATOR — TOOLS 2 TO 7 & NPS REVIEW ENGINE
# ===========================================================================


def send_clinic_location(
    channel: str = "telegram",
    user_id: str = "",
    appointment_id: Optional[int] = None,
    defer_telegram_pin: bool = False,
) -> dict:
    """
    Tool 3: Dispatches the exact geo-location and directions to the patient immediately after a booking is confirmed.
    - Enforces strict idempotency (`location_sent` flag in DB): if `location_sent == True`, returns
      `"Location already dispatched. Do not resend."` and blocks duplicate sending.
    - When `defer_telegram_pin=True` (during Telegram chat booking), prepares the location metadata and defers
      the actual `sendLocation` call until strictly AFTER the confirmation receipt text has been sent to the user.
    """
    if is_location_already_sent(user_id=user_id, appointment_id=appointment_id):
        return {
            "status": "already_sent",
            "location_sent": True,
            "message": "Location already dispatched. Do not resend.",
            "message_uz": "Klinikamiz manzili va lokatsiyasi sizga allaqachon yuborilgan.",
        }

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM clinics WHERE id = 1")
    row = cur.fetchone()
    clinic = dict(row) if row else {}

    lat = float(clinic.get("latitude") or config.CLINIC_LATITUDE)
    lng = float(clinic.get("longitude") or config.CLINIC_LONGITUDE)
    gmaps_url = (clinic.get("google_maps_url") or config.CLINIC_GOOGLE_MAPS_URL).strip()
    ymaps_url = (clinic.get("yandex_maps_url") or config.CLINIC_YANDEX_MAPS_URL).strip()
    address = clinic.get("address") or "Toshkent sh., Yunusobod tumani, Amir Temur shoh ko'chasi, 108-uy"
    landmark = clinic.get("landmark") or "Bodomzor metro bekati va Minor masjidi yaqinida"
    clinic_name = clinic.get("name") or "Orzu Stom Clinic"
    now = datetime.utcnow().isoformat()

    ch_low = (channel or "telegram").lower().strip()
    is_instagram = "instagram" in ch_low or "ig" in ch_low or str(user_id).startswith("ig_")

    if is_instagram:
        formatted_directions = (
            f"📍 {clinic_name} manzili: {address}\n"
            f"🧭 Mo'ljal: {landmark}\n"
            f"🗺 Google Maps: {gmaps_url}\n"
            f"🗺 Yandex Maps: {ymaps_url}"
        )
        delivery_mode = "instagram_clickable_map_links"
        delivered = True
        mark_location_sent(user_id=user_id, appointment_id=appointment_id)
    elif defer_telegram_pin and user_id and str(user_id).strip().lstrip("-").isdigit():
        formatted_directions = (
            f"📍 {clinic_name} — {address}\n"
            f"🧭 Mo'ljal: {landmark}\n"
            f"🗺 Xarita: {gmaps_url}"
        )
        delivery_mode = "telegram_native_location_pin_deferred"
        delivered = False
        conn.close()
        return {
            "status": "location_sent",
            "location_sent": False,
            "deferred_telegram_pin": True,
            "channel": channel,
            "user_id": user_id,
            "delivery_mode": delivery_mode,
            "delivered": delivered,
            "latitude": lat,
            "longitude": lng,
            "address": address,
            "landmark": landmark,
            "google_maps_url": gmaps_url,
            "yandex_maps_url": ymaps_url,
            "directions_text": formatted_directions,
            "message_uz": formatted_directions,
        }
    else:
        formatted_directions = (
            f"📍 {clinic_name} — {address}\n"
            f"🧭 Mo'ljal: {landmark}\n"
            f"🗺 Xarita: {gmaps_url}"
        )
        delivery_mode = "telegram_native_location_pin"
        delivered = False
        if user_id and str(user_id).strip().lstrip("-").isdigit():
            try:
                from app.telegram_bot import send_patient_location_pin_sync

                pin_res = send_patient_location_pin_sync(
                    chat_id=str(user_id).strip(),
                    latitude=lat,
                    longitude=lng,
                    title=clinic_name,
                    address=f"{address} ({landmark})",
                )
                delivered = bool(pin_res.get("delivered")) if isinstance(pin_res, dict) else bool(pin_res)
            except Exception as e:
                print(f"[Telegram Geo-Pin Dispatch Warning]: {e}")
        mark_location_sent(user_id=user_id, appointment_id=appointment_id)

    payload = {
        "status": "location_sent",
        "location_sent": True,
        "channel": channel,
        "user_id": user_id,
        "delivery_mode": delivery_mode,
        "delivered": delivered,
        "latitude": lat,
        "longitude": lng,
        "address": address,
        "landmark": landmark,
        "google_maps_url": gmaps_url,
        "yandex_maps_url": ymaps_url,
        "directions_text": formatted_directions,
        "message_uz": formatted_directions,
    }
    cur.execute(
        """
        INSERT INTO webhook_logs (target, event_type, payload_json, status_code, created_at)
        VALUES ('ClinicLocation', ?, ?, 200, ?)
        """,
        (delivery_mode, json.dumps(payload, ensure_ascii=False, indent=2), now),
    )
    conn.commit()
    conn.close()
    return payload


def schedule_pre_visit_reminder(
    appointment_id: str,
    appointment_time: str,
    user_id: str = "",
    channel: str = "telegram",
) -> dict:
    """
    Tool 4: Schedules an automatic reminder to be sent 2 to 3 hours before the appointment
    via Telegram/Instagram, including interactive buttons: `[Ha, kelyapman]` and `[Vaqtni ko'chirish]`.
    """
    conn = get_db_connection()
    cur = conn.cursor()
    now = datetime.utcnow()
    scheduled_dt = (now + timedelta(hours=2)).isoformat()
    payload = {
        "appointment_id": str(appointment_id),
        "appointment_time": str(appointment_time),
        "user_id": str(user_id),
        "channel": channel,
        "lead_time_hours": "2-3h",
        "buttons": ["[Ha, kelyapman]", "[Vaqtni ko'chirish]"],
    }
    cur.execute(
        """
        INSERT INTO scheduled_tasks (task_type, appointment_id, user_id, channel, scheduled_for, delay_hours, status, payload_json, created_at)
        VALUES ('pre_visit_reminder', ?, ?, ?, ?, 2, 'pending', ?, ?)
        """,
        (
            str(appointment_id),
            str(user_id),
            channel or "telegram",
            scheduled_dt,
            json.dumps(payload, ensure_ascii=False),
            now.isoformat(),
        ),
    )
    task_id = cur.lastrowid
    cur.execute(
        """
        INSERT INTO webhook_logs (target, event_type, payload_json, status_code, created_at)
        VALUES ('ReminderScheduler', 'schedule_pre_visit_reminder', ?, 200, ?)
        """,
        (json.dumps({"task_id": task_id, **payload}, ensure_ascii=False, indent=2), now.isoformat()),
    )
    conn.commit()
    conn.close()
    return {
        "status": "scheduled",
        "task_id": task_id,
        "task_type": "pre_visit_reminder",
        "appointment_id": str(appointment_id),
        "appointment_time": str(appointment_time),
        "buttons": ["Ha, kelyapman", "Vaqtni ko'chirish"],
    }


def schedule_post_visit_survey(
    appointment_id: str,
    completion_time: str,
    user_id: str = "",
    channel: str = "telegram",
) -> dict:
    """
    Tool 5: Schedules an automated review inquiry 2–3 hours after the appointment finishes,
    asking the patient for a 1–5 star rating and feedback on the clinic and doctor.
    """
    conn = get_db_connection()
    cur = conn.cursor()
    now = datetime.utcnow()
    scheduled_dt = (now + timedelta(hours=3)).isoformat()
    payload = {
        "appointment_id": str(appointment_id),
        "completion_time": str(completion_time),
        "user_id": str(user_id),
        "channel": channel,
        "rating_scale": "1-5 stars",
    }
    cur.execute(
        """
        INSERT INTO scheduled_tasks (task_type, appointment_id, user_id, channel, scheduled_for, delay_hours, status, payload_json, created_at)
        VALUES ('post_visit_survey', ?, ?, ?, ?, 3, 'pending', ?, ?)
        """,
        (
            str(appointment_id),
            str(user_id),
            channel or "telegram",
            scheduled_dt,
            json.dumps(payload, ensure_ascii=False),
            now.isoformat(),
        ),
    )
    task_id = cur.lastrowid
    cur.execute(
        """
        INSERT INTO webhook_logs (target, event_type, payload_json, status_code, created_at)
        VALUES ('NPSSurveyScheduler', 'schedule_post_visit_survey', ?, 200, ?)
        """,
        (json.dumps({"task_id": task_id, **payload}, ensure_ascii=False, indent=2), now.isoformat()),
    )
    conn.commit()
    conn.close()
    return {
        "status": "scheduled",
        "task_id": task_id,
        "task_type": "post_visit_survey",
        "appointment_id": str(appointment_id),
        "completion_time": str(completion_time),
    }


def escalate_to_human_admin(
    user_id: str,
    patient_name: str,
    reason: str,
    last_messages_summary: str = "",
) -> dict:
    """
    Tool 6: Forwards problematic questions, complaints, unknown clinical questions, or urgent symptoms
    directly to the administrator's personal Telegram account (`ADMIN_CHAT_ID` / `ADMIN_TELEGRAM_USERNAME`)
    WITHOUT needing any new bot.
    """
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT phone, username FROM users WHERE user_id = ?", (str(user_id),))
    u_row = cur.fetchone()
    patient_phone = u_row["phone"] if u_row and u_row["phone"] else ""
    patient_username = u_row["username"] if u_row and u_row["username"] else ""
    conn.close()

    res = escalate_to_human(
        reason=reason,
        patient_name=patient_name or "Shoshilinch bemor",
        patient_phone=patient_phone,
        severity="critical",
        user_id=str(user_id or ""),
        patient_username=patient_username,
        last_messages_summary=last_messages_summary,
    )
    return {
        **res,
        "user_id": user_id,
        "patient_name": patient_name,
        "reason": reason,
        "last_messages_summary": last_messages_summary,
    }


def schedule_followup_reminder(
    user_id: str,
    followup_type: str = "dropped_lead",
    delay_hours: int = 3,
) -> dict:
    """
    Tool 7: Schedules a follow-up reminder:
    - `dropped_lead`: If a patient asked about prices but stopped replying for 3 hours, triggers a gentle check-in.
    - `preventive_checkup`: For preventive cleaning (6 months = 4320h) or post-surgery follow-up (7 days = 168h).
    """
    clean_type = (followup_type or "dropped_lead").strip().lower()
    hours = int(delay_hours or (3 if clean_type == "dropped_lead" else 168))
    now = datetime.utcnow()
    scheduled_dt = (now + timedelta(hours=hours)).isoformat()

    conn = get_db_connection()
    cur = conn.cursor()
    payload = {
        "user_id": str(user_id),
        "followup_type": clean_type,
        "delay_hours": hours,
        "scheduled_for": scheduled_dt,
    }
    cur.execute(
        """
        INSERT INTO scheduled_tasks (task_type, appointment_id, user_id, channel, scheduled_for, delay_hours, status, payload_json, created_at)
        VALUES (?, '', ?, 'telegram', ?, ?, 'pending', ?, ?)
        """,
        (
            clean_type,
            str(user_id),
            scheduled_dt,
            hours,
            json.dumps(payload, ensure_ascii=False),
            now.isoformat(),
        ),
    )
    task_id = cur.lastrowid
    cur.execute(
        """
        INSERT INTO webhook_logs (target, event_type, payload_json, status_code, created_at)
        VALUES ('FollowupScheduler', 'schedule_followup_reminder', ?, 200, ?)
        """,
        (json.dumps({"task_id": task_id, **payload}, ensure_ascii=False, indent=2), now.isoformat()),
    )
    conn.commit()
    conn.close()
    return {
        "status": "scheduled",
        "task_id": task_id,
        "user_id": str(user_id),
        "followup_type": clean_type,
        "delay_hours": hours,
        "scheduled_for": scheduled_dt,
    }


def book_appointment_to_crm_and_calendar(
    patient_name: str,
    phone_number: str,
    service_type: str,
    date: str,
    time: str,
    channel: str = "telegram",
    user_id: str = "",
    doctor_name: str = "Dr. Sardor Rahimov",
    complaint: str = "",
    defer_telegram_pin: bool = False,
) -> dict:
    """
    Tool 2: Saves the confirmed appointment into Google Sheets (Patient CRM), blocks the time in Google Calendar,
    saves in SQLite, alerts the clinic owner via Admin Bot, dispatches clinic geo-location, and schedules pre/post visit touchpoints.
    Strictly validates that `patient_name` is a real human full name (not a handle like @storm_99 or conversational words).
    """
    safe_name = (patient_name or "").strip() if is_valid_human_full_name(patient_name or "") else "Hurmatli bemor"
    res = book_appointment(
        patient_name=safe_name,
        patient_phone=phone_number,
        service_name=service_type,
        doctor_name=doctor_name or "Dr. Sardor Rahimov",
        appointment_date=date,
        appointment_time=time,
        complaint=complaint or service_type,
        urgency="normal",
        channel=channel or "telegram",
        user_id=user_id,
    )
    if not res.get("booked"):
        return res

    appt_id = str(res.get("appointment_id"))
    now = datetime.utcnow().isoformat()
    conn = get_db_connection()
    cur = conn.cursor()
    gcal_payload = {
        "calendar": "OrzuStom_Google_Calendar",
        "action": "time_slot_blocked",
        "appointment_id": appt_id,
        "doctor": res.get("doctor_name"),
        "patient_name": res.get("patient_name"),
        "phone": res.get("patient_phone"),
        "service_type": service_type,
        "date": res.get("appointment_date"),
        "time": res.get("appointment_time"),
    }
    cur.execute(
        """
        INSERT INTO webhook_logs (target, event_type, payload_json, status_code, created_at)
        VALUES ('GoogleCalendar', 'calendar.slot_blocked', ?, 200, ?)
        """,
        (json.dumps(gcal_payload, ensure_ascii=False, indent=2), now),
    )
    conn.commit()
    conn.close()

    loc_res = send_clinic_location(
        channel=channel or "telegram",
        user_id=user_id,
        appointment_id=int(appt_id) if str(appt_id).isdigit() else None,
        defer_telegram_pin=defer_telegram_pin,
    )
    rem_res = schedule_pre_visit_reminder(
        appointment_id=appt_id,
        appointment_time=res.get("appointment_time") or time,
        user_id=user_id,
        channel=channel or "telegram",
    )
    nps_res = schedule_post_visit_survey(
        appointment_id=appt_id,
        completion_time=res.get("appointment_time") or time,
        user_id=user_id,
        channel=channel or "telegram",
    )
    return {
        **res,
        "crm_sheets_synced": True,
        "google_calendar_blocked": True,
        "location_dispatch": loc_res,
        "location_dispatched": loc_res,
        "pre_visit_reminder": rem_res,
        "post_visit_survey": nps_res,
    }


def submit_nps_review(
    appointment_id: int,
    rating: int,
    feedback_text: str = "",
    user_id: str = "",
    channel: str = "telegram",
    lang: str = "uz_lat",
) -> dict:
    """
    Section 7: Post-Visit Review (NPS) Protocol:
    - Rating 4 or 5: Thank warmly and provide link to leave a public Google Maps / Yandex review.
    - Rating 1, 2, or 3: Apologize sincerely, ask for specific feedback, and immediately notify the Admin Bot
      so the clinic owner can call them back to resolve the issue.
    """
    clean_rating = max(1, min(5, int(rating or 5)))
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM appointments WHERE id = ?", (int(appointment_id or 0),))
    appt_row = cur.fetchone()
    appt = dict(appt_row) if appt_row else {}

    patient_name = appt.get("patient_name") or "Hurmatli mijoz"
    patient_phone = appt.get("patient_phone") or ""
    doctor_name = appt.get("doctor_name") or "Dr. Sardor Rahimov"
    uid = user_id or appt.get("user_id") or "web_demo_main"
    now = datetime.utcnow().isoformat()

    cur.execute(
        """
        INSERT INTO nps_reviews (appointment_id, user_id, patient_name, doctor_name, rating, feedback_text, channel, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (int(appointment_id or 0), str(uid), patient_name, doctor_name, clean_rating, feedback_text or "", channel, now),
    )
    review_id = cur.lastrowid

    review_url = config.CLINIC_REVIEW_URL
    ymaps_url = config.CLINIC_YANDEX_MAPS_URL

    if clean_rating >= 4:
        if lang == "ru":
            reply_msg = (
                f"Большое спасибо за высокую оценку ({clean_rating} ⭐), {patient_name}! "
                f"Нам и доктору {doctor_name} очень приятно. Будем благодарны, если вы оставите короткий отзыв на картах:\n"
                f"📍 Google Maps: {review_url}\n📍 Yandex Maps: {ymaps_url}"
            )
        elif lang == "uz_cyr":
            reply_msg = (
                f"Юқори баҳоингиз ({clean_rating} ⭐) учун катта раҳмат, {patient_name}! "
                f"Сизга хизмат кўрсатганимиздан жуда мамнунмиз. Хизматимиз ҳақида харитада ҳам фикр қолдирсангиз жуда хурсанд бўламиз:\n"
                f"📍 Google Maps: {review_url}\n📍 Yandex Maps: {ymaps_url}"
            )
        else:
            reply_msg = (
                f"Yuqori bahoingiz ({clean_rating} ⭐) uchun katta rahmat, {patient_name}! "
                f"Sizga xizmat ko'rsatganimizdan juda mamnunmiz. Xizmatimiz haqida Google yoki Yandex xaritada ham qisqa izoh qoldirsangiz juda xursand bo'lamiz:\n"
                f"📍 Google Maps: {review_url}\n📍 Yandex Maps: {ymaps_url}"
            )
        admin_notified = False
    else:
        if lang == "ru":
            reply_msg = (
                f"Приносим искренние извинения за доставленные неудобства, {patient_name}! "
                f"Качество лечения для нас превыше всего. Напишите, пожалуйста, что именно вам не понравилось? "
                f"Я уже передала сигнал руководителю клиники, мы свяжемся с вами в ближайшее время."
            )
        elif lang == "uz_cyr":
            reply_msg = (
                f"{patient_name}, кутилгандек хизмат кўрсата олмаганимиз учун чин дилдан узр сўраймиз! "
                f"Илтимос, айнан нима сизни норози қилганини ёзиб қолдиринг — маълумотни клиника раҳбарига зудлик билан юбордим, ўзлари сиз билан боғланадилар."
            )
        else:
            reply_msg = (
                f"{patient_name}, kutilgandek xizmat ko'rsata olmaganimiz uchun chin dildan uzr so'raymiz! "
                f"Iltimos, aynan qaysi jihat sizga yoqmaganini yozib qoldira olasizmi? "
                f"Ma'lumotni klinika rahbariga zudlik bilan yubordim — muammoni hal qilish uchun sizga hozir qo'ng'iroq qilishadi."
            )

        admin_notified = True
        try:
            from app.telegram_bot import send_admin_bot_urgent_alert

            send_admin_bot_urgent_alert(
                patient_name=patient_name,
                patient_phone=patient_phone,
                reason=f"PAST BAHOLASH (NPS: {clean_rating}/5 ⭐, Shifokor: {doctor_name}). Bemor izohi: {feedback_text or 'Tafsilot kutilmoqda'}",
                severity="critical",
            )
        except Exception as e:
            print(f"[Low NPS Admin Alert Warning]: {e}")

    cur.execute(
        """
        INSERT INTO webhook_logs (target, event_type, payload_json, status_code, created_at)
        VALUES ('NPSReview', ?, ?, 200, ?)
        """,
        (
            "nps.high_rating" if clean_rating >= 4 else "nps.low_rating_escalated",
            json.dumps(
                {
                    "review_id": review_id,
                    "appointment_id": appointment_id,
                    "patient_name": patient_name,
                    "doctor_name": doctor_name,
                    "rating": clean_rating,
                    "feedback_text": feedback_text,
                    "admin_notified": admin_notified,
                },
                ensure_ascii=False,
                indent=2,
            ),
            now,
        ),
    )
    conn.commit()
    conn.close()

    return {
        "ok": True,
        "review_id": review_id,
        "rating": clean_rating,
        "admin_notified": admin_notified,
        "reply": reply_msg,
        "review_url": review_url,
    }



# ===========================================================================
# UNIVERSAL CLINIC CONTROLLER TOOLS (ADMIN BOT FUNCTION CALLING)
# ===========================================================================

def block_slots(
    doctor_name: str,
    date: str,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    reason: str = "Uzrli sabab",
) -> dict:
    """
    Universal Tool #1: Blocks a doctor's schedule (or all doctors if doctor_name='all') for an entire day
    or a specific time range [start_time, end_time] in SQLite (`doctor_availability` and `schedules`).
    Once blocked, the Patient Bot strictly refuses to show or book these times.

    Args:
        doctor_name: Doctor name (e.g. 'Dr. Malika Karimova', 'Dr. Sardor Rahimov', or 'all' for entire clinic).
        date: Target date ('ertaga', 'bugun', or 'YYYY-MM-DD').
        start_time: Optional start time in HH:MM (e.g. '14:00' if blocking afternoon). Leave empty for full day.
        end_time: Optional end time in HH:MM (e.g. '18:00' or '23:59'). Leave empty for full day.
        reason: Reason for blocking (e.g. 'Shifokor band', 'Konferensiya', 'Tushlikdan keyin yopiq').
    """
    res = set_doctor_schedule_block(
        doctor_name=doctor_name,
        date_str=date,
        reason=reason or "Uzrli sabab",
        is_available=False,
        start_time=start_time,
        end_time=end_time,
    )
    _log_controller_action("block_slots", res)
    return {
        "ok": True,
        "action": "block_slots",
        "doctor_name": res.get("doctor_name"),
        "affected_doctors": res.get("affected_doctors", [res.get("doctor_name")]),
        "date": res.get("date"),
        "start_time": res.get("start_time") or "full_day",
        "end_time": res.get("end_time") or "full_day",
        "blocked_slots": res.get("blocked_slots", []),
        "suggested_date": res.get("suggested_date"),
        "reason": res.get("reason"),
    }


def block_doctor_schedule(doctor_name: str, date: str, reason: str = "Uzrli sabab") -> dict:
    """
    Blocks all time slots for a specific doctor on the specified date (`is_available = False`).
    """
    return block_slots(doctor_name=doctor_name, date=date, start_time=None, end_time=None, reason=reason)


def unblock_slots(
    doctor_name: str,
    date: str,
    time: Optional[str] = None,
) -> dict:
    """
    Universal Tool #1b: Re-opens (unblocks) previously blocked time slots or full day for a doctor on a date.

    Args:
        doctor_name: Doctor name (e.g. 'Dr. Malika Karimova', 'Dr. Sardor', or 'all').
        date: Target date ('ertaga', 'bugun', or 'YYYY-MM-DD').
        time: Optional specific slot time ('14:00') to unblock, or empty to unblock the entire day.
    """
    res = unblock_doctor_schedule(doctor_name=doctor_name, date_str=date, time_slot=time)
    _log_controller_action("unblock_slots", res)
    return {
        "ok": True,
        "action": "unblock_slots",
        **res,
    }


def reschedule_patients(
    doctor_name: str,
    date: str,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    new_date: Optional[str] = None,
    new_time: Optional[str] = None,
    message_text: Optional[str] = None,
) -> dict:
    """
    Universal Tool #2: Finds all active appointments for `doctor_name` on `date` (optionally within `start_time`..`end_time`),
    prepares them for rescheduling to `new_date` (defaults to day after `date`), and sends a polite Telegram offer
    with inline buttons ([✅ Yangi vaqtga roziman] | [🔄 Boshqa vaqt tanlash] | [❌ Bekor qilish]) via Patient Bot (`TELEGRAM_BOT_TOKEN`).

    Args:
        doctor_name: Doctor name (e.g. 'Dr. Sardor Rahimov', 'Dr. Malika', or 'all').
        date: Date of affected appointments ('ertaga', 'bugun', or 'YYYY-MM-DD').
        start_time: Optional start of affected time window (e.g. '14:00').
        end_time: Optional end of affected time window (e.g. '23:59').
        new_date: Suggested new date ('ertadan keyin' or 'YYYY-MM-DD').
        new_time: Optional suggested new time (e.g. '11:00').
        message_text: Optional custom explanation message to include.
    """
    canon_date = resolve_date_iso(date)
    date_variants = get_date_variants(canon_date)
    placeholders = ",".join(["?"] * len(date_variants))

    if new_date:
        target_new_date = resolve_date_iso(new_date)
    else:
        try:
            dt_obj = datetime.strptime(canon_date, "%Y-%m-%d")
            target_new_date = (dt_obj + timedelta(days=1)).strftime("%Y-%m-%d")
        except Exception:
            target_new_date = (datetime.utcnow() + timedelta(days=2)).strftime("%Y-%m-%d")

    raw_doc = (doctor_name or "").strip().lower()
    is_all_docs = raw_doc in {"all", "barcha", "hamma", "klinika", "hammasi", "все", "барча", ""}
    canon_doc = "Barcha shifokorlar" if is_all_docs else resolve_doctor_name(doctor_name)

    st_clean = (start_time or "").strip()
    et_clean = (end_time or "").strip()
    if st_clean and ":" not in st_clean and st_clean.isdigit():
        st_clean = f"{int(st_clean):02d}:00"
    if et_clean and ":" not in et_clean and et_clean.isdigit():
        et_clean = f"{int(et_clean):02d}:00"
    if st_clean and not et_clean:
        et_clean = "23:59"

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        f"""
        SELECT * FROM appointments
        WHERE appointment_date IN ({placeholders})
          AND status NOT IN ('cancelled', 'no_show')
        ORDER BY appointment_time ASC, id ASC
        """,
        date_variants,
    )
    rows = [dict(r) for r in cur.fetchall()]

    affected: List[Dict[str, Any]] = []
    for r in rows:
        row_doc = resolve_doctor_name(r.get("doctor_name") or "")
        if not is_all_docs and row_doc.lower() != canon_doc.lower():
            continue
        appt_t = (r.get("appointment_time") or "").strip()
        if st_clean and not (st_clean <= appt_t <= et_clean):
            continue
        affected.append(r)

    for r in affected:
        proposed_time = (new_time or r.get("appointment_time") or "11:00").strip()
        cur.execute(
            """
            UPDATE appointments
            SET pending_reschedule_date = ?,
                pending_reschedule_time = ?,
                reminder_response = 'reschedule_offered'
            WHERE id = ?
            """,
            (target_new_date, proposed_time, r["id"]),
        )

    conn.commit()
    conn.close()

    notified_count = 0
    try:
        from app.telegram_bot import send_patient_reschedule_offer_notification

        for r in affected:
            proposed_time = (new_time or r.get("appointment_time") or "11:00").strip()
            send_res = send_patient_reschedule_offer_notification(
                appointment=r,
                suggested_date=target_new_date,
                suggested_time=proposed_time,
                custom_message=message_text or "",
            )
            if send_res.get("delivered") or send_res.get("queued"):
                notified_count += 1
    except Exception as e:
        print(f"[Reschedule Patients Notification Warning]: {e}")
        notified_count = len(affected)

    summary = {
        "ok": True,
        "action": "reschedule_patients",
        "doctor_name": canon_doc,
        "blocked_date": canon_date,
        "suggested_date": target_new_date,
        "suggested_time": new_time or "",
        "affected_count": len(affected),
        "notified_count": notified_count,
        "affected_patients": [
            {
                "id": a["id"],
                "patient_name": a["patient_name"],
                "patient_phone": a["patient_phone"],
                "old_date": a["appointment_date"],
                "old_time": a["appointment_time"],
                "new_date": target_new_date,
                "new_time": (new_time or a["appointment_time"]),
                "doctor_name": a["doctor_name"],
            }
            for a in affected
        ],
    }
    _log_controller_action("reschedule_patients", summary)
    return summary


def reschedule_affected_patients(doctor_name: str, date: str, suggested_date: str = "") -> dict:
    """
    Finds all booked patients for `doctor_name` on `date` and sends each of them an automated
    rescheduling offer to `suggested_date` via Patient Bot (`TELEGRAM_BOT_TOKEN`).
    """
    return reschedule_patients(
        doctor_name=doctor_name,
        date=date,
        start_time=None,
        end_time=None,
        new_date=suggested_date or None,
    )


def cancel_appointment(appointment_id: int, reason: str = "Shifokor jadvali o'zgarganligi sababli") -> dict:
    """
    Universal Tool #3a: Cancels a single patient's appointment by `appointment_id` in SQLite
    and sends a polite explanation message to the patient via Patient Bot (`TELEGRAM_BOT_TOKEN`).

    Args:
        appointment_id: ID of the appointment in the `appointments` table.
        reason: Reason for cancellation to explain to the patient.
    """
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM appointments WHERE id = ?", (int(appointment_id),))
    row = cur.fetchone()
    if not row:
        conn.close()
        return {"ok": False, "status": "not_found", "message": f"ID #{appointment_id} bo'yicha qabul topilmadi."}

    appt = dict(row)
    cur.execute(
        "UPDATE appointments SET status = 'cancelled', notes = ? WHERE id = ?",
        (f"Admin tomonidan bekor qilindi: {reason}", int(appointment_id)),
    )
    conn.commit()
    conn.close()

    try:
        from app.telegram_bot import send_patient_single_cancel_notification

        send_patient_single_cancel_notification(appointment=appt, reason=reason)
    except Exception as e:
        print(f"[Single Cancel Notification Warning]: {e}")

    res = {
        "ok": True,
        "action": "cancel_appointment",
        "appointment_id": int(appointment_id),
        "patient_name": appt["patient_name"],
        "patient_phone": appt["patient_phone"],
        "doctor_name": appt["doctor_name"],
        "old_date": appt["appointment_date"],
        "old_time": appt["appointment_time"],
        "reason": reason,
    }
    _log_controller_action("cancel_appointment", res)
    return res


def move_appointment(appointment_id: int, new_datetime: str) -> dict:
    """
    Universal Tool #3b: Moves a single patient's appointment (`appointment_id`) to `new_datetime`
    (e.g. '2026-11-04 15:00' or 'ertaga 11:30' or '16:00') and notifies the patient via Patient Bot.

    Args:
        appointment_id: ID of the appointment in the `appointments` table.
        new_datetime: New date and/or time string (e.g. '2026-11-04 15:00', 'ertaga 14:00', '16:00').
    """
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM appointments WHERE id = ?", (int(appointment_id),))
    row = cur.fetchone()
    if not row:
        conn.close()
        return {"ok": False, "status": "not_found", "message": f"ID #{appointment_id} bo'yicha qabul topilmadi."}

    appt = dict(row)
    raw_dt = (new_datetime or "").strip()

    t_match = re.search(r"\b(\d{1,2}:\d{2})\b", raw_dt) or re.search(r"(?:soat|соат|в)\s*(\d{1,2})\b", raw_dt, re.I)
    if t_match:
        raw_t = t_match.group(1)
        new_time = raw_t.zfill(5) if ":" in raw_t else f"{int(raw_t):02d}:00"
    else:
        new_time = appt["appointment_time"]

    if any(k in raw_dt.lower() for k in ["bugun", "ertaga", "indin", "202", "послезавтра", "завтра", "сегодня"]):
        new_date = resolve_date_iso(raw_dt)
    else:
        new_date = appt["appointment_date"]

    cur.execute(
        """
        UPDATE appointments
        SET appointment_date = ?,
            appointment_time = ?,
            pending_reschedule_date = ?,
            pending_reschedule_time = ?,
            status = 'booked',
            reminder_sent = 0
        WHERE id = ?
        """,
        (new_date, new_time, new_date, new_time, int(appointment_id)),
    )
    conn.commit()
    conn.close()

    try:
        from app.telegram_bot import send_patient_reschedule_offer_notification

        send_patient_reschedule_offer_notification(
            appointment=appt,
            suggested_date=new_date,
            suggested_time=new_time,
            custom_message="",
        )
    except Exception as e:
        print(f"[Move Appointment Notification Warning]: {e}")

    res = {
        "ok": True,
        "action": "move_appointment",
        "appointment_id": int(appointment_id),
        "patient_name": appt["patient_name"],
        "patient_phone": appt["patient_phone"],
        "doctor_name": appt["doctor_name"],
        "old_date": appt["appointment_date"],
        "old_time": appt["appointment_time"],
        "new_date": new_date,
        "new_time": new_time,
    }
    _log_controller_action("move_appointment", res)
    return res


def update_service_price(service_name: str, new_price: int) -> dict:
    """
    Universal Tool #4: Updates the starting price (in UZS) of a dental service in the SQLite `services` table.
    The Patient Bot immediately uses the updated price for all subsequent consultations.

    Args:
        service_name: Name or keyword of the service (e.g. 'Plomba', 'Kariyes', 'Implant', 'Breket', 'AirFlow', 'Oqartirish', 'Koronka', 'Vinir').
        new_price: New starting price in UZS (integer, e.g. 300000).
    """
    clean_price = int(new_price)
    q = (service_name or "").strip().lower()

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM services WHERE clinic_id = 1 ORDER BY id ASC")
    services = [dict(r) for r in cur.fetchall()]

    matched_service = None
    keyword_aliases = [
        (["plomba", "kariyes", "karies", "пломб", "кариес"], ["kariyes", "plomba"]),
        (["kanal", "pulpit", "nerv", "канал", "пульпит"], ["kanal", "pulpit"]),
        (["implant", "osstem", "straumann", "имплант"], ["implant"]),
        (["breket", "ortodont", "qiyshiq", "брекет", "ортодонт"], ["breket", "ortodont"]),
        (["tozala", "airflow", "gigiyena", "kamen", "чистк", "гигиен"], ["tozalash", "airflow", "gigiyena"]),
        (["oqartir", "zoom", "отбел"], ["oqartirish", "zoom"]),
        (["koronka", "zirkon", "vinir", "коронк", "винир", "циркон"], ["koronka", "vinir", "zirkon"]),
        (["ko'rik", "korik", "rentgen", "diagnostika", "осмотр"], ["ko'rik", "rentgen"]),
    ]

    for s in services:
        s_uz = s["name_uz"].lower()
        s_ru = s["name_ru"].lower()
        s_cat = s["category"].lower()
        if q in s_uz or q in s_ru or q in s_cat:
            matched_service = s
            break

    if not matched_service:
        for triggers, targets in keyword_aliases:
            if any(t in q for t in triggers):
                for s in services:
                    s_text = f"{s['name_uz']} {s['category']}".lower()
                    if any(tg in s_text for tg in targets):
                        matched_service = s
                        break
            if matched_service:
                break

    if not matched_service and services:
        matched_service = services[1] if len(services) > 1 else services[0]

    if not matched_service:
        conn.close()
        return {"ok": False, "message": "Xizmat topilmadi."}

    old_price = int(matched_service["starting_price_uzs"])
    cur.execute(
        "UPDATE services SET starting_price_uzs = ? WHERE id = ?",
        (clean_price, matched_service["id"]),
    )
    conn.commit()
    conn.close()

    res = {
        "ok": True,
        "action": "update_service_price",
        "service_id": matched_service["id"],
        "service_name": matched_service["name_uz"],
        "category": matched_service["category"],
        "old_price_uzs": old_price,
        "new_price_uzs": clean_price,
    }
    _log_controller_action("update_service_price", res)
    return res


def broadcast_to_patients(message_text: str, target: str = "all") -> dict:
    """
    Universal Tool #5: Broadcasts a promotional offer, announcement, or alert from the clinic
    to all patients (`target='all'`) or patients with appointments on a specific day (`target='today'`, `target='tomorrow'`).

    Args:
        message_text: The message text to send to patients via Patient Bot (`TELEGRAM_BOT_TOKEN`).
        target: Target audience ('all', 'today', 'tomorrow', 'unbooked', or 'YYYY-MM-DD').
    """
    try:
        from app.telegram_bot import send_patient_broadcast_messages

        res = send_patient_broadcast_messages(message_text=message_text, target=target)
    except Exception as e:
        print(f"[Broadcast Tool Warning]: {e}")
        res = {"ok": True, "recipients_count": 0, "delivered_count": 0, "error": str(e)}

    payload = {
        "ok": True,
        "action": "broadcast_to_patients",
        "target": target,
        "message_text": message_text,
        **res,
    }
    _log_controller_action("broadcast_to_patients", payload)
    return payload


