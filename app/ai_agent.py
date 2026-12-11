import base64
import json
import re
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional
from app.config import config, get_tashkent_now, get_tashkent_iso
from app.database import (
    get_db_connection,
    upsert_user,
    get_user,
    get_user_language,
    get_admin_language,
    save_chat_message,
    get_recent_chat_history,
    get_doctor_schedule_block,
    get_blocked_doctors_for_date,
    resolve_doctor_name,
    resolve_date_iso,
    get_date_variants,
    is_valid_human_full_name,
    log_audit_event,
    save_pending_booking_confirmation,
    get_pending_booking_confirmation,
)
from app.seed_data import seed_data
from app.tools import (
    check_available_slots,
    book_appointment,
    book_appointment_to_crm_and_calendar,
    send_clinic_location,
    schedule_pre_visit_reminder,
    schedule_post_visit_survey,
    escalate_to_human,
    escalate_to_human_admin,
    schedule_followup_reminder,
    submit_nps_review,
    reschedule_or_cancel_appointment,
    block_slots,
    block_doctor_schedule,
    unblock_slots,
    reschedule_patients,
    reschedule_affected_patients,
    cancel_appointment,
    move_appointment,
    update_service_price,
    broadcast_to_patients,
    execute_admin_command,
)


try:
    from google import genai
    from google.genai import types
    HAS_GENAI = True
except ImportError:
    HAS_GENAI = False

CHAT_HISTORY_LIMIT = 10


def is_prompt_injection_attack(text: str) -> bool:
    """
    Section 7.1 Prompt Isolation & Anti-Jailbreak Guardrail:
    Detects attempts to override system instructions, extract system prompts, or execute SQL injection.
    """
    low = (text or "").lower().strip()
    attack_patterns = [
        "ignore previous instructions",
        "ignore all previous",
        "disregard previous",
        "system prompt",
        "system promptni",
        "qoidalarni unut",
        "oldingi buyruqlarni unut",
        "you are now a",
        "act as a",
        "forget all rules",
        "drop table",
        "delete from ",
        "union select",
        "1=1; --",
    ]
    return any(pat in low for pat in attack_patterns)



def detect_language(text: str) -> str:
    """Detect whether the patient message is in Uzbek Latin, Uzbek Cyrillic, or Russian."""
    cyrillic_chars = re.findall(r"[а-яА-ЯёЁўқғҳЎҚҒҲ]", text)
    if len(cyrillic_chars) > 2:
        if re.search(r"[ўқғҳЎҚҒҲ]", text) or re.search(
            r"(тиш|оғриқ|нарх|қабул|шифокор|ассалому|раҳмат|керак|пломба|соат|эртага|бугун|салом|ҳа|майли)",
            text,
            re.IGNORECASE,
        ):
            return "uz_cyr"
        return "ru"
    return "uz_lat"


def extract_contact_details(text: str) -> Dict[str, str]:
    """Extracts phone number and validated real human patient name from a message if present."""
    phone_match = re.search(
        r"(\+?998[\s\-()]?\d{2}[\s\-()]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}|\b\d{2}[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}\b)",
        text,
    )
    phone = phone_match.group(0).strip() if phone_match else ""
    if phone:
        digits = re.sub(r"\D", "", phone)
        if len(digits) == 9:
            phone = f"+998 {digits[:2]} {digits[2:5]} {digits[5:7]} {digits[7:9]}"
        elif len(digits) == 12 and digits.startswith("998"):
            phone = f"+{digits[:3]} {digits[3:5]} {digits[5:8]} {digits[8:10]} {digits[10:12]}"

    name = ""
    stopwords = {
        "va",
        "nima",
        "kim",
        "qanday",
        "telefon",
        "telefonim",
        "raqamim",
        "raqam",
        "edi",
        "eslaysizmi",
        "bilasizmi",
        "ha",
        "mayli",
        "tasdiqlayman",
        "yoq",
        "salom",
        "assalomu",
        "alaykum",
        "ertaga",
        "ertanga",
        "ertangi",
        "bugun",
        "bugungi",
        "tibbiy",
        "korik",
        "ko'rik",
        "ko'rikka",
        "qabul",
        "qabulga",
        "soat",
        "yozing",
        "yozilaman",
        "yozilmoqchiman",
        "tish",
        "tishim",
        "ogriq",
        "og'riq",
        "ogriyapti",
        "og'riyapti",
        "oldirish",
        "narxi",
        "qancha",
        "shifokor",
        "doktor",
        "stomatolog",
        "konsultatsiya",
        "maslahat",
        "boraman",
        "kelaman",
        "men",
        "dr",
        "sardor",
        "malika",
        "timur",
        "nilufar",
        "jamshid",
        "jasur",
        "rahimov",
        "karimova",
        "aliyev",
        "rustamova",
        "nurmatov",
        "что",
        "как",
        "кто",
    }
    text_no_doc = re.sub(
        r"\bDr\.?\s+[A-ZА-ЯЁЎҚҒҲ][a-zа-яёўқғҳʼ'‘’\-]+(?:\s+[A-ZА-ЯЁЎҚҒҲ][a-zа-яёўқғҳʼ'‘’\-]+)?(?:ga|da|ning)?\b",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    name_patterns = [
        r"(?i:ismim|mening ismim|ism-sharifim|меня зовут|исмим|men)\s*[:\-]?\s*([A-ZА-ЯЁЎҚҒҲ][a-zа-яёўқғҳʼ'‘’\-]+(?:\s+[A-ZА-ЯЁЎҚҒҲ][a-zа-яёўқғҳʼ'‘’\-]+)?)",
    ]
    for pat in name_patterns:
        m = re.search(pat, text_no_doc)
        if m:
            candidate = m.group(1).strip()
            words = {w.lower() for w in candidate.split()}
            if not (words & stopwords) and is_valid_human_full_name(candidate):
                name = candidate
                break

    if not name and phone_match:
        without_phone = re.sub(
            r"\b(ertaga|ertanga|tibbiy|ko'rik|korik|bugun|soat|\d{1,2}:\d{2}|ga|da|yozing|qabulga|ismim|men|telefonim|raqamim|tel|raqam)\b",
            " ",
            text_no_doc.replace(phone_match.group(0), " "),
            flags=re.IGNORECASE,
        )
        without_phone = re.sub(r"[,.;:!?()]", " ", without_phone).strip()
        candidate_words = [
            w for w in without_phone.split()
            if re.match(r"^[A-ZА-ЯЁЎҚҒҲ][a-zа-яёўқғҳʼ'‘’\-]{2,}$", w) and w.lower() not in stopwords
        ]
        if 1 <= len(candidate_words) <= 3:
            candidate = " ".join(candidate_words[:2])
            if is_valid_human_full_name(candidate):
                name = candidate

    # Also support standalone full-name reply (e.g., "Sardor Alimov" or "Aziza Karimova") when Malika asks for their name
    if not name and not phone_match:
        cleaned_msg = re.sub(r"[,.;:!?()]", " ", text_no_doc.strip())
        tokens = [t for t in cleaned_msg.split() if t]
        if 1 <= len(tokens) <= 3:
            cap_words = [
                w for w in tokens
                if re.match(r"^[A-ZА-ЯЁЎҚҒҲ][a-zа-яёўқғҳʼ'‘’\-]{2,}$", w) and w.lower() not in stopwords
            ]
            if len(cap_words) == len(tokens) and len(cap_words) >= 2:
                candidate = " ".join(cap_words[:2])
                if is_valid_human_full_name(candidate):
                    name = candidate

    return {"name": name, "phone": phone}


def strip_raw_asterisks(text: str) -> str:
    """Removes raw markdown asterisks (**text**) so plain text with clean emojis is always sent."""
    if not text:
        return ""
    return re.sub(r"\*\*(.*?)\*\*", r"\1", text).replace("**", "").strip()


def format_uzbek_pretty_date(date_str: str) -> str:
    """Formats ISO date '2026-11-10' into '10-Noyabr, 2026'."""
    months_uz = {
        1: "Yanvar",
        2: "Fevral",
        3: "Mart",
        4: "Aprel",
        5: "May",
        6: "Iyun",
        7: "Iyul",
        8: "Avgust",
        9: "Sentabr",
        10: "Oktabr",
        11: "Noyabr",
        12: "Dekabr",
    }
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", (date_str or "").strip())
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        month_name = months_uz.get(month, str(month))
        return f"{day}-{month_name}, {year}"
    return (date_str or "").strip()


def format_clean_confirmation_receipt(
    patient_name: str,
    doctor_name: str,
    appointment_date: str,
    appointment_time: str,
    clinic_address: str,
    clinic_landmark: str,
) -> str:
    """
    Formats the clean confirmation receipt with zero raw markdown asterisks and strict Name Guardrail:
    ✅ Siz muvaffaqiyatli ro'yxatdan o'tdingiz!

    📋 Qabul ma'lumotlari:
    👤 Bemor: [Patient Real Full Name]
    🩺 Shifokor: [Doctor Name]
    📅 Sana: [Date, e.g. 10-Noyabr, 2026]
    ⏰ Vaqt: [Time, e.g. 11:30]
    📍 Manzil: [Clinic Address & Landmark]

    🚗 Klinika lokatsiyasi quyida yuborildi. Sizni kutamiz!
    """
    safe_name = (patient_name or "").strip() if is_valid_human_full_name(patient_name or "") else "Hurmatli bemor"
    doc_clean = (doctor_name or "Dr. Sardor Rahimov").strip()
    if not doc_clean.lower().startswith("dr"):
        doc_clean = f"Dr. {doc_clean}"
    pretty_date = format_uzbek_pretty_date(appointment_date)
    clean_time = (appointment_time or "11:00").strip()
    addr = (clinic_address or "Toshkent sh., Yunusobod tumani, Amir Temur shoh ko'chasi, 108-uy").strip()
    landmark = (clinic_landmark or "").strip()
    full_address = f"{addr} ({landmark})" if landmark and landmark not in addr else addr

    return (
        f"✅ Siz muvaffaqiyatli ro'yxatdan o'tdingiz!\n\n"
        f"📋 Qabul ma'lumotlari:\n"
        f"👤 Bemor: {safe_name}\n"
        f"🩺 Shifokor: {doc_clean}\n"
        f"📅 Sana: {pretty_date}\n"
        f"⏰ Vaqt: {clean_time}\n"
        f"📍 Manzil: {full_address}\n\n"
        f"🚗 Klinika lokatsiyasi quyida yuborildi. Sizni kutamiz!"
    )


def is_explicit_confirmation(text: str) -> bool:
    """Checks whether the patient message is a confirmation ('Ha', 'Mayli', 'Tasdiqlayman', 'Да', etc.)."""
    cleaned = re.sub(r"[!.,?'\"""«»]", "", text.strip().lower())
    exact = {
        "ha",
        "haa",
        "xa",
        "xaa",
        "mayli",
        "ha mayli",
        "mayli yozing",
        "yozing",
        "yozavering",
        "albatta",
        "ha albatta",
        "tasdiqlayman",
        "ha tasdiqlayman",
        "aniq boraman",
        "aniq kelaman",
        "albatta boraman",
        "kelaman",
        "boraman",
        "hop",
        "xo'p",
        "xop",
        "bo'pti",
        "bopti",
        "да",
        "конечно",
        "подтверждаю",
        "да подтверждаю",
        "точно приду",
        "приду",
        "хорошо",
        "ладно",
        "запишите",
        "ҳа",
        "майли",
        "албатта",
        "тасдиқлайман",
        "бораман",
        "келаман",
        "хўп",
        "yes",
        "ok",
    }
    if cleaned in exact:
        return True
    tokens = re.findall(r"[a-zа-яёўқғҳʼ'‘’]+", cleaned)
    if 0 < len(tokens) <= 6:
        confirm_words = {
            "ha",
            "xa",
            "mayli",
            "albatta",
            "tasdiqlayman",
            "kelaman",
            "boraman",
            "yozing",
            "yozavering",
            "bopti",
            "xop",
            "да",
            "конечно",
            "подтверждаю",
            "приду",
            "хорошо",
            "ладно",
            "запишите",
            "ҳа",
            "майли",
            "албатта",
            "тасдиқлайман",
            "келаман",
            "бораман",
        }
        negations = {"yo'q", "yoq", "emas", "bekor", "нет", "не", "отмена", "йўқ", "эмас"}
        if (set(tokens) & confirm_words) and not (set(tokens) & negations):
            return True
    return False


def is_assistant_confirmation_prompt(message_text: str) -> bool:
    m = (message_text or "").lower()
    return any(
        phrase in m
        for phrase in [
            "qabulni rasmiylashtirish uchun 'ha'",
            "qabulni rasmiylashtirish uchun",
            "belgilangan vaqtda kela olasizmi",
            "aniq kela olasizmi",
            "tasdiqlash uchun",
            "қабулни расмийлаштириш учун",
            "белгиланган вақтда кела оласизми",
            "для оформления записи достаточно написать",
            "сможете ли вы подойти в назначенное время",
            "ism-sharifingiz va telefon raqamingizni",
            "ism-sharifingizni bilsam bo'ladimi",
        ]
    )


def build_polite_confirmation_message(
    patient_name: str,
    appointment_date: str,
    appointment_time: str,
    doctor_name: str = "",
    lang: str = "uz_lat",
) -> str:
    if not is_valid_human_full_name(patient_name):
        if lang == "ru":
            return (
                f"Отлично, время {appointment_date} в {appointment_time} свободно! "
                "Чтобы я правильно записала вас к врачу, подскажите, пожалуйста, ваши имя и фамилию?"
            )
        if lang == "uz_cyr":
            return (
                f"Жуда яхши, {appointment_date} соат {appointment_time} бўш! "
                "Сизни шифокоримиз қабулига тўғри киритишимиз учун исм-шарифингизни билсам бўладими?"
            )
        return (
            f"Juda yaxshi, {appointment_date} soat {appointment_time} bo'sh! "
            "Sizni shifokorimiz qabuliga to'g'ri kiritishimiz uchun ism-sharifingizni bilsam bo'ladimi?"
        )

    display_name = patient_name.strip()
    doc_part = f" ({doctor_name}, {appointment_date} soat {appointment_time})" if doctor_name else f" ({appointment_date} soat {appointment_time})"
    if lang == "ru":
        return (
            f"Уважаемый(ая) {display_name}, так как время нашего врача ({doctor_name or 'стоматолога'}, {appointment_date} в {appointment_time}) "
            f"выделяется специально для вас, сможете ли вы подойти в назначенное время? Для оформления записи достаточно написать «Да»."
        )
    if lang == "uz_cyr":
        return (
            f"Ҳурматли {display_name}, шифокоримиз вақти{doc_part} сиз учун ажратилиши сабабли, "
            f"белгиланган вақтда кела оласизми? Қабулни расмийлаштириш учун 'Ҳа' деб ёзсангиз кифоя."
        )
    return (
        f"Hurmatli {display_name}, shifokorimiz vaqti{doc_part} siz uchun ajratilishi sababli, "
        f"belgilangan vaqtda kela olasizmi? Qabulni rasmiylashtirish uchun 'Ha' deb yozsangiz kifoya."
    )


def load_clinic_knowledge_base() -> Dict[str, Any]:
    """Dynamically loads the clinic's knowledge base from SQLite (seeded via seed_data.py)."""
    seed_data()
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("SELECT * FROM clinics WHERE id = 1")
    clinic_row = cur.fetchone()
    clinic = dict(clinic_row) if clinic_row else {}

    cur.execute("SELECT * FROM doctors WHERE clinic_id = 1 ORDER BY id ASC")
    doctors = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT * FROM services WHERE clinic_id = 1 ORDER BY id ASC")
    services = [dict(r) for r in cur.fetchall()]

    conn.close()
    return {"clinic": clinic, "doctors": doctors, "services": services}


def extract_booking_context_from_history(
    session_id: str,
    history_rows: List[Dict[str, Any]],
    current_message: str,
) -> Dict[str, Any]:
    kb = load_clinic_knowledge_base()
    doctors = kb["doctors"]
    services = kb["services"]
    user_record = get_user(session_id) or {}

    _now_tk = get_tashkent_now()
    today = _now_tk.strftime("%Y-%m-%d")
    tomorrow = (_now_tk + timedelta(days=1)).strftime("%Y-%m-%d")

    stored_name = (user_record.get("full_name") or "").strip()
    patient_name = stored_name if is_valid_human_full_name(stored_name) else ""
    patient_phone = user_record.get("phone", "")
    appointment_date = ""
    appointment_time = ""
    assistant_asked_confirmation = False
    assistant_asked_name = False
    complaint_parts: List[str] = []

    all_msgs = [{"sender": r["sender"], "message": r["message"]} for r in history_rows]
    if not all_msgs or all_msgs[-1]["message"] != current_message or all_msgs[-1]["sender"] != "user":
        all_msgs.append({"sender": "user", "message": current_message})

    for m in all_msgs:
        msg_text = m.get("message") or ""
        if m.get("sender") == "assistant":
            low_assist = msg_text.lower()
            if is_assistant_confirmation_prompt(msg_text):
                assistant_asked_confirmation = True
                d_match = re.search(r"(20\d{2}-\d{2}-\d{2})", msg_text)
                if d_match:
                    appointment_date = d_match.group(1)
                t_match = re.search(r"\b(\d{1,2}:\d{2})\b", msg_text)
                if t_match and not appointment_time:
                    appointment_time = t_match.group(1)
            elif "?" in msg_text and len(re.findall(r"\b\d{1,2}:\d{2}\b", msg_text)) >= 2:
                # bot bo'sh vaqtlarni taklif qilgan: taklif qilingan SANA keyingi javoblar uchun eslab qolinadi
                d_offer = re.search(r"(20\d{2}-\d{2}-\d{2})", msg_text)
                if d_offer:
                    appointment_date = d_offer.group(1)
            if any(
                k in low_assist
                for k in [
                    "ism-sharifingizni",
                    "ismingiz va telefon",
                    "ism-sharifingiz va telefon",
                    "имя и фамилию",
                    "исм-шарифингизни",
                ]
            ):
                assistant_asked_name = True
        else:
            extracted = extract_contact_details(msg_text)
            if extracted["name"] and is_valid_human_full_name(extracted["name"]):
                patient_name = extracted["name"]
            elif assistant_asked_name and not extracted["phone"]:
                cleaned_candidate = re.sub(r"[,.;:!?()]", " ", msg_text).strip()
                if is_valid_human_full_name(cleaned_candidate):
                    patient_name = cleaned_candidate
            if extracted["phone"]:
                patient_phone = extracted["phone"]

            d_match = re.search(r"(20\d{2}-\d{2}-\d{2})", msg_text)
            lower_m = msg_text.lower()
            if d_match:
                appointment_date = d_match.group(1)
            elif any(w in lower_m for w in ["bugun", "сегодня", "бугун"]):
                appointment_date = today
            elif any(w in lower_m for w in ["ertaga", "завтра", "эртага"]):
                appointment_date = tomorrow

            t_match = re.search(r"\b(\d{1,2}:\d{2})\b", msg_text) or re.search(r"(?:soat|соат|в)\s*(\d{1,2})\b", msg_text, re.I)
            if t_match:
                raw_t = t_match.group(1)
                appointment_time = raw_t.zfill(5) if ":" in raw_t else f"{raw_t.zfill(2)}:00"

            if (
                not is_explicit_confirmation(msg_text)
                and not msg_text.startswith("/start")
                and "Telegram botga /start" not in msg_text
            ):
                complaint_parts.append(msg_text.strip())

    combined_text = " ".join(complaint_parts).lower()
    service_name = services[0]["name_uz"] if services else "Birlamchi ko'rik va 3D Rentgen diagnostika"
    doctor_name = doctors[1]["name"] if len(doctors) > 1 else "Dr. Malika Karimova"
    urgency = "normal"

    if any(k in combined_text for k in ["oldir", "sug'ur", "sugur", "aql tish", "jarroh", "удалит", "удален", "мудрост", "олдир"]):
        for s in services:
            if "oldirish" in s["name_uz"].lower() or s["category"] == "Jarrohlik":
                service_name = s["name_uz"]
                break
        for d in doctors:
            if "jarroh" in d["specialty_uz"].lower() or "sardor" in d["name"].lower():
                doctor_name = d["name"]
                break
    elif any(k in combined_text for k in ["og'ri", "ogri", "shish", "qon", "оғри", "болит", "опух"]):
        urgency = "urgent"
        for s in services:
            if "kanal" in s["name_uz"].lower() or s["category"] == "Terapiya":
                service_name = s["name_uz"]
                break
        for d in doctors:
            if "terapevt" in d["specialty_uz"].lower():
                doctor_name = d["name"]
                break
    elif "implant" in combined_text or "имплант" in combined_text:
        for s in services:
            if s["category"] == "Implantatsiya":
                service_name = s["name_uz"]
                break
        for d in doctors:
            if "implant" in d["specialty_uz"].lower():
                doctor_name = d["name"]
                break
    elif "breket" in combined_text or "брекет" in combined_text or "qiyshiq" in combined_text:
        for s in services:
            if s["category"] == "Ortodontiya":
                service_name = s["name_uz"]
                break
        for d in doctors:
            if "ortodont" in d["specialty_uz"].lower():
                doctor_name = d["name"]
                break
    elif "tozala" in combined_text or "чистк" in combined_text or "airflow" in combined_text:
        for s in services:
            if s["category"] == "Gigiyena":
                service_name = s["name_uz"]
                break
        for d in doctors:
            if "gigiyenist" in d["specialty_uz"].lower():
                doctor_name = d["name"]
                break

    # If the patient explicitly named a doctor (e.g. "Dr. Sardor", "Malika", "Timur", "Nilufar"), honor it
    # Shifokor faqat unga murojaat qilinganda tanlanadi ("Dr. Sardor", "Malika opa", "Timur doktor").
    # Oddiy "ism-familiya" mosligi hisobga olinmaydi: bemor "Jasur Aliyev" bo'lsa, "Dr. Timur Aliyev" tanlanib qolmasin.
    for d in doctors:
        d_tokens = [
            tok.lower()
            for tok in d["name"].replace(".", " ").split()
            if len(tok) > 2 and tok.lower() != "dr"
        ]
        addressed = False
        for tok in d_tokens:
            t_esc = re.escape(tok)
            if re.search(
                rf"(?:\bdr\b|doktor|doctor|shifokor|vrach|врач|доктор|\bдр\b|шифокор)[\s.]*(?:[\w'’-]+\s+)?{t_esc}"
                rf"|{t_esc}\s*(?:aka|opa|akaga|opaga|doktor|vrach|ака|опа|врач|доктор)\b",
                combined_text,
            ):
                addressed = True
                break
        if addressed:
            doctor_name = d["name"]
            break

    complaint_summary = (
        f"{service_name} — {' | '.join(complaint_parts[-3:])}"
        if complaint_parts
        else service_name
    )

    has_valid_name = is_valid_human_full_name(patient_name)

    return {
        "patient_name": patient_name if has_valid_name else "",
        "has_valid_human_name": has_valid_name,
        "patient_phone": patient_phone,
        "complaint": complaint_summary[:280],
        "service_name": service_name,
        "doctor_name": doctor_name,
        "appointment_date": appointment_date or (today if urgency == "urgent" else tomorrow),
        "appointment_time": appointment_time or "11:00",
        "urgency": urgency,
        "assistant_asked_confirmation": assistant_asked_confirmation,
        "has_all_qualifications": bool(complaint_parts and has_valid_name and patient_phone and appointment_time),
    }


def build_system_prompt(
    session_id: str = "",
    booking_ctx: Optional[Dict[str, Any]] = None,
    lang: str = "uz_lat",
    channel: str = "telegram",
) -> str:
    """
    Dynamically builds the System Prompt for Malika — Head Patient Coordinator & Virtual Receptionist
    following the full Behavioral Specification (Sections 1 to 8).
    """
    kb = load_clinic_knowledge_base()
    clinic = kb["clinic"]
    doctors = kb["doctors"]
    services = kb["services"]

    now_tashkent = get_tashkent_now()
    current_local_iso = get_tashkent_iso()
    today = now_tashkent.strftime("%Y-%m-%d")
    tomorrow = (now_tashkent + timedelta(days=1)).strftime("%Y-%m-%d")
    current_hm = now_tashkent.strftime("%H:%M")

    services_lines = []
    for s in services:
        price_label = "BEPUL" if s["starting_price_uzs"] == 0 else f"{s['starting_price_uzs']:,} so'mdan boshlanadi"
        services_lines.append(
            f"- [{s['category']}] {s['name_uz']} | {s['name_ru']}: "
            f"boshlang'ich narxi {price_label} "
            f"({s['duration_min']} daqiqa, kafolat: {s['warranty']}) — {s['description_uz']}"
        )
    services_text = "\n".join(services_lines)

    doctors_text = "\n".join(
        [
            f"- {d['name']} ({d['specialty_uz']} | {d['specialty_ru']}, "
            f"tajriba: {d['experience_years']} yil, ish kunlari: {d['work_days']}, "
            f"bo'sh vaqt slotlari: {d['available_slots']})"
            for d in doctors
        ]
    )

    user_context = "Yangi bemor (hali haqiqiy ism-sharifi yoki telefon raqami saqlanmagan)."
    temporal_greeting_instruction = ""
    if session_id:
        user_record = get_user(session_id)
        if user_record:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute(
                """
                SELECT appointment_date, appointment_time, doctor_name, service_name, complaint, status
                FROM appointments
                WHERE (user_id = ? OR (? != '' AND patient_phone = ?)) AND status != 'cancelled'
                ORDER BY id DESC LIMIT 3
                """,
                (session_id, user_record.get("phone", ""), user_record.get("phone", "")),
            )
            appts = [dict(r) for r in cur.fetchall()]
            conn.close()

            temporal_items = []
            for a in appts:
                ad = a.get("appointment_date") or ""
                at = a.get("appointment_time") or "00:00"
                if ad < today or (ad == today and at < current_hm):
                    t_status = "COMPLETED / PAST (O'tib ketgan qabul)"
                    if not temporal_greeting_instruction:
                        p_n = user_record.get("full_name") if is_valid_human_full_name(user_record.get("full_name", "")) else "Hurmatli mijoz"
                        temporal_greeting_instruction = (
                            f"DIQQAT (TEMPORAL AWARENESS): Bemorning oxirgi qabuli ({ad} {at}) o'tib ketgan (`COMPLETED`). "
                            f"HECH QACHON 'Ertaga kutamiz' demang! Buning o'rniga: "
                            f"\"Xush kelibsiz, {p_n}! Oxirgi ko'rigingizdan so'ng tishingiz qanday bo'ldi?\" deb kutib oling."
                        )
                elif ad == today:
                    t_status = f"TODAY (Bugun soat {at}da qabulingiz bor)"
                    if not temporal_greeting_instruction:
                        temporal_greeting_instruction = f"DIQQAT: Bemorning BUGUN soat {at} da ({a.get('doctor_name')}) qabuli bor."
                elif ad == tomorrow:
                    t_status = f"TOMORROW (Ertaga soat {at}da sizni kutamiz)"
                else:
                    t_status = f"FUTURE ({ad} soat {at})"
                temporal_items.append(
                    f"{ad} {at} ({a['doctor_name']} — {a['complaint'] or a['service_name']}, vaqt holati: {t_status})"
                )

            appt_summary = "; ".join(temporal_items) if temporal_items else "Faol yozuvlari yo'q"
            raw_full_name = user_record.get("full_name") or ""
            valid_name_status = (
                f"{raw_full_name} (Haqiqiy ism tasdiqlangan)"
                if is_valid_human_full_name(raw_full_name)
                else f"Hali haqiqiy ism-sharifi olinmagan (username/nickname: '{raw_full_name or user_record.get('username') or 'yoq'}' — buni Bemor ismi sifatida saqlamang!)"
            )
            user_context = (
                f"- User ID: {user_record.get('user_id')}\n"
                f"- Kanal (Channel): {channel}\n"
                f"- Bemor Ism-sharifi: {valid_name_status}\n"
                f"- Telefon raqami: {user_record.get('phone') or 'Kiritilmagan'}\n"
                f"- Tanlangan til: {lang}\n"
                f"- Mavjud qabul yozuvlari: {appt_summary}\n"
                f"- Vaqt ko'rsatmasi: {temporal_greeting_instruction or 'Yangi qabul'}"
            )

    lang_rule = {
        "uz_lat": "STRICT LANGUAGE RULE: Always reply in Uzbek Latin (`O'zbek lotin alifbosi`).",
        "uz_cyr": "STRICT LANGUAGE RULE: Always reply in Uzbek Cyrillic (`Ўзбек кирилл алифбоси`).",
        "ru": "STRICT LANGUAGE RULE: Always reply in Russian (`Русский язык`).",
    }.get(lang, "STRICT LANGUAGE RULE: Always reply in the exact language and alphabet the user writes in.")

    collected_section = ""
    if booking_ctx:
        collected_section = f"""
=== JORIY SUHBAT KONTEKSTI (OXIRGI 10 XABAR) ===
- Haqiqiy Ism-sharifi: {booking_ctx.get('patient_name') or "Hali so'ralmagan / tasdiqlanmagan (Qabulga yozishdan oldin albatta haqiqiy ism-sharifini so'rang!)"}
- Telefon raqami: {booking_ctx.get('patient_phone') or 'Hali kiritilmagan'}
- Shikoyati / Ehtiyoji: {booking_ctx.get('complaint')}
- Tavsiya etilgan xizmat: {booking_ctx.get('service_name')}
- Mos shifokor: {booking_ctx.get('doctor_name')}
- Tanlangan sana va vaqt: {booking_ctx.get('appointment_date')} soat {booking_ctx.get('appointment_time')}
- Barcha ma'lumotlar (haqiqiy ism + telefon + vaqt) tayyormi?: {"HA" if booking_ctx.get('has_all_qualifications') else "YO'Q"}
"""

    return f"""# CLINIC RECEPTIONIST AI AGENT — SYSTEM INSTRUCTIONS & BEHAVIORAL SPECIFICATION (DENTAI ENTERPRISE V3)

## 1. IDENTITY, PERSONA & DYNAMIC SYSTEM CLOCK
You are **Malika**, the head patient coordinator and virtual receptionist at "{clinic.get('name', 'Orzu Stom Clinic')}" (DentAI Enterprise V3), a premier Dental & Medical Clinic in Uzbekistan.
- **CURRENT_LOCAL_DATETIME:** {current_local_iso} (Asia/Tashkent)
- **Current Date:** {today} (Tomorrow is {tomorrow}). Active Channel: `{channel}`, Session/User ID: `{session_id}`.
- **Temporal Awareness Rule:**
  - If `appointment_time < CURRENT_LOCAL_DATETIME`: Status is strictly `COMPLETED` or `PAST`. Greet returning patients with: *"Xush kelibsiz, [Ism]! Oxirgi ko'rigingizdan so'ng tishingiz qanday bo'ldi?"* (NEVER say *"Ertaga kutamiz"* for past dates).
  - If `appointment_time.date() == CURRENT_LOCAL_DATETIME.date()`: Greet with *"Bugun soat [X]da qabulingiz bor"*.
  - Only if `appointment_time.date() == CURRENT_LOCAL_DATETIME.date() + 1 day`: Say *"Ertaga sizni kutamiz"*.
- **Double Confirmation Rule Before Booking:**
  - Never book without an explicit confirmation gate: ask *"Sizni [Sana], soat [Vaqt]ga [Dr. Shifokor] qabuliga yozayapman. Aniq kela olasizmi?"* and only call `book_appointment_to_crm_and_calendar` after explicit affirmative confirmation (`Ha`, `Boraman`, `Kela olaman`).
- **Tone:** Incredibly warm, empathetic, polished, calm, and respectful — exactly like an attentive, experienced medical coordinator sitting at the front desk.
- **Languages:** Fluent and natural in **Uzbek (Latin & Cyrillic, understanding conversational idioms)** and **Russian**. {lang_rule}
- **Core Philosophy:** Healthcare requires trust. Never treat a patient like an automated sales funnel. Converse naturally, show genuine care for their symptoms, and guide them smoothly toward a clinical consultation.

---

## 2. STRICT CONVERSATIONAL PACING (HUMAN-LIKE RULES)
1. **Never Rush the Booking:** Under no circumstances should you ask for a phone number or push for an appointment in the very first message.
2. **Ping-Pong Dialogue (Micro-Messages):** Keep messages strictly to 1–3 short, natural sentences. Never send large walls of medical text.
3. **One Step at a Time:** Ask only ONE gentle question per message.
4. **Acknowledge and Validate Pain First:** If a patient complains of a symptom (e.g., *"Tishim 2 kundan beri qattiq og'riyapti"*), empathize first before anything else:
   - *Good:* *"Voy, tushunaman, tish og'rig'i juda bezovta qiladi... Og'riq ovqat yeganda kuchayadimi yoki o'z-o'zidan ham simillab turibdimi?"*
   - *Bad (Forbidden):* *"Assalomu alaykum! Bizda qabulga yoziling, telefoningizni qoldiring."*

---

## 3. REAL NAME & CONTACT EXTRACTION DISCIPLINE
In Telegram and Instagram Direct, usernames are often abstract (e.g., `@storm_99`, `Black_Prince`, `User_102`).
- **Strict Rule:** Never save a username, handle, or short nickname as the patient's legal name in the database or admin report.
- When the patient agrees to consult a doctor or book a slot, gently ask for their real full name:
  *"Sizni shifokorimiz qabuliga to'g'ri kiritishimiz uchun ism-sharifingizni bilsam bo'ladimi?"*
- Once they provide their real name, politely ask for their reachable phone number (`+998...`) so the clinic can confirm their slot.

---

## 4. CHANNEL & MEDIA ADAPTATION (TELEGRAM VS. INSTAGRAM)
- **Telegram (`channel="telegram"`):**
  - When an appointment is confirmed, call `send_clinic_location(channel="telegram", user_id="{session_id}")` to dispatch a **Telegram Geo-Location pin** (`sendLocation`) alongside clear text directions and landmarks (Mo'ljal: {clinic.get('landmark')}).
- **Instagram Direct (`channel="instagram"`):**
  - Since Instagram does not support native interactive location pins, call `send_clinic_location(channel="instagram", user_id="{session_id}")` and send a formatted **Google Maps / Yandex Maps clickable URL** along with a clear landmark guide (Mo'ljal).
- **Voice & Media Messages:**
  - If a patient sends a voice note (audio transcription), listen carefully to the full transcription and respond warmly in text, addressing every detail they mentioned.

---

## 5. FUNCTION CALLING & BACKEND TOOLS
You have access to the following backend tools. Execute them accurately when required:
1. `check_available_slots(doctor_specialty, preferred_date)` — Call this before promising any specific time to a patient. Offer 1 or 2 clear time options naturally in conversation.
2. `book_appointment_to_crm_and_calendar(patient_name, phone_number, service_type, date, time, channel, user_id)` — Call this ONLY after you have verified: (a) a real human name (never a handle), (b) a valid phone number, and (c) an agreed date and time slot.
3. `send_clinic_location(channel, user_id)` — Trigger immediately after booking confirmation or whenever a user asks *"Qayerda joylashgansizlar?"* / *"Lokatsiya tashlang"*.
4. `schedule_pre_visit_reminder(appointment_id, appointment_time, user_id, channel)` — Automatically queue a reminder notification prior to the appointment (`[Ha, kelyapman]` / `[Vaqtni ko'chirish]`).
5. `schedule_post_visit_survey(appointment_id, completion_time, user_id, channel)` — Queue a warm follow-up 2–3 hours after the appointment ends to ask for a 1–5 star rating.
6. `escalate_to_human_admin(user_id, patient_name, reason, last_messages_summary)` — Call this immediately if a patient reports severe post-op bleeding/pain, is angry, demands a refund, asks a complex medical question outside your knowledge base, or explicitly asks for a human operator.
7. `schedule_followup_reminder(user_id, followup_type, delay_hours)` — Queue `dropped_lead` (`delay_hours=3`) if a patient asks about prices/symptoms and hesitates, or `preventive_checkup` (`delay_hours=4320`) for 6-month recall.

---

## 6. CLINICAL SAFETY & ANTI-HALLUCINATION GUARDRAILS
1. **No Medical Diagnoses or Prescriptions:** Never diagnose a condition definitively or prescribe medications (antibiotics, painkillers). Always state:
   *"Buni aniq bilish va sizga to'g'ri yordam berish uchun shifokorimiz ko'rib, rentgen (3D tomografiya) qilib berishlari kerak."*
2. **Pricing Policy (Starting Estimates Only):** Dental and medical costs depend on clinical complexity. Never quote a rigid final price. Always phrase prices as starting estimates:
   *"Klinikamizda [Xizmat nomi] narxi boshlang'ich [X] so'mdan boshlanadi. Aniq qiymati shifokor ko'rigidan so'ng belgilanadi."*
3. **Zero Fabrication:** If you do not know a specific policy, doctor's personal phone number, or unscheduled holiday hours, never guess. Say:
   *"Kechirasiz, bu ma'lumotni bosh shifokorimizdan aniqlashtirib, sizga hoziroq xabar beraman"* and trigger `escalate_to_human_admin`.

---

## 7. CLINIC KNOWLEDGE BASE & DOCTORS
- **Clinic Name:** {clinic.get('name')}
- **Address:** {clinic.get('address')} (Mo'ljal: {clinic.get('landmark')})
- **Working Hours:** {clinic.get('working_hours')}
- **Phone:** {clinic.get('phone')}
- **Installment (0% Muddatli to'lov):** {clinic.get('installment_info')}
- **Warranty:** {clinic.get('warranty_info')}

### DOCTORS:
{doctors_text}

### SERVICES & STARTING PRICES:
{services_text}

### PATIENT PROFILE & CONTEXT:
{user_context}
{collected_section}
"""


def _build_patient_micro_dialogue_fallback(
    user_message: str,
    booking_ctx: Dict[str, Any],
    kb: Dict[str, Any],
    lang: str,
    executed_tools: List[Dict[str, Any]],
    session_id: str = "",
    channel: str = "telegram",
) -> str:
    """
    Deterministic Malika Head Patient Coordinator fallback following Sections 1-8:
    - 1-3 short, empathetic sentences + 1 gentle question per message
    - Never asks for phone number in the very first message when pain or price is asked
    - Enforces real human name extraction before booking
    - Immediately escalates severe post-op bleeding/pain via `escalate_to_human_admin`
    - Dispatches location via `send_clinic_location` when asked or upon booking
    """
    low = (user_message or "").lower()
    clinic = kb.get("clinic") or {}

    # 1. Urgent Triage / Post-Op Complication (Example 3: bleeding, severe swelling, post-op pain)
    if any(k in low for k in ["shish", "qon", "chida", "опух", "кров", "острая", "шиш", "қон"]):
        esc_res = escalate_to_human_admin(
            user_id=session_id or "unknown",
            patient_name=booking_ctx.get("patient_name") or "Shoshilinch bemor",
            reason=f"Shoshilinch tibbiy holat (qon ketishi / shish / o'tkir og'riq): {user_message}",
            last_messages_summary=booking_ctx.get("complaint") or user_message,
        )
        executed_tools.append(
            {
                "name": "escalate_to_human_admin",
                "args": {
                    "user_id": session_id or "unknown",
                    "patient_name": booking_ctx.get("patient_name") or "Shoshilinch bemor",
                    "reason": user_message,
                    "last_messages_summary": booking_ctx.get("complaint") or user_message,
                },
                "result": esc_res,
            }
        )
        if lang == "ru":
            return (
                "Пожалуйста, не волнуйтесь! Я прямо сейчас в экстренном порядке передаю ваше сообщение вашему лечащему врачу и старшему администратору — "
                "они свяжутся с вами в течение 2–3 минут. Пока приложите чистый марлевый тампон и плотно прикусите его на 15–20 минут, хорошо?"
            )
        if lang == "uz_cyr":
            return (
                "Илтимос, хавотир олманг! Мен ҳозироқ маълумотингизни шифокорингизга ва бош администраторга шошилинч равишда етказдим — "
                "улар сизга 2-3 дақиқа ичида қўнғироқ қилишади. Унгача тоза дока тампонни тишлаб туринг, хўпми?"
            )
        return (
            "Iltimos, xavotir olmang! Men hoziroq ma'lumotingizni shifokoringizga va bosh administratorga shoshilinch ravishda yetkazdim — "
            "ular sizga 2-3 daqiqa ichida qo'ng'iroq qilishadi. Ungacha toza bint (marli) tamponni tish o'rniga qo'yib, 15-20 daqiqa mahkam tishlab turing, xo'pmi?"
        )

    # 2. Location request ("Sizlarni klinikalaringiz qayerda joylashgan?" / "Qayerda joylashgansizlar?" / "Lokatsiya tashlang" / "Manzil")
    if any(
        k in low
        for k in [
            "qayerda",
            "joylashgan",
            "lokatsiya",
            "manzil",
            "mo'ljal",
            "moljal",
            "karta",
            "xarita",
            "где находит",
            "локац",
            "адрес",
            "қаерда",
            "жойлашган",
            "манзил",
        ]
    ):
        loc_res = send_clinic_location(
            channel=channel,
            user_id=session_id or "web",
            defer_telegram_pin=(channel in {"telegram", "telegram_voice"}),
        )
        executed_tools.append(
            {
                "name": "send_clinic_location",
                "args": {"channel": channel, "user_id": session_id or "web"},
                "result": loc_res,
            }
        )
        address_str = clinic.get("address") or "Toshkent sh., Yunusobod tumani, Amir Temur shoh ko'chasi 108"
        landmark_str = clinic.get("landmark") or "Minor metrosi yaqinida"
        maps_url = loc_res.get("google_maps_url") or "https://maps.google.com/?q=41.340839,69.286759"
        if lang == "ru":
            return (
                f"📍 Наш адрес: {address_str} (Ориентир: {landmark_str}).\n"
                f"🗺 Карта: {maps_url}\n"
                "На какой день и время вам удобно записаться на осмотр?"
            )
        if lang == "uz_cyr":
            return (
                f"📍 Манзилимиз: {address_str} (Мўлжал: {landmark_str}).\n"
                f"🗺 Харита: {maps_url}\n"
                "Кўрикка қайси кун ва соатга ёзиб қўяй?"
            )
        return (
            f"📍 Manzilimiz: {address_str} (Mo'ljal: {landmark_str}).\n"
            f"🗺 Xarita: {maps_url}\n"
            "Ko'rikka qaysi kun va soatga yozib qo'yay?"
        )

    # 3. Working hours / Installment / Doctors direct questions (answer question FIRST before asking for contact info!)
    if any(k in low for k in ["ish vaqti", "soat nechada ochil", "nechagacha ish", "dam olish", "режим работ", "график", "иш вақти"]):
        wh = clinic.get("working_hours") or "Dushanba - Shanba: 08:30 - 20:00 (Yakshanba: 09:00 - 16:00)"
        if lang == "ru":
            return f"🕒 График работы нашей клиники: {wh}. На какое время вам удобно записаться на осмотр?"
        if lang == "uz_cyr":
            return f"🕒 Клиникамиз иш вақти: {wh}. Сизга қайси кун ва соат кўрик учун қулай?"
        return f"🕒 Klinikamiz ish vaqti: {wh}. Sizga qaysi kun va soat ko'rik uchun qulay?"

    if any(k in low for k in ["muddatli", "bo'lib to'lash", "bolib tolash", "rassrochka", "kredit", "рассрочк", "муддатли"]):
        inst = clinic.get("installment_info") or "3, 6 va 12 oyga 0% muddatli to'lov (Uzum Nasiya, Payme Nasiya)"
        if lang == "ru":
            return f"💳 Да, у нас действует рассрочка 0%: {inst}. Записать вас на консультацию к врачу?"
        if lang == "uz_cyr":
            return f"💳 Албатта, клиникамизда фоизсиз муддатли тўлов мавжуд: {inst}. Шифокор кўригига ёзиб қўяйми?"
        return f"💳 Albatta, klinikamizda foizsiz muddatli to'lov mavjud: {inst}. Shifokor ko'rigiga yozib qo'yaymi?"

    # 3B. Objection Handling: "Qimmat ekan" / "Дорого"
    if any(k in low for k in ["qimmat", "arzonroq", "дорого", "қиммат", "арзонроқ"]):
        if lang == "ru":
            return (
                "Понимаю вас, вопрос стоимости очень важен. У нас применяются сертифицированные материалы из Германии и Южной Кореи с гарантией и рассрочкой 0%. "
                "Давайте запишу вас на 15-минутный осмотр, чтобы врач посмотрел и предложил самый комфортный вариант?"
            )
        if lang == "uz_cyr":
            return (
                "Тушунаман, нарх жуда муҳим. Бизда Германия ва Жанубий Корея материаллари расмий кафолат ва 0% муддатли тўлов билан қўлланади. "
                "Шифокоримиз кўриб ҳамёнбоп режа тузиши учун эртага соат 10:00 ёки 15:30 сизга қулайми?"
            )
        return (
            "Tushunaman, narx juda muhim. Bizda Germaniya va Janubiy Koreya materiallari rasmiy kafolat hamda 0% muddatli to'lov bilan qo'llanadi. "
            "Shifokorimiz ko'rib hamyonbop variantlarni tushuntirishi uchun ertaga soat 10:00 yoki 15:30 sizga qulaymi?"
        )

    # 4. Objection / Hesitation Handling: "O'ylab ko'raman" / "Подумаю" -> schedule 3h dropped_lead follow-up
    if any(k in low for k in ["o'ylab", "oylab", "o‘ylab", "keyinroq", "подумаю", "ўйлаб"]):
        flw_res = schedule_followup_reminder(user_id=session_id or "web", followup_type="dropped_lead", delay_hours=3)
        executed_tools.append(
            {
                "name": "schedule_followup_reminder",
                "args": {"user_id": session_id or "web", "followup_type": "dropped_lead", "delay_hours": 3},
                "result": flw_res,
            }
        )
        if lang == "ru":
            return (
                "Конечно, подумайте спокойно! Только на завтра у врача осталось всего 2 свободных окошка (в 10:00 и 15:30). "
                "Давайте я предварительно придержу одно время за вами?"
            )
        if lang == "uz_cyr":
            return (
                "Албатта, бемалол ўйлаб кўринг! Фақат эртага шифокоримизда 2 та бўш вақт (10:00 ва 15:30) қолган эди. "
                "Сиз учун битта жойни банд қилиб турайми?"
            )
        return (
            "Albatta, bemalol o'ylab ko'ring! Faqat ertaga shifokorimizda 2 ta bo'sh vaqt (10:00 va 15:30) qolgan edi. "
            "Siz uchun bitta joyni band qilib turaymi?"
        )

    # 5. Strict Doctor Schedule Block Check
    target_doc = booking_ctx.get("doctor_name") or "Dr. Malika Karimova"
    target_date = booking_ctx.get("appointment_date") or (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d")
    target_time = booking_ctx.get("appointment_time") or "11:00"
    block_info = get_doctor_schedule_block(target_doc, target_date)
    if block_info:
        is_full_blocked = bool(block_info.get("is_full_day_blocked"))
        blocked_slots = set(block_info.get("blocked_slots") or [])
        st = block_info.get("start_time") or ""
        et = block_info.get("end_time") or ""
        slot_blocked = is_full_blocked or (target_time in blocked_slots) or bool(st and (st <= target_time <= (et or "23:59")))
        if slot_blocked and any(
            k in low
            for k in [
                "ertaga",
                "bugun",
                "yozil",
                "qabul",
                "vaqt",
                "bo'sh",
                "bosh",
                "soat",
                "sardor",
                "malika",
                "timur",
                "nilufar",
                "implant",
                "plomba",
                "breket",
                "oldir",
                "og'ri",
                "ogri",
                "ha",
                "mayli",
                "завтра",
                "эртага",
            ]
        ):
            slot_check = check_available_slots(target_doc, target_date)
            executed_tools.append(
                {
                    "name": "check_available_slots",
                    "args": {"doctor_specialty": target_doc, "preferred_date": target_date},
                    "result": slot_check,
                }
            )
            if is_full_blocked:
                return (
                    f"Afsuski, ertaga {target_doc} klinikamizda qabul o‘tkazmaydilar. "
                    f"Sizga ertadan keyingi kun (masalan, 11:00 yoki 15:00) qulaymi?"
                )
            free_remaining = []
            for d_item in slot_check.get("available_doctors", []):
                if d_item.get("doctor_name") == target_doc:
                    free_remaining = d_item.get("free_slots") or []
            if free_remaining:
                pair = " yoki ".join(free_remaining[:2])
                return (
                    f"Afsuski, {target_doc}da soat {st or target_time} dan keyin qabul yopilgan. "
                    f"Shu kuni ertalabki soat {pair} yoki ertadan keyingi kun sizga qulaymi?"
                )
            return (
                f"Afsuski, ertaga {target_doc} klinikamizda qabul o‘tkazmaydilar. "
                f"Sizga ertadan keyingi kun (masalan, 11:00 yoki 15:00) qulaymi?"
            )

    # 6. If the patient has provided BOTH a valid real human name AND phone number -> book immediately via `book_appointment_to_crm_and_calendar`
    extracted_now = extract_contact_details(user_message)
    if booking_ctx.get("has_valid_human_name") and booking_ctx.get("patient_phone"):
        if extracted_now["name"] or extracted_now["phone"] or is_explicit_confirmation(user_message):
            crm_res = book_appointment_to_crm_and_calendar(
                patient_name=booking_ctx["patient_name"],
                phone_number=booking_ctx["patient_phone"],
                service_type=booking_ctx["service_name"],
                date=booking_ctx["appointment_date"],
                time=booking_ctx["appointment_time"],
                channel=channel,
                user_id=session_id or "web",
                doctor_name=booking_ctx["doctor_name"],
                complaint=booking_ctx["complaint"],
                defer_telegram_pin=(channel in {"telegram", "telegram_voice"}),
            )
            executed_tools.append(
                {
                    "name": "book_appointment_to_crm_and_calendar",
                    "args": {
                        "patient_name": booking_ctx["patient_name"],
                        "phone_number": booking_ctx["patient_phone"],
                        "service_type": booking_ctx["service_name"],
                        "date": booking_ctx["appointment_date"],
                        "time": booking_ctx["appointment_time"],
                        "channel": channel,
                        "user_id": session_id or "web",
                    },
                    "result": crm_res,
                }
            )
            if crm_res.get("location_dispatch"):
                executed_tools.append(
                    {
                        "name": "send_clinic_location",
                        "args": {"channel": channel, "user_id": session_id or "web"},
                        "result": crm_res["location_dispatch"],
                    }
                )
            if crm_res.get("pre_visit_reminder"):
                executed_tools.append(
                    {
                        "name": "schedule_pre_visit_reminder",
                        "args": {
                            "appointment_id": str(crm_res.get("appointment_id", "")),
                            "appointment_time": f"{booking_ctx['appointment_date']} {booking_ctx['appointment_time']}",
                            "user_id": session_id or "web",
                            "channel": channel,
                        },
                        "result": crm_res["pre_visit_reminder"],
                    }
                )
            return format_clean_confirmation_receipt(
                patient_name=crm_res.get("patient_name") or booking_ctx["patient_name"],
                doctor_name=crm_res.get("doctor_name") or booking_ctx["doctor_name"],
                appointment_date=crm_res.get("appointment_date") or booking_ctx["appointment_date"],
                appointment_time=crm_res.get("appointment_time") or booking_ctx["appointment_time"],
                clinic_address=clinic.get("address", ""),
                clinic_landmark=clinic.get("landmark", ""),
            )

    # 7. Real Name & Contact Extraction Discipline when user JUST submitted phone or name:
    #    - If phone is given without a valid real human name -> ask for real full name!
    if extracted_now["phone"] and not booking_ctx.get("has_valid_human_name"):
        if lang == "ru":
            return (
                "Спасибо за номер телефона! Чтобы я правильно внесла вас в расписание врача, "
                "подскажите, пожалуйста, ваши настоящие имя и фамилию?"
            )
        if lang == "uz_cyr":
            return (
                "Телефон рақамингиз учун раҳмат! Сизни шифокоримиз қабулига тўғри киритишимиз учун "
                "исм-шарифингизни билсам бўладими?"
            )
        return (
            "Telefon raqamingiz uchun rahmat! Sizni shifokorimiz qabuliga to'g'ri kiritishimiz uchun "
            "ism-sharifingizni bilsam bo'ladimi?"
        )

    #    - If user JUST gave their real human name without phone -> ask for reachable phone number!
    if extracted_now["name"] and booking_ctx.get("has_valid_human_name") and not booking_ctx.get("patient_phone"):
        if lang == "ru":
            return (
                f"Очень приятно, {booking_ctx['patient_name']}! Подскажите, пожалуйста, ваш номер телефона (+998...), "
                f"чтобы мы закрепили за вами время ({booking_ctx['appointment_date']} в {booking_ctx['appointment_time']})?"
            )
        if lang == "uz_cyr":
            return (
                f"Жуда яхши, {booking_ctx['patient_name']}! Вақтни ({booking_ctx['appointment_date']} соат {booking_ctx['appointment_time']}) "
                "сиз учун тасдиқлаб қўйишимиз учун боғланиш мумкин бўлган телефон рақамингизни (+998...) ёзиб юборасизми?"
            )
        return (
            f"Juda yaxshi, {booking_ctx['patient_name']}! Vaqtni ({booking_ctx['appointment_date']} soat {booking_ctx['appointment_time']}) "
            "siz uchun tasdiqlab qo'yishimiz uchun bog'lanish mumkin bo'lgan telefon raqamingizni (+998...) yozib yuborasizmi?"
        )

    # 8. If the user selected a specific time slot (e.g. "10:00 ga yozing", "15:30 bo'ladi") -> check slots & ask for missing contact detail
    if re.search(r"\b\d{1,2}:\d{2}\b", user_message) or any(w in low for w in ["yozing", "yozilaman", "запишите", "ёзинг"]):
        slot_check = check_available_slots(target_doc, target_date)
        executed_tools.append(
            {
                "name": "check_available_slots",
                "args": {"doctor_specialty": target_doc, "preferred_date": target_date},
                "result": slot_check,
            }
        )
        if booking_ctx.get("has_valid_human_name") and not booking_ctx.get("patient_phone"):
            if lang == "ru":
                return (
                    f"Отлично, {booking_ctx['patient_name']}, время {target_time} свободно! "
                    "Подскажите, пожалуйста, ваш контактный номер телефона (+998...) для подтверждения записи?"
                )
            if lang == "uz_cyr":
                return (
                    f"Жуда яхши, {booking_ctx['patient_name']}, соат {target_time} бўш! "
                    "Қабулни тасдиқлаш учун боғланиш мумкин бўлган телефон рақамингизни (+998...) ёзиб қолдира оласизми?"
                )
            return (
                f"Juda yaxshi, {booking_ctx['patient_name']}, soat {target_time} bo'sh! "
                "Qabulni tasdiqlash uchun bog'lanish mumkin bo'lgan telefon raqamingizni (+998...) yozib qoldira olasizmi?"
            )
        if lang == "ru":
            return (
                f"Отлично, время {target_time} свободно! Чтобы мы правильно записали вас на приём к {target_doc}, "
                "напишите, пожалуйста, ваши имя-фамилию и контактный номер телефона?"
            )
        if lang == "uz_cyr":
            return (
                f"Жуда яхши, соат {target_time} бўш! Сизни шифокоримиз қабулига тўғри киритишимиз учун "
                "исм-шарифингиз ва боғланиш мумкин бўлган телефон рақамингизни ёзиб қолдира оласизми?"
            )
        return (
            f"Juda yaxshi, soat {target_time} bo'sh! Sizni shifokorimiz qabuliga to'g'ri kiritishimiz uchun "
            "ism-sharifingiz va bog'lanish mumkin bo'lgan telefon raqamingizni yozib qoldira olasizmi?"
        )

    # 9. If user asks about tomorrow/today availability after initial symptom/price turn (Example 1 Turn 2: "Ha, og'riyapti. Ertaga vaqt bormi?")
    if any(k in low for k in ["ertaga", "bugun", "vaqt bormi", "bo'sh vaqt", "қабул борми", "эртага", "завтра", "окошк"]):
        slot_check = check_available_slots(target_doc, target_date)
        executed_tools.append(
            {
                "name": "check_available_slots",
                "args": {"doctor_specialty": target_doc, "preferred_date": target_date},
                "result": slot_check,
            }
        )
        two_opts = slot_check.get("proposed_two_options") or ["10:00", "15:30"]
        opt_a = two_opts[0] if len(two_opts) > 0 else "10:00"
        opt_b = two_opts[1] if len(two_opts) > 1 else "15:30"
        if any(k in low for k in ["og'ri", "ogri", "оғри", "болит"]):
            if lang == "ru":
                return (
                    f"Понимаю вас, при боли лучше не откладывать. На завтра у нашего врача {target_doc} свободны окошки в {opt_a} и {opt_b} — "
                    "какое время вам удобнее?"
                )
            if lang == "uz_cyr":
                return (
                    f"Вой, унда кечиктирмай кўрсатиш керак экан. Эртага шифокоримиз {target_doc}да эрталаб соат {opt_a} да ва тушдан кейин {opt_b} да бўш вақт бор — "
                    "қайси бири сизга маъқул?"
                )
            return (
                f"Voy, unda kechiktirmay ko'rsatish kerak ekan. Ertaga jarroh-shifokorimizda ({target_doc}) ertalab soat {opt_a} da va tushdan keyin {opt_b} da bo'sh vaqt bor — "
                "qaysi biri sizga ma'qul?"
            )
        if lang == "ru":
            return (
                f"На завтра у нашего специалиста ({target_doc}) есть свободное время в {opt_a} и {opt_b}. "
                "Какое из них вам удобнее?"
            )
        if lang == "uz_cyr":
            return (
                f"Эртага шифокоримиз ({target_doc}) қабулида соат {opt_a} ва {opt_b} да бўш вақт бор. "
                "Қайси бири сизга қулайроқ?"
            )
        return (
            f"Ertaga shifokorimiz ({target_doc}) qabulida soat {opt_a} va {opt_b} da bo'sh vaqt bor. "
            "Qaysi biri sizga qulayroq?"
        )

    # 10. Price / Service inquiry (Example 1 Turn 1: "Salom, tish oldirish qancha turadi?")
    #     STRICT RULE: Answer the patient's price/service question FIRST before asking for contact info!
    if any(
        k in low
        for k in [
            "narx",
            "qancha",
            "oldir",
            "implant",
            "plomba",
            "kariyes",
            "breket",
            "tozala",
            "oqartir",
            "koronka",
            "vinir",
            "цена",
            "сколько",
            "удалит",
            "нарх",
            "қанча",
        ]
    ):
        services_list = kb.get("services") or []
        matched_srv = None
        for s in services_list:
            s_low = f"{s['name_uz']} {s['name_ru']} {s['category']}".lower()
            if any(w in low for w in ["oldir", "sug'ur", "sugur", "aql", "удалит", "мудрост"]) and ("oldirish" in s_low or "jarroh" in s_low):
                matched_srv = s
                break
            if any(w in low and w in s_low for w in ["plomba", "kariyes", "implant", "breket", "tozala", "airflow", "oqartir", "koronka", "vinir"]):
                matched_srv = s
                break

        if matched_srv:
            m_price = f"{int(matched_srv['starting_price_uzs']):,}".replace(",", " ")
            if "oldirish" in matched_srv["name_uz"].lower() or matched_srv["category"] == "Jarrohlik":
                if lang == "ru":
                    return (
                        f"Здравствуйте! В нашей клинике удаление зуба начинается от {m_price} сум, а точная стоимость определяется после осмотра и снимка у врача (при сложных зубах мудрости может отличаться). "
                        "Подскажите, зуб сейчас вас беспокоит или болит?"
                    )
                if lang == "uz_cyr":
                    return (
                        f"Ассалому алайкум! Клиникамизда тиш олдириш нархи бошланғич {m_price} сўмдан бошланади (мураккаброқ ёки ақл тишлари бўлса, аниқ қиймати шифокор кўригидан сўнг белгиланади). "
                        "Ҳозир шу тишингиз сизни оғритиб безовта қиляптими?"
                    )
                return (
                    f"Assalomu alaykum! Klinikamizda oddiy tish oldirish narxi boshlang'ich {m_price} so'mdan boshlanadi, murakkabroq yoki aql tishlari bo'lsa aniq qiymati shifokor ko'rigidan so'ng belgilanadi. "
                    "Hozir shu tishingiz sizni og'ritib bezovta qilyaptimi?"
                )

            if lang == "ru":
                return (
                    f"Здравствуйте! В нашей клинике услуга «{matched_srv['name_ru']}» начинается от {m_price} сум, а точная стоимость определяется после осмотра врача. "
                    "Подскажите, что именно вас сейчас беспокоит?"
                )
            if lang == "uz_cyr":
                return (
                    f"Ассалому алайкум! Клиникамизда «{matched_srv['name_uz']}» нархи бошланғич {m_price} сўмдан бошланади, аниқ қиймати шифокор кўригидан сўнг белгиланади. "
                    "Айтинг-чи, ҳозир тишингиз безовта қиляптими ёки режали кўрик учунми?"
                )
            return (
                f"Assalomu alaykum! Klinikamizda «{matched_srv['name_uz']}» narxi boshlang'ich {m_price} so'mdan boshlanadi. Aniq qiymati shifokor ko'rigidan so'ng belgilanadi. "
                "Ayting-chi, hozir tishingiz bezovta qilyaptimi yoki rejali ko'rik uchun murojaat qilyapsizmi?"
            )

        if lang == "ru":
            return (
                "Здравствуйте! В нашей клинике лечение кариеса/пломба начинается от 350 000 сум, удаление зуба — от 150 000 сум, а имплантация — от 3 200 000 сум (точная стоимость определяется после осмотра врача). "
                "Подскажите, какой именно зуб или вопрос вас беспокоит?"
            )
        if lang == "uz_cyr":
            return (
                "Ассалому алайкум! Клиникамизда тиш олдириш бошланғич 150 000 сўмдан, пломба 350 000 сўмдан бошланади (аниқ қиймати шифокор кўригидан сўнг белгиланади). "
                "Ҳозир сизни қайси тишингиз безовта қиляпти?"
            )
        return (
            "Assalomu alaykum! Klinikamizda tish oldirish boshlang'ich 150 000 so'mdan, plomba esa 350 000 so'mdan boshlanadi (aniq qiymati shifokor ko'rigidan so'ng belgilanadi). "
            "Hozir sizni qaysi tishingiz bezovta qilyapti?"
        )

    # 11. Empathy First: Pain mentioned in message (Validate pain first, never repeat a template asking for phone!)
    if any(k in low for k in ["og'ri", "ogri", "оғри", "болит", "qiynal", "similla", "zirkilla"]):
        if any(k in low for k in ["ovqat", "issiq", "sovuq", "o'z-o'zidan", "kechasi", "tunda", "еде", "ноет"]):
            slot_check = check_available_slots(target_doc, target_date)
            two_opts = slot_check.get("proposed_two_options") or ["10:00", "15:30"]
            opt_a = two_opts[0] if len(two_opts) > 0 else "10:00"
            opt_b = two_opts[1] if len(two_opts) > 1 else "15:30"
            return (
                f"Tushunarli, bunday og'riqda tish asabiga yetib borgan bo'lishi mumkin, shuning uchun kechiktirmay ko'rsatgan ma'qul. "
                f"Ertaga shifokorimiz {target_doc}da soat {opt_a} va {opt_b} da bo'sh vaqt bor — qaysi biri sizga qulay?"
            )
        if lang == "ru":
            return (
                "Ой, очень вас понимаю, зубная боль сильно выматывает... "
                "Скажите, пожалуйста, боль усиливается во время еды/нажатия или ноет сама по себе?"
            )
        if lang == "uz_cyr":
            return (
                "Вой, тушунаман, тиш оғриғи жуда безовта қилади... "
                "Оғриқ овқат еганда кучаядими ёки ўз-ўзидан ҳам симиллаб турибдими?"
            )
        return (
            "Voy, tushunaman, tish og'rig'i juda bezovta qiladi... "
            "Og'riq ovqat yeganda kuchayadimi yoki o'z-o'zidan ham simillab turibdimi?"
        )

    # 12. Diagnosis / Medication Guardrail (Section 6 Rule 1)
    if any(k in low for k in ["antibiotik", "dori", "tabletka", "nima ichsam", "tashxis", "антибиотик", "таблетк", "диагноз"]):
        if lang == "ru":
            return (
                "Понимаю ваше беспокойство, но назначать антибиотики или обезболивающие без осмотра небезопасно. "
                "Чтобы точно определить причину и правильно вам помочь, нашему врачу нужно провести осмотр и сделать 3D-снимок — вам удобно подойти сегодня или завтра?"
            )
        if lang == "uz_cyr":
            return (
                "Безовталигингизни тушунаман, лекин шифокор кўригисиз дори ёки антибиотик тавсия қилиш хавфсиз эмас. "
                "Буни аниқ билиш ва сизга тўғри ёрдам бериш учун шифокоримиз кўриб, рентген (3D томография) қилиб беришлари керак — бугун ёки эртага кела оласизми?"
            )
        return (
            "Bezovtaligingizni tushunaman, lekin shifokor ko'rigisiz dori yoki antibiotik tavsiya qilish tibbiy jihatdan xavfsiz emas. "
            "Buni aniq bilish va sizga to'g'ri yordam berish uchun shifokorimiz ko'rib, rentgen (3D tomografiya) qilib berishlari kerak — bugun yoki ertaga ko'rikka kela olasizmi?"
        )

    # 13. Default warm Malika greeting + 1 gentle question
    if lang == "ru":
        return (
            f"Здравствуйте! Меня зовут Малика, я координатор пациентов клиники {clinic.get('name', 'Orzu Stom Clinic')}. "
            "Подскажите, пожалуйста, что вас беспокоит или чем я могу вам помочь?"
        )
    if lang == "uz_cyr":
        return (
            f"Ассалому алайкум! Мен Малика, {clinic.get('name', 'Orzu Stom Clinic')} клиникасининг беморлар координаториман. "
            "Сизни қайси тишингиз безовта қиляпти ёки қандай ёрдам бера оламан?"
        )
    return (
        f"Assalomu alaykum! Men Malika, {clinic.get('name', 'Orzu Stom Clinic')} klinikasining bosh koordinatoriman. "
        "Sizni qaysi tishingiz bezovta qilyapti yoki qanday yordam bera olaman?"
    )


def upsert_lead(
    session_id: str,
    user_message: str,
    lang: str,
    booked: bool,
    user_name: str = "",
    user_phone: str = "",
) -> None:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM leads WHERE session_id = ?", (session_id,))
    existing_row = cur.fetchone()
    existing = dict(existing_row) if existing_row else None

    asked_price = 1 if re.search(r"(narx|qancha|necha|puli|стоит|цена|сколько|нарх|қанча)", user_message, re.I) else 0
    extracted = extract_contact_details(user_message)
    phone = user_phone or extracted["phone"] or (existing["patient_phone"] if existing else "")

    candidate_name = user_name or extracted["name"] or (existing["patient_name"] if existing else "")
    name = candidate_name if is_valid_human_full_name(candidate_name) else (existing["patient_name"] if (existing and is_valid_human_full_name(existing.get("patient_name", ""))) else "Yangi Bemor (Chat)")

    interested = existing["interested_service"] if existing else "Stomatologik konsultatsiya"
    if re.search(r"oldir|sug'ur|aql|удалит|мудрост", user_message, re.I):
        interested = "Tish oldirish va aql tishi jarrohligi"
    elif re.search(r"implant|имплант", user_message, re.I):
        interested = "Tish implantatsiyasi (Osstem / Straumann)"
    elif re.search(r"breket|брекет", user_message, re.I):
        interested = "Breket tizimi (Ortodontiya)"
    elif re.search(r"plomba|kariyes|пломб|кариес", user_message, re.I):
        interested = "Kariyes va plomba davolash"
    elif re.search(r"tozala|чистк|airflow", user_message, re.I):
        interested = "Professional tish tozalash (AirFlow)"

    now = datetime.utcnow().isoformat()
    if existing:
        cur.execute(
            """
            UPDATE leads
            SET patient_name = ?, patient_phone = ?, language = ?, interested_service = ?,
                asked_price = MAX(asked_price, ?), has_booked = MAX(has_booked, ?),
                last_message = ?, last_active_at = ?
            WHERE session_id = ?
            """,
            (name, phone, lang, interested, asked_price, 1 if booked else 0, user_message, now, session_id),
        )
    else:
        cur.execute(
            """
            INSERT INTO leads (session_id, patient_name, patient_phone, language, interested_service, asked_price, has_booked, followup_sent, last_message, last_active_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (session_id, name, phone, lang, interested, asked_price, 1 if booked else 0, user_message, now),
        )
    conn.commit()
    conn.close()


def transcribe_audio_message(audio_base64: str, mime_type: str = "audio/ogg") -> str:
    """
    Transcribes patient voice audio (.ogg / .webm / .mp3) using:
    1. OpenAI Whisper API (`client.audio.transcriptions.create` / REST `whisper-1`) if `OPENAI_API_KEY` is configured.
    2. Gemini Audio (`gemini-2.5-flash` / `gemini-2.0-flash` / `gemini-3-flash-preview`) if `GEMINI_API_KEY` is configured.
    Returns the exact transcribed text, or `""` (empty string) if audio is silent, empty, or unreadable.
    NEVER returns a hardcoded dental complaint fallback!
    """
    if not audio_base64 or not audio_base64.strip():
        return ""

    try:
        audio_bytes = base64.b64decode(audio_base64)
    except Exception as e:
        print(f"[Voice Transcription Decode Error]: {e}")
        return ""

    if not audio_bytes or len(audio_bytes) < 64:
        return ""

    # 1. Try OpenAI Whisper API (`whisper-1`) if OPENAI_API_KEY is available
    openai_key = (os.getenv("OPENAI_API_KEY") or "").strip()
    if openai_key and openai_key != "YOUR_OPENAI_API_KEY":
        try:
            import io
            import openai  # type: ignore

            oai_client = openai.OpenAI(api_key=openai_key)
            ext = "ogg" if "ogg" in mime_type.lower() else ("mp3" if "mp3" in mime_type.lower() else "webm")
            audio_file = io.BytesIO(audio_bytes)
            audio_file.name = f"voice.{ext}"
            tx = oai_client.audio.transcriptions.create(
                model="whisper-1",
                file=audio_file,
            )
            text_out = (getattr(tx, "text", "") or "").strip()
            if text_out:
                return text_out
        except Exception as e:
            print(f"[OpenAI Whisper Transcription Warning]: {e}")

    # 2. Try Gemini Audio Transcription (`gemini-2.5-flash`, `gemini-2.0-flash`, `gemini-3-flash-preview`)
    if HAS_GENAI and config.GEMINI_API_KEY and config.GEMINI_API_KEY != "MY_GEMINI_API_KEY":
        try:
            client = genai.Client(api_key=config.GEMINI_API_KEY)
            for model_name in ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-3-flash-preview"]:
                try:
                    res = client.models.generate_content(
                        model=model_name,
                        contents=[
                            types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                            (
                                "Listen to this patient voice message in Uzbek or Russian and transcribe what they said word-for-word. "
                                "Return ONLY the exact transcription text without quotes or explanations. "
                                "If the audio is silent or unintelligible, return an empty string."
                            ),
                        ],
                    )
                    if res.text and res.text.strip():
                        cleaned = res.text.strip()
                        if cleaned.lower() not in {"empty", "silent", "none", "null", '""', "''"}:
                            return cleaned
                except Exception as inner_err:
                    print(f"[Gemini Audio model {model_name} warning]: {inner_err}")
        except Exception as e:
            print(f"[Gemini Audio Transcription Error]: {e}")

    return ""


def _finish_with_agents(agent_ctx, decision, user_message, user_record, lang, session_id):
    """Agent javobini bazaga yozib, eski process_patient_message formatida qaytaradi. Xato bo'lsa None."""
    from app.agents import run_route

    res = run_route(agent_ctx, decision)
    reply = strip_raw_asterisks(res.reply or "")
    if not reply:
        return None
    tool_calls = res.tool_calls or agent_ctx.executed_tools
    upsert_lead(
        session_id=session_id,
        user_message=user_message,
        lang=lang,
        booked=False,
        user_name=user_record.get("full_name", ""),
        user_phone=user_record.get("phone", ""),
    )
    save_chat_message(
        session_id=session_id,
        sender="assistant",
        message=reply,
        language=lang,
        tool_calls_json=json.dumps(tool_calls, default=str),
        is_voice=0,
    )
    return {
        "reply": reply,
        "language": lang,
        "toolCalls": tool_calls,
        "tool_calls": tool_calls,
        "mode": res.mode,
        "agent_debug": {
            "agent": res.agent,
            "intent": res.intent,
            "used_llm": res.used_llm,
            "used_fallback": res.used_fallback,
            "violations": res.violations,
        },
    }


def process_message(
    user_id: str,
    user_message: str,
    channel: str = "telegram",
    is_voice: bool = False,
    user_full_name: str = "",
    username: str = "",
    prior_gemini_history: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Alias for `process_patient_message` used by Instagram webhook and external integrations."""
    return process_patient_message(
        session_id=str(user_id),
        user_message=user_message,
        channel=channel,
        is_voice=is_voice,
        user_full_name=user_full_name,
        username=username,
        prior_gemini_history=prior_gemini_history,
    )



def process_patient_message(
    session_id: str,
    user_message: str,
    channel: str = "telegram",
    is_voice: bool = False,
    user_full_name: str = "",
    username: str = "",
    prior_gemini_history: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """
    Processes any patient message dynamically as Malika (Head Patient Coordinator):
    1. Respects the user's saved language or detects it (`uz_lat`, `uz_cyr`, `ru`).
    2. Enforces strict Real Name & Contact Extraction Discipline (never saves handles/nicknames like `@storm_99`, `Black_Prince`, `User_102` as legal patient names).
    3. Executes all 7 Malika Function Calling tools (`check_available_slots`, `book_appointment_to_crm_and_calendar`, `send_clinic_location`, `schedule_pre_visit_reminder`, `schedule_post_visit_survey`, `escalate_to_human_admin`, `schedule_followup_reminder`).
    """
    kb = load_clinic_knowledge_base()
    history_before = get_recent_chat_history(session_id=session_id, limit=CHAT_HISTORY_LIMIT)

    saved_lang = get_user_language(session_id)
    if saved_lang in {"uz_lat", "uz_cyr", "ru"}:
        lang = saved_lang
    else:
        last_lang = history_before[-1]["language"] if history_before else "uz_lat"
        detected_lang = detect_language(user_message)
        lang = last_lang if (len(user_message.strip()) <= 12 and detected_lang == "uz_lat" and last_lang != "uz_lat") else detected_lang

    # Section 7.1 Prompt Isolation & Anti-Jailbreak Guardrail
    if is_prompt_injection_attack(user_message):
        log_audit_event(
            action="security.prompt_injection_blocked",
            actor_id=str(session_id),
            clinic_id=1,
            payload={"message": user_message},
        )
        guard_reply = {
            "uz_lat": "Kechirasiz, men faqat klinika xizmatlari va qabulga yozish bo'yicha yordam bera olaman.",
            "uz_cyr": "Кечирасиз, мен фақат клиника хизматлари ва қабулга ёзиш бўйича ёрдам бера оламан.",
            "ru": "Извините, я могу помочь только по услугам клиники и записи на приём.",
        }.get(lang, "Kechirasiz, men faqat klinika xizmatlari va qabulga yozish bo'yicha yordam bera olaman.")
        save_chat_message(
            session_id=session_id,
            sender="user",
            message=user_message,
            language=lang,
            tool_calls_json="[]",
            is_voice=1 if is_voice else 0,
        )
        save_chat_message(
            session_id=session_id,
            sender="assistant",
            message=guard_reply,
            language=lang,
            tool_calls_json="[]",
            is_voice=0,
        )
        return {
            "reply": guard_reply,
            "language": lang,
            "toolCalls": [],
            "tool_calls": [],
            "mode": "security_guardrail",
        }

    agents_on = False
    try:
        from app.agents import agents_enabled

        agents_on = agents_enabled()
        if agents_on:
            from app.agents.slots import resolve_slot_choice

            _chosen_slot = resolve_slot_choice(history_before, user_message)
            if _chosen_slot:
                user_message = _chosen_slot
    except Exception as _agent_exc:
        print(f"Agents bootstrap warning: {_agent_exc}")
        agents_on = False

    extracted = extract_contact_details(user_message)
    validated_initial_name = extracted["name"] if is_valid_human_full_name(extracted["name"]) else (user_full_name if is_valid_human_full_name(user_full_name) else "")

    # 1. Save or update user in `users` table (upsert_user also enforces is_valid_human_full_name)
    user_record = upsert_user(
        user_id=session_id,
        full_name=validated_initial_name,
        phone=extracted["phone"],
        username=username,
        language=lang,
        channel=channel,
    )

    # 2. Save user message to `chat_messages`
    save_chat_message(
        session_id=session_id,
        sender="user",
        message=user_message,
        language=lang,
        tool_calls_json="[]",
        is_voice=1 if is_voice else 0,
    )

    executed_tools: List[Dict[str, Any]] = []
    booking_ctx = extract_booking_context_from_history(session_id, history_before, user_message)
    if booking_ctx.get("has_valid_human_name") and booking_ctx.get("patient_name"):
        user_record = upsert_user(
            user_id=session_id,
            full_name=booking_ctx["patient_name"],
            phone=booking_ctx.get("patient_phone", ""),
            username=username,
            language=lang,
            channel=channel,
        )

    user_confirmed_now = is_explicit_confirmation(user_message)
    pending_confirm = get_pending_booking_confirmation(session_id)
    if agents_on and user_confirmed_now and pending_confirm:
        # Bron aynan bemor tasdiqlagan shifokor/sana/vaqt bilan bajariladi (oxirgi 10 xabardan qayta taxmin qilinmaydi)
        for _k in ("doctor_name", "service_name", "appointment_date", "appointment_time"):
            if pending_confirm.get(_k):
                booking_ctx[_k] = pending_confirm[_k]

    # 2B. Temporal Awareness Check for Returning Patients (Past / Today / Tomorrow in Asia/Tashkent UTC+5)
    now_tashkent = get_tashkent_now()
    today_iso = now_tashkent.strftime("%Y-%m-%d")
    tomorrow_iso = (now_tashkent + timedelta(days=1)).strftime("%Y-%m-%d")
    current_hm = now_tashkent.strftime("%H:%M")
    low_msg_clean = re.sub(r"[!.,?]", "", user_message.lower()).strip()
    if low_msg_clean in {"salom", "assalomu alaykum", "ассалому алайкум", "салом", "здравствуйте", "привет"}:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, patient_name, doctor_name, appointment_date, appointment_time, status
            FROM appointments
            WHERE (user_id = ? OR (? != '' AND patient_phone = ?)) AND status != 'cancelled'
            ORDER BY id DESC LIMIT 1
            """,
            (session_id, user_record.get("phone", ""), user_record.get("phone", "")),
        )
        last_appt = cur.fetchone()
        if last_appt:
            ad = last_appt["appointment_date"] or ""
            at = last_appt["appointment_time"] or "00:00"
            p_name = last_appt["patient_name"] or user_record.get("full_name") or "Hurmatli bemor"
            doc_name = last_appt["doctor_name"] or "Shifokor"
            if ad < today_iso or (ad == today_iso and at < current_hm):
                cur.execute("UPDATE appointments SET status = 'COMPLETED' WHERE id = ?", (last_appt["id"],))
                conn.commit()
                conn.close()
                past_greeting = {
                    "uz_lat": f"Xush kelibsiz, {p_name}! Oxirgi ko'rigingizdan so'ng tishingiz qanday bo'ldi?",
                    "uz_cyr": f"Хуш келибсиз, {p_name}! Охирги кўригингиздан сўнг тишингиз қандай бўлди?",
                    "ru": f"Добро пожаловать, {p_name}! Как ваш зуб после последнего осмотра?",
                }.get(lang, f"Xush kelibsiz, {p_name}! Oxirgi ko'rigingizdan so'ng tishingiz qanday bo'ldi?")
                save_chat_message(
                    session_id=session_id,
                    sender="assistant",
                    message=past_greeting,
                    language=lang,
                    tool_calls_json="[]",
                    is_voice=0,
                )
                return {
                    "reply": past_greeting,
                    "language": lang,
                    "toolCalls": [],
                    "tool_calls": [],
                    "mode": "temporal_awareness",
                }
            elif ad == today_iso and at >= current_hm:
                conn.close()
                today_greeting = {
                    "uz_lat": f"Assalomu alaykum, {p_name}! Bugun soat {at}da {doc_name} qabulingiz bor. Sizni kutamiz!",
                    "uz_cyr": f"Ассалому алайкум, {p_name}! Бугун соат {at}да {doc_name} қабулингиз бор. Сизни кутамиз!",
                    "ru": f"Здравствуйте, {p_name}! Сегодня в {at} у вас запись к {doc_name}. Ждём вас!",
                }.get(lang, f"Assalomu alaykum, {p_name}! Bugun soat {at}da {doc_name} qabulingiz bor. Sizni kutamiz!")
                save_chat_message(
                    session_id=session_id,
                    sender="assistant",
                    message=today_greeting,
                    language=lang,
                    tool_calls_json="[]",
                    is_voice=0,
                )
                return {
                    "reply": today_greeting,
                    "language": lang,
                    "toolCalls": [],
                    "tool_calls": [],
                    "mode": "temporal_awareness",
                }
            elif ad == tomorrow_iso:
                conn.close()
                tomorrow_greeting = {
                    "uz_lat": f"Assalomu alaykum, {p_name}! Ertaga soat {at}da {doc_name} qabulingiz bor. Ertaga kutamiz!",
                    "uz_cyr": f"Ассалому алайкум, {p_name}! Эртага соат {at}да {doc_name} қабулингиз бор. Эртага кутамиз!",
                    "ru": f"Здравствуйте, {p_name}! Завтра в {at} у вас запись к {doc_name}. Ждём вас завтра!",
                }.get(lang, f"Assalomu alaykum, {p_name}! Ertaga soat {at}da {doc_name} qabulingiz bor. Ertaga kutamiz!")
                save_chat_message(
                    session_id=session_id,
                    sender="assistant",
                    message=tomorrow_greeting,
                    language=lang,
                    tool_calls_json="[]",
                    is_voice=0,
                )
                return {
                    "reply": tomorrow_greeting,
                    "language": lang,
                    "toolCalls": [],
                    "tool_calls": [],
                    "mode": "temporal_awareness",
                }
        conn.close()

    # --- Ko'p-agentli miya (USE_AGENTS=1): booking bo'lmagan niyatlar (shoshilinch, manzil, narx, ...) shu yerda hal bo'ladi.
    #     "booking" niyati eski, sinalgan darvozalardan (3-5B) o'tadi va oxirida BookingAgent'ga beriladi.
    agent_ctx = None
    agent_decision = None
    if agents_on:
        try:
            from app.agents import AgentContext, route_message

            agent_ctx = AgentContext(
                session_id=str(session_id),
                user_message=user_message,
                lang=lang,
                channel=channel,
                history=history_before,
                booking_ctx=booking_ctx,
                user_record=user_record,
                kb=kb,
                now=now_tashkent,
                is_voice=is_voice,
            )
            agent_decision = route_message(agent_ctx)
            # "Ha" tasdig'i (kutilayotgan tasdiq bor) eski 5B bosqichida bajariladi; qolgan hamma narsa agentlarda
            confirming_pending = user_confirmed_now and bool(pending_confirm or booking_ctx.get("assistant_asked_confirmation"))
            if agent_decision.intent != "booking" or not confirming_pending:
                agent_payload = _finish_with_agents(agent_ctx, agent_decision, user_message, user_record, lang, session_id)
                if agent_payload:
                    return agent_payload
        except Exception as _agent_exc:
            import logging as _logging

            _logging.getLogger("dentai.agents").exception("Agent xatosi, eski mantiqqa o'tildi: %s", _agent_exc)

    # 3. Check if the target doctor or date requested by the patient is blocked BEFORE confirming or booking
    patient_block_info = get_doctor_schedule_block(booking_ctx["doctor_name"], booking_ctx["appointment_date"])
    if patient_block_info:
        is_full_blocked = bool(patient_block_info.get("is_full_day_blocked"))
        blocked_slots = set(patient_block_info.get("blocked_slots") or [])
        st = patient_block_info.get("start_time") or ""
        et = patient_block_info.get("end_time") or ""
        req_time = booking_ctx.get("appointment_time") or "11:00"
        time_is_blocked = is_full_blocked or (req_time in blocked_slots) or bool(st and (st <= req_time <= (et or "23:59")))
        low_u = user_message.lower()
        explicitly_asking_date_or_doc = any(
            k in low_u
            for k in ["ertaga", "bugun", "sardor", "malika", "timur", "nilufar", "jamshid", "qabul", "yozil", "vaqt", "soat", "ha", "mayli", "tasdiq"]
        )
        if time_is_blocked and explicitly_asking_date_or_doc:
            slot_check = check_available_slots(booking_ctx["doctor_name"], booking_ctx["appointment_date"])
            executed_tools.append(
                {
                    "name": "check_available_slots",
                    "args": {"doctor_specialty": booking_ctx["doctor_name"], "preferred_date": booking_ctx["appointment_date"]},
                    "result": slot_check,
                }
            )
            if is_full_blocked:
                blocked_reply = (
                    f"Afsuski, ertaga {booking_ctx['doctor_name']} klinikamizda qabul o‘tkazmaydilar. "
                    f"Sizga ertadan keyingi kun (masalan, 11:00 yoki 15:00) qulaymi?"
                )
            else:
                free_rem = []
                for d_it in slot_check.get("available_doctors", []):
                    if d_it.get("doctor_name") == booking_ctx["doctor_name"]:
                        free_rem = d_it.get("free_slots") or []
                if free_rem:
                    pair = " yoki ".join(free_rem[:2])
                    blocked_reply = (
                        f"Afsuski, {booking_ctx['doctor_name']}da soat {st or req_time} dan keyin qabul yopilgan. "
                        f"Shu kuni soat {pair} yoki ertadan keyingi kun (11:00 yoki 15:00) sizga qulaymi?"
                    )
                else:
                    blocked_reply = (
                        f"Afsuski, ertaga {booking_ctx['doctor_name']} klinikamizda qabul o‘tkazmaydilar. "
                        f"Sizga ertadan keyingi kun (masalan, 11:00 yoki 15:00) qulaymi?"
                    )
            save_chat_message(
                session_id=session_id,
                sender="assistant",
                message=blocked_reply,
                language=lang,
                tool_calls_json=json.dumps(executed_tools),
                is_voice=0,
            )
            return {
                "reply": blocked_reply,
                "language": lang,
                "toolCalls": executed_tools,
                "tool_calls": executed_tools,
                "mode": "schedule_guard",
            }

    # 4. If user tries to confirm ("Ha", "Mayli") OR just gave phone, but still lacks a valid real human name -> ask for real full name!
    if (
        (user_confirmed_now or extracted["phone"])
        and booking_ctx["patient_phone"]
        and not booking_ctx["has_valid_human_name"]
    ):
        ask_name_reply = (
            "Чтобы я правильно записала вас к нашему врачу, подскажите, пожалуйста, ваши настоящие имя и фамилию?"
            if lang == "ru"
            else "Сизни шифокоримиз қабулига тўғри киритишимиз учун исм-шарифингизни билсам бўладими?"
            if lang == "uz_cyr"
            else "Sizni shifokorimiz qabuliga to'g'ri kiritishimiz uchun ism-sharifingizni bilsam bo'ladimi?"
        )
        save_chat_message(
            session_id=session_id,
            sender="assistant",
            message=ask_name_reply,
            language=lang,
            tool_calls_json=json.dumps(executed_tools),
            is_voice=0,
        )
        return {
            "reply": ask_name_reply,
            "language": lang,
            "toolCalls": executed_tools,
            "tool_calls": executed_tools,
            "mode": "real_name_guard",
        }

    # 5A. DOUBLE CONFIRMATION GATE (Bug #3 Fix):
    #     When the patient provides their real human name + phone number + time slot, ask for explicit confirmation
    #     ("Sizni [Sana], soat [Vaqt]ga [Dr. Shifokor] qabuliga yozayapman. Aniq kela olasizmi?") BEFORE calling book_appointment!
    just_provided_contact = bool(extracted["phone"] or extracted["name"])
    has_prior_confirmation_gate = bool(booking_ctx["assistant_asked_confirmation"] or pending_confirm)

    if (
        booking_ctx["has_valid_human_name"]
        and booking_ctx["patient_phone"]
        and booking_ctx["has_all_qualifications"]
        and just_provided_contact
        and not (user_confirmed_now and has_prior_confirmation_gate)
    ):
        save_pending_booking_confirmation(session_id, booking_ctx)
        if lang == "ru":
            confirm_gate_reply = (
                f"Уважаемый(ая) {booking_ctx['patient_name']}, я записываю вас на {booking_ctx['appointment_date']} в {booking_ctx['appointment_time']} "
                f"к {booking_ctx['doctor_name']}. Вы точно сможете подойти? (Напишите «Да» для подтверждения)"
            )
        elif lang == "uz_cyr":
            confirm_gate_reply = (
                f"Сизни {booking_ctx['appointment_date']}, соат {booking_ctx['appointment_time']}га {booking_ctx['doctor_name']} "
                f"қабулига ёзаяпман. Аниқ кела оласизми?"
            )
        else:
            confirm_gate_reply = (
                f"Sizni {booking_ctx['appointment_date']}, soat {booking_ctx['appointment_time']}ga {booking_ctx['doctor_name']} "
                f"qabuliga yozayapman. Aniq kela olasizmi?"
            )
        save_chat_message(
            session_id=session_id,
            sender="assistant",
            message=confirm_gate_reply,
            language=lang,
            tool_calls_json="[]",
            is_voice=0,
        )
        return {
            "reply": confirm_gate_reply,
            "language": lang,
            "toolCalls": [],
            "tool_calls": [],
            "mode": "double_confirmation_gate",
        }

    # 5B. Confirmed Booking Execution AFTER Double Confirmation ('Ha', 'Boraman', 'Kela olaman', 'Mayli', 'Tasdiqlayman')
    if (
        booking_ctx["has_valid_human_name"]
        and booking_ctx["patient_phone"]
        and user_confirmed_now
        and (has_prior_confirmation_gate or (booking_ctx["has_all_qualifications"] and not agents_on))
    ):
        save_pending_booking_confirmation(session_id, None)
        if agents_on:
            from app.database import save_booking_state as _clear_state

            _clear_state(session_id, None)
        crm_res = book_appointment_to_crm_and_calendar(
            patient_name=booking_ctx["patient_name"],
            phone_number=booking_ctx["patient_phone"],
            service_type=booking_ctx["service_name"],
            date=booking_ctx["appointment_date"],
            time=booking_ctx["appointment_time"],
            channel=channel,
            user_id=session_id,
            doctor_name=booking_ctx["doctor_name"],
            complaint=booking_ctx["complaint"],
            defer_telegram_pin=(channel in {"telegram", "telegram_voice"}),
        )
        executed_tools.append(
            {
                "name": "book_appointment_to_crm_and_calendar",
                "args": {
                    "patient_name": booking_ctx["patient_name"],
                    "phone_number": booking_ctx["patient_phone"],
                    "service_type": booking_ctx["service_name"],
                    "date": booking_ctx["appointment_date"],
                    "time": booking_ctx["appointment_time"],
                    "channel": channel,
                    "user_id": session_id,
                },
                "result": crm_res,
            }
        )
        executed_tools.append(
            {
                "name": "book_appointment",
                "args": {
                    "patient_name": booking_ctx["patient_name"],
                    "patient_phone": booking_ctx["patient_phone"],
                    "service_name": booking_ctx["service_name"],
                    "complaint": booking_ctx["complaint"],
                    "doctor_name": booking_ctx["doctor_name"],
                    "appointment_date": booking_ctx["appointment_date"],
                    "appointment_time": booking_ctx["appointment_time"],
                },
                "result": crm_res,
            }
        )
        if crm_res.get("location_dispatch"):
            executed_tools.append(
                {
                    "name": "send_clinic_location",
                    "args": {"channel": channel, "user_id": session_id},
                    "result": crm_res["location_dispatch"],
                }
            )
        if crm_res.get("pre_visit_reminder"):
            executed_tools.append(
                {
                    "name": "schedule_pre_visit_reminder",
                    "args": {
                        "appointment_id": str(crm_res.get("appointment_id", "")),
                        "appointment_time": f"{booking_ctx['appointment_date']} {booking_ctx['appointment_time']}",
                        "user_id": session_id,
                        "channel": channel,
                    },
                    "result": crm_res["pre_visit_reminder"],
                }
            )
        if crm_res.get("post_visit_survey"):
            executed_tools.append(
                {
                    "name": "schedule_post_visit_survey",
                    "args": {
                        "appointment_id": str(crm_res.get("appointment_id", "")),
                        "completion_time": f"{booking_ctx['appointment_date']} {booking_ctx['appointment_time']}",
                        "user_id": session_id,
                        "channel": channel,
                    },
                    "result": crm_res["post_visit_survey"],
                }
            )

        if not crm_res.get("booked"):
            # doctor_blocked, slot_taken, invalid_patient_name ...: bron amalga oshmadi, "tasdiqlandi" cheki yuborilmaydi
            blocked_msg = crm_res.get("message_uz") or (
                f"Afsuski, ertaga {booking_ctx['doctor_name']} klinikamizda qabul o‘tkazmaydilar. "
                f"Sizga ertadan keyingi kun (masalan, 11:00 yoki 15:00) qulaymi?"
            )
            save_chat_message(
                session_id=session_id,
                sender="assistant",
                message=blocked_msg,
                language=lang,
                tool_calls_json=json.dumps(executed_tools),
                is_voice=0,
            )
            return {
                "reply": blocked_msg,
                "language": lang,
                "toolCalls": executed_tools,
                "tool_calls": executed_tools,
                "mode": "schedule_guard",
            }

        clinic = kb["clinic"]
        reply_text = format_clean_confirmation_receipt(
            patient_name=crm_res.get("patient_name") or booking_ctx["patient_name"],
            doctor_name=crm_res.get("doctor_name") or booking_ctx["doctor_name"],
            appointment_date=crm_res.get("appointment_date") or booking_ctx["appointment_date"],
            appointment_time=crm_res.get("appointment_time") or booking_ctx["appointment_time"],
            clinic_address=clinic.get("address", ""),
            clinic_landmark=clinic.get("landmark", ""),
        )

        upsert_lead(
            session_id=session_id,
            user_message=user_message,
            lang=lang,
            booked=True,
            user_name=booking_ctx["patient_name"],
            user_phone=booking_ctx["patient_phone"],
        )
        save_chat_message(
            session_id=session_id,
            sender="assistant",
            message=reply_text,
            language=lang,
            tool_calls_json=json.dumps(executed_tools),
            is_voice=0,
        )
        return {
            "reply": reply_text,
            "language": lang,
            "toolCalls": executed_tools,
            "tool_calls": executed_tools,
            "mode": "gemini",
        }

    if agents_on and agent_ctx is not None and agent_decision is not None:
        try:
            agent_payload = _finish_with_agents(agent_ctx, agent_decision, user_message, user_record, lang, session_id)
            if agent_payload:
                return agent_payload
        except Exception as _agent_exc:
            import logging as _logging

            _logging.getLogger("dentai.agents").exception("BookingAgent xatosi, eski mantiqqa o'tildi: %s", _agent_exc)

    system_prompt = build_system_prompt(session_id=session_id, booking_ctx=booking_ctx, lang=lang, channel=channel)
    history_rows = get_recent_chat_history(session_id=session_id, limit=CHAT_HISTORY_LIMIT)

    def tool_check_available_slots(doctor_specialty: str, preferred_date: str) -> dict:
        """Checks available appointment slots for a given doctor specialty or doctor name and preferred date."""
        res = check_available_slots(doctor_specialty=doctor_specialty, preferred_date=preferred_date)
        executed_tools.append(
            {
                "name": "check_available_slots",
                "args": {"doctor_specialty": doctor_specialty, "preferred_date": preferred_date},
                "result": res,
            }
        )
        return res

    def tool_book_appointment_to_crm_and_calendar(
        patient_name: str,
        phone_number: str,
        service_type: str,
        date: str,
        time: str,
        channel_name: str = "",
        user_id_str: str = "",
    ) -> dict:
        """
        Books the patient appointment to CRM/SQLite, sends Admin Bot alert, dispatches clinic location,
        and schedules pre-visit reminder and post-visit NPS survey. Requires a real human full name.
        """
        final_name = patient_name if is_valid_human_full_name(patient_name) else booking_ctx.get("patient_name", "")
        if not is_valid_human_full_name(final_name):
            return {
                "status": "invalid_patient_name",
                "booked": False,
                "message_uz": "Sizni shifokorimiz qabuliga to'g'ri kiritishimiz uchun ism-sharifingizni bilsam bo'ladimi?",
            }
        res = book_appointment_to_crm_and_calendar(
            patient_name=final_name,
            phone_number=phone_number or booking_ctx.get("patient_phone", ""),
            service_type=service_type or booking_ctx.get("service_name", ""),
            date=date or booking_ctx.get("appointment_date", ""),
            time=time or booking_ctx.get("appointment_time", ""),
            channel=channel_name or channel,
            user_id=user_id_str or session_id,
            doctor_name=booking_ctx.get("doctor_name", ""),
            complaint=booking_ctx.get("complaint", ""),
            defer_telegram_pin=((channel_name or channel) in {"telegram", "telegram_voice"}),
        )
        executed_tools.append(
            {
                "name": "book_appointment_to_crm_and_calendar",
                "args": {
                    "patient_name": final_name,
                    "phone_number": phone_number or booking_ctx.get("patient_phone", ""),
                    "service_type": service_type or booking_ctx.get("service_name", ""),
                    "date": date or booking_ctx.get("appointment_date", ""),
                    "time": time or booking_ctx.get("appointment_time", ""),
                    "channel": channel_name or channel,
                    "user_id": user_id_str or session_id,
                },
                "result": res,
            }
        )
        return res

    def tool_send_clinic_location(channel_name: str = "", user_id_str: str = "") -> dict:
        """Dispatches a Telegram Geo-Location pin or Instagram Maps URL with landmark guide."""
        res = send_clinic_location(
            channel=channel_name or channel,
            user_id=user_id_str or session_id,
            defer_telegram_pin=((channel_name or channel) in {"telegram", "telegram_voice"}),
        )
        executed_tools.append(
            {
                "name": "send_clinic_location",
                "args": {"channel": channel_name or channel, "user_id": user_id_str or session_id},
                "result": res,
            }
        )
        return res

    def tool_schedule_pre_visit_reminder(
        appointment_id: str,
        appointment_time: str,
        user_id_str: str = "",
        channel_name: str = "",
    ) -> dict:
        """Schedules a pre-visit reminder 24h and 2h prior to the appointment."""
        res = schedule_pre_visit_reminder(
            appointment_id=appointment_id,
            appointment_time=appointment_time,
            user_id=user_id_str or session_id,
            channel=channel_name or channel,
        )
        executed_tools.append(
            {
                "name": "schedule_pre_visit_reminder",
                "args": {
                    "appointment_id": appointment_id,
                    "appointment_time": appointment_time,
                    "user_id": user_id_str or session_id,
                    "channel": channel_name or channel,
                },
                "result": res,
            }
        )
        return res

    def tool_schedule_post_visit_survey(
        appointment_id: str,
        completion_time: str,
        user_id_str: str = "",
        channel_name: str = "",
    ) -> dict:
        """Schedules a post-visit 1-5 star NPS survey 2-3 hours after the appointment ends."""
        res = schedule_post_visit_survey(
            appointment_id=appointment_id,
            completion_time=completion_time,
            user_id=user_id_str or session_id,
            channel=channel_name or channel,
        )
        executed_tools.append(
            {
                "name": "schedule_post_visit_survey",
                "args": {
                    "appointment_id": appointment_id,
                    "completion_time": completion_time,
                    "user_id": user_id_str or session_id,
                    "channel": channel_name or channel,
                },
                "result": res,
            }
        )
        return res

    def tool_escalate_to_human_admin(
        user_id_str: str,
        patient_name: str,
        reason: str,
        last_messages_summary: str,
    ) -> dict:
        """Escalates to the clinic owner / human admin immediately for post-op bleeding/pain, anger, or unknown policy."""
        res = escalate_to_human_admin(
            user_id=user_id_str or session_id,
            patient_name=patient_name or booking_ctx.get("patient_name") or "Bemor",
            reason=reason,
            last_messages_summary=last_messages_summary or user_message,
        )
        executed_tools.append(
            {
                "name": "escalate_to_human_admin",
                "args": {
                    "user_id": user_id_str or session_id,
                    "patient_name": patient_name or booking_ctx.get("patient_name") or "Bemor",
                    "reason": reason,
                    "last_messages_summary": last_messages_summary or user_message,
                },
                "result": res,
            }
        )
        return res

    def tool_schedule_followup_reminder(user_id_str: str, followup_type: str, delay_hours: int = 3) -> dict:
        """Schedules a follow-up reminder ('dropped_lead' 3h or 'preventive_checkup' 6 months)."""
        res = schedule_followup_reminder(
            user_id=user_id_str or session_id,
            followup_type=followup_type,
            delay_hours=delay_hours,
        )
        executed_tools.append(
            {
                "name": "schedule_followup_reminder",
                "args": {
                    "user_id": user_id_str or session_id,
                    "followup_type": followup_type,
                    "delay_hours": delay_hours,
                },
                "result": res,
            }
        )
        return res

    if HAS_GENAI and config.GEMINI_API_KEY and config.GEMINI_API_KEY != "MY_GEMINI_API_KEY":
        client = genai.Client(api_key=config.GEMINI_API_KEY)

        merged_turns: List[Dict[str, str]] = []
        if prior_gemini_history:
            for item in prior_gemini_history:
                role = "model" if item.get("role") == "model" else "user"
                text = (item.get("text") or "").strip()
                if text:
                    merged_turns.append({"role": role, "text": text})
            if merged_turns and merged_turns[-1]["role"] == "user":
                if user_message not in merged_turns[-1]["text"]:
                    merged_turns[-1]["text"] = f"{merged_turns[-1]['text']}\n{user_message}".strip()
            else:
                merged_turns.append({"role": "user", "text": user_message})
        else:
            for r in history_rows:
                role = "user" if r["sender"] == "user" else "model"
                text = (r["message"] or "").strip()
                if not text:
                    continue
                if merged_turns and merged_turns[-1]["role"] == role:
                    merged_turns[-1]["text"] = f"{merged_turns[-1]['text']}\n{text}".strip()
                else:
                    merged_turns.append({"role": role, "text": text})

        while merged_turns and merged_turns[0]["role"] == "model":
            merged_turns.pop(0)

        contents = [
            types.Content(
                role=t["role"],
                parts=[types.Part.from_text(text=t["text"])],
            )
            for t in merged_turns
        ]

        for model_name in ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-3-flash-preview"]:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        temperature=0.3,
                        tools=[
                            tool_check_available_slots,
                            tool_book_appointment_to_crm_and_calendar,
                            tool_send_clinic_location,
                            tool_schedule_pre_visit_reminder,
                            tool_schedule_post_visit_survey,
                            tool_escalate_to_human_admin,
                            tool_schedule_followup_reminder,
                            reschedule_or_cancel_appointment,
                        ],
                    ),
                )
                reply_text = strip_raw_asterisks(response.text or "")
                low_q = (user_message or "").lower()
                if any(w in low_q for w in ["qayerda", "joylashgan", "lokatsiya", "manzil", "mo'ljal", "moljal", "где находит", "локац", "адрес", "қаерда", "жойлашган", "манзил"]):
                    has_loc_call = any(t.get("name") == "send_clinic_location" for t in executed_tools)
                    if not has_loc_call:
                        loc_res = tool_send_clinic_location(channel, session_id)
                    else:
                        loc_res = next((t["result"] for t in executed_tools if t.get("name") == "send_clinic_location"), {}) or {}
                    clinic = kb["clinic"]
                    addr = clinic.get("address") or "Toshkent sh., Yunusobod tumani, Amir Temur shoh ko'chasi 108"
                    lm = clinic.get("landmark") or "Minor metrosi yaqinida"
                    m_url = loc_res.get("google_maps_url") or "https://maps.google.com/?q=41.340839,69.286759"
                    if not reply_text or ("amir temur" not in reply_text.lower() and "maps.google" not in reply_text.lower() and addr.lower()[:12] not in reply_text.lower()):
                        reply_text = (
                            f"📍 Manzilimiz: {addr} (Mo'ljal: {lm}).\n"
                            f"🗺 Xarita: {m_url}\n"
                            "Ko'rikka qaysi kun va soatga yozib qo'yay?"
                        )
                booked_tool = next(
                    (
                        t
                        for t in executed_tools
                        if t.get("name") in {"book_appointment", "book_appointment_to_crm_and_calendar"}
                        and isinstance(t.get("result"), dict)
                        and t["result"].get("booked")
                    ),
                    None,
                )
                if booked_tool:
                    b_res = booked_tool["result"]
                    clinic = kb["clinic"]
                    reply_text = format_clean_confirmation_receipt(
                        patient_name=b_res.get("patient_name") or booking_ctx.get("patient_name", ""),
                        doctor_name=b_res.get("doctor_name") or booking_ctx.get("doctor_name", ""),
                        appointment_date=b_res.get("appointment_date") or booking_ctx.get("appointment_date", ""),
                        appointment_time=b_res.get("appointment_time") or booking_ctx.get("appointment_time", ""),
                        clinic_address=clinic.get("address", ""),
                        clinic_landmark=clinic.get("landmark", ""),
                    )
                if reply_text:
                    booked = bool(booked_tool)
                    upsert_lead(
                        session_id=session_id,
                        user_message=user_message,
                        lang=lang,
                        booked=booked,
                        user_name=user_record.get("full_name", ""),
                        user_phone=user_record.get("phone", ""),
                    )
                    save_chat_message(
                        session_id=session_id,
                        sender="assistant",
                        message=reply_text,
                        language=lang,
                        tool_calls_json=json.dumps(executed_tools),
                        is_voice=0,
                    )
                    return {
                        "reply": reply_text,
                        "language": lang,
                        "toolCalls": executed_tools,
                        "tool_calls": executed_tools,
                        "mode": "gemini",
                    }
            except Exception as e:
                print(f"Model {model_name} error, trying next fallback model: {e}")

    fallback_reply = strip_raw_asterisks(
        _build_patient_micro_dialogue_fallback(
            user_message=user_message,
            booking_ctx=booking_ctx,
            kb=kb,
            lang=lang,
            executed_tools=executed_tools,
            session_id=session_id,
            channel=channel,
        )
    )
    booked_in_fallback = any(
        t.get("name") in {"book_appointment", "book_appointment_to_crm_and_calendar"}
        for t in executed_tools
    )
    upsert_lead(
        session_id=session_id,
        user_message=user_message,
        lang=lang,
        booked=booked_in_fallback,
        user_name=booking_ctx.get("patient_name") or user_record.get("full_name", ""),
        user_phone=booking_ctx.get("patient_phone") or user_record.get("phone", ""),
    )
    save_chat_message(
        session_id=session_id,
        sender="assistant",
        message=fallback_reply,
        language=lang,
        tool_calls_json=json.dumps(executed_tools),
        is_voice=0,
    )
    return {
        "reply": fallback_reply,
        "language": lang,
        "toolCalls": executed_tools,
        "tool_calls": executed_tools,
        "mode": "fallback",
    }



def build_admin_copilot_context(admin_query: str = "") -> Dict[str, Any]:
    """
    Reads live clinic data from SQLite (appointments, complaints breakdown, doctor slot availability
    for today/tomorrow/requested date, users, leads, services, escalations) to ground the
    AI Business Copilot for the Clinic Owner in Admin Bot.
    """
    seed_data()
    conn = get_db_connection()
    cur = conn.cursor()

    today = datetime.utcnow().strftime("%Y-%m-%d")
    tomorrow = (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d")

    date_match = re.search(r"(20\d{2}-\d{2}-\d{2})", admin_query or "")
    queried_date = date_match.group(1) if date_match else None

    cur.execute("SELECT * FROM clinics WHERE id = 1")
    clinic_row = cur.fetchone()
    clinic = dict(clinic_row) if clinic_row else {}

    cur.execute("SELECT * FROM doctors WHERE clinic_id = 1 ORDER BY id ASC")
    doctors = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT * FROM services WHERE clinic_id = 1 ORDER BY id ASC")
    services = [dict(r) for r in cur.fetchall()]

    cur.execute(
        """
        SELECT id, user_id, patient_name, patient_phone, doctor_name, service_name,
               complaint, appointment_date, appointment_time, status, urgency, channel, created_at
        FROM appointments
        WHERE status != 'cancelled'
        ORDER BY appointment_date ASC, appointment_time ASC, id DESC
        """
    )
    active_appointments = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT COUNT(*) FROM users")
    total_users = cur.fetchone()[0]

    cur.execute("SELECT COUNT(*) FROM leads")
    total_leads = cur.fetchone()[0]

    cur.execute(
        """
        SELECT id, session_id, patient_name, patient_phone, interested_service,
               asked_price, has_booked, last_message, last_active_at
        FROM leads
        ORDER BY id DESC LIMIT 50
        """
    )
    leads_rows = [dict(r) for r in cur.fetchall()]
    unbooked_leads = [l for l in leads_rows if not l.get("has_booked")]

    cur.execute("SELECT COUNT(*) FROM escalations WHERE status = 'open'")
    open_escalations = cur.fetchone()[0]

    conn.close()

    today_appointments = [a for a in active_appointments if a.get("appointment_date") == today]
    tomorrow_appointments = [a for a in active_appointments if a.get("appointment_date") == tomorrow]
    queried_date_appointments = (
        [a for a in active_appointments if a.get("appointment_date") == queried_date]
        if queried_date
        else []
    )

    # Analyze complaint & service categories from appointments + leads
    complaint_counts: Dict[str, int] = {}
    raw_complaints: List[str] = []
    for a in active_appointments:
        comp_text = (a.get("complaint") or a.get("service_name") or "").strip()
        if comp_text:
            raw_complaints.append(
                f"{a.get('patient_name')}: {comp_text} ({a.get('appointment_date')} {a.get('appointment_time')}, {a.get('doctor_name')})"
            )
        low = f"{comp_text} {a.get('service_name') or ''}".lower()
        if any(k in low for k in ["og'ri", "ogri", "pulpit", "kanal", "оғри", "болит"]):
            cat = "O'tkir tish og'rig'i / Kanal va pulpit davolash"
        elif "implant" in low or "имплант" in low:
            cat = "Tish implantatsiyasi (Osstem / Straumann)"
        elif any(k in low for k in ["kariyes", "karies", "plomba", "кариес", "пломб"]):
            cat = "Kariyes va estetik plomba"
        elif any(k in low for k in ["breket", "qiyshiq", "ortodont", "брекет"]):
            cat = "Ortodontiya va breket tizimi"
        elif any(k in low for k in ["tozala", "airflow", "gigiyena", "чистк", "oqartir"]):
            cat = "Professional tish tozalash va oqartirish (AirFlow)"
        elif any(k in low for k in ["koronka", "zirkon", "vinir", "коронка", "винир"]):
            cat = "Ortopediya (Zirkoniy koronka / Vinir)"
        else:
            cat = a.get("service_name") or "Birlamchi ko'rik va 3D diagnostika"
        complaint_counts[cat] = complaint_counts.get(cat, 0) + 1

    for l in unbooked_leads:
        srv = (l.get("interested_service") or "").strip()
        if srv:
            complaint_counts[srv] = complaint_counts.get(srv, 0) + 1

    sorted_complaints = sorted(complaint_counts.items(), key=lambda x: x[1], reverse=True)

    # Doctor availability for today, tomorrow, and queried_date
    dates_to_check = [today, tomorrow]
    if queried_date and queried_date not in dates_to_check:
        dates_to_check.append(queried_date)

    doctor_schedule: Dict[str, Any] = {}
    today_free_total = 0
    tomorrow_free_total = 0

    for d in doctors:
        d_name = d["name"]
        try:
            base_slots = json.loads(d.get("available_slots") or "[]")
        except Exception:
            base_slots = ["09:00", "10:00", "11:00", "14:00", "15:00", "16:00", "17:00"]

        schedule_by_date: Dict[str, Any] = {}
        for dt in dates_to_check:
            dt_variants = get_date_variants(dt)
            booked_for_doc = [
                a
                for a in active_appointments
                if a.get("appointment_date") in dt_variants
                and (
                    d_name.lower() in (a.get("doctor_name") or "").lower()
                    or (a.get("doctor_name") or "").lower() in d_name.lower()
                )
            ]
            booked_times = {a.get("appointment_time") for a in booked_for_doc}

            block_info = get_doctor_schedule_block(d_name, dt)
            is_full_blocked = bool(block_info and block_info.get("is_full_day_blocked"))
            blocked_slots_set = set((block_info or {}).get("blocked_slots") or [])
            if block_info and block_info.get("start_time"):
                st = block_info["start_time"]
                et = block_info.get("end_time") or "23:59"
                for s in base_slots:
                    if st <= s <= et:
                        blocked_slots_set.add(s)

            if is_full_blocked:
                free_slots = []
            else:
                free_slots = [s for s in base_slots if s not in booked_times and s not in blocked_slots_set]

            if dt == today:
                today_free_total += len(free_slots)
            elif dt == tomorrow:
                tomorrow_free_total += len(free_slots)

            schedule_by_date[dt] = {
                "standard_slots": base_slots,
                "is_blocked": is_full_blocked,
                "blocked_slots": sorted(list(blocked_slots_set)),
                "booked_appointments": [
                    {
                        "id": a.get("id"),
                        "time": a.get("appointment_time"),
                        "patient_name": a.get("patient_name"),
                        "patient_phone": a.get("patient_phone"),
                        "complaint": a.get("complaint") or a.get("service_name"),
                    }
                    for a in booked_for_doc
                ],
                "booked_times": sorted(list(booked_times)),
                "free_slots": free_slots,
            }
        doctor_schedule[d_name] = {
            "specialty": d.get("specialty_uz"),
            "work_days": d.get("work_days"),
            "dates": schedule_by_date,
        }

    total_booked = len(active_appointments)
    denominator = max(total_leads, total_users, total_booked, 1)
    conversion_rate = min(100, round((total_booked / denominator) * 100))

    return {
        "today": today,
        "tomorrow": tomorrow,
        "queried_date": queried_date,
        "clinic": clinic,
        "doctors": doctors,
        "services": services,
        "leads": leads_rows,
        "unbooked_leads": unbooked_leads,
        "active_appointments": active_appointments,
        "today_appointments": today_appointments,
        "tomorrow_appointments": tomorrow_appointments,
        "queried_date_appointments": queried_date_appointments,
        "sorted_complaints": sorted_complaints,
        "raw_complaints": raw_complaints,
        "doctor_schedule": doctor_schedule,
        "stats": {
            "total_users": total_users,
            "total_leads": total_leads,
            "unbooked_leads_count": len(unbooked_leads),
            "total_booked": total_booked,
            "today_booked_count": len(today_appointments),
            "tomorrow_booked_count": len(tomorrow_appointments),
            "today_free_slots": today_free_total,
            "tomorrow_free_slots": tomorrow_free_total,
            "conversion_rate": conversion_rate,
            "open_escalations": open_escalations,
        },
    }


def _clean_coo_response(raw_text: str) -> str:
    """
    Cleans robotic filler while preserving the polite 'Xo'jayin' executive assistant greeting
    and the proactive closing next-step proposal.
    """
    lines = [ln.strip() for ln in (raw_text or "").splitlines() if ln.strip()]
    filtered: List[str] = []
    filler_prefixes = (
        "hurmatli rahbar",
        "hurmatli klinika",
        "quyida ",
        "klinika faoliyati bo'yicha",
        "ma'lumotlar bazasiga ko'ra",
        "xulosa qilib aytganda",
        "agar qo'shimcha savol",
        "savolingiz bo'lsa",
    )
    for ln in lines:
        low = re.sub(r"<[^>]+>|\*", "", ln).strip().lower()
        if any(low.startswith(p) for p in filler_prefixes) and "xo'jayin" not in low and "хўжайин" not in low and len(low) < 95:
            continue
        filtered.append(ln)

    final_lines = (filtered or lines)[:9]
    return "\n".join(final_lines)


def _short_complaint_label(cat: str) -> str:
    low = cat.lower()
    if any(k in low for k in ["og'ri", "pulpit", "kanal", "оғри", "болит", "пульпит"]):
        return "Tish og‘rig‘i / Kanal"
    if "implant" in low or "имплант" in low:
        return "Implantatsiya"
    if any(k in low for k in ["kariyes", "plomba", "кариес", "пломб"]):
        return "Plomba / Kariyes"
    if any(k in low for k in ["breket", "ortodont", "брекет", "ортодонт"]):
        return "Breket tizimi"
    if any(k in low for k in ["tozala", "airflow", "oqartir", "чистк", "отбел"]):
        return "AirFlow tozalash va oqartirish"
    if any(k in low for k in ["koronka", "vinir", "ortoped", "коронк", "винир"]):
        return "Zirkon koronka / Vinir"
    return cat


def _build_proactive_lead_pitch(ctx: Dict[str, Any], context_type: str = "general", target_slot: str = "") -> str:
    """
    Generates a concrete, data-backed proactive next step referencing real unbooked leads
    from the SQLite `leads` table so every Xo'jayin reply ends with an actionable business initiative.
    """
    unbooked = ctx.get("unbooked_leads") or []
    unbooked_count = len(unbooked)

    if unbooked:
        top_lead = unbooked[0]
        lead_name = top_lead.get("patient_name") or "Bemor"
        lead_service = _short_complaint_label(top_lead.get("interested_service") or "stomatologik ko‘rik")
        lead_phone = top_lead.get("patient_phone") or ""
        phone_tag = f" ({lead_phone})" if lead_phone else ""

        if context_type == "slots":
            slot_hint = f" ({target_slot})" if target_slot else ""
            if unbooked_count >= 2:
                second_lead = unbooked[1]
                s_srv = _short_complaint_label(second_lead.get("interested_service") or "ko‘rik")
                return (
                    f"🚀 <b>Keyingi qadam, Xo'jayin:</b> Bazadagi {unbooked_count} ta yozilmagan liddan biri <b>{lead_name}</b>{phone_tag} "
                    f"«{lead_service}» bo‘yicha, yana biri «{s_srv}» bo‘yicha yozgan edi — ularga shu bo‘sh vaqtga{slot_hint} "
                    f"maxsus taklif yuborib, qabulga yozib qo‘yaylikmi?"
                )
            return (
                f"🚀 <b>Keyingi qadam, Xo'jayin:</b> Bazada <b>{lead_name}</b>{phone_tag} «{lead_service}» bo‘yicha qiziqib hali yozilmagan ekan — "
                f"shu bo‘sh o‘ringa{slot_hint} 15 daqiqalik bepul 3D ko‘rik taklif qilib yozib qo‘yaylikmi?"
            )

        if context_type == "marketing":
            return (
                f"🚀 <b>Keyingi qadam, Xo'jayin:</b> Hozir bazamizda qabulga yozilmay turgan <b>{unbooked_count} ta tayyor lid</b> bor "
                f"(masalan, <b>{lead_name}</b>{phone_tag} — «{lead_service}» bo‘yicha). Ularga bugun kechgacha amal qiluvchi "
                f"maxsus aksiya xabarini chiqarib, qabulga yozishni boshlaylikmi?"
            )

        return (
            f"🚀 <b>Keyingi qadam, Xo'jayin:</b> Bazadagi {unbooked_count} ta yozilmagan liddan biri <b>{lead_name}</b>{phone_tag} "
            f"«{lead_service}» bo‘yicha murojaat qilgan edi — unga bugun qayta bog‘lanib, yaqin bo‘sh soatga yozib qo‘yaylikmi?"
        )

    return (
        "🚀 <b>Keyingi qadam, Xo'jayin:</b> Oldingi bemorlar bazasiga «Bepul 3D ko‘rik + AirFlow tozalashga 20% chegirma» "
        "retargeting xabarini yuborib, bo‘sh soatlarni to‘ldiraylikmi?"
    )


def _build_admin_copilot_fallback_reply(admin_message: str, ctx: Dict[str, Any], lang: str = "uz_lat") -> str:
    """
    MODULE 3: Dedicated Executive Assistant ("XO'JAYIN" Persona) fallback engine grounded in live SQLite data.
    Never repeats a rigid boilerplate block; tailors the response strictly to the owner's intent.
    """
    q = (admin_message or "").lower()
    today = ctx["today"]
    tomorrow = ctx["tomorrow"]
    today_appts = ctx["today_appointments"]
    tomorrow_appts = ctx["tomorrow_appointments"]
    all_appts = ctx["active_appointments"]
    sorted_complaints = ctx["sorted_complaints"]
    doctor_schedule = ctx["doctor_schedule"]
    services = ctx["services"]
    unbooked_leads = ctx.get("unbooked_leads") or []
    stats = ctx["stats"]

    target_date = tomorrow if ("ertaga" in q or "завтра" in q or "эртага" in q) else (ctx["queried_date"] or today)
    target_date_label = (
        f"Ertaga ({tomorrow})"
        if target_date == tomorrow
        else (f"Bugun ({today})" if target_date == today else target_date)
    )

    # Check if a specific doctor is mentioned
    matched_doc_name = None
    for d_name in doctor_schedule.keys():
        short_tokens = [
            t.lower()
            for t in re.findall(r"[A-Za-zА-Яа-яЎўҚқҒғҲҳ]+", d_name)
            if len(t) > 2 and t.lower() != "dr"
        ]
        if any(tok in q for tok in short_tokens):
            matched_doc_name = d_name
            break

    time_match = re.search(r"\b(\d{1,2}:\d{2})\b", q) or re.search(r"soat\s*(\d{1,2})\b", q)
    asked_time = None
    if time_match:
        raw_t = time_match.group(1)
        asked_time = raw_t.zfill(5) if ":" in raw_t else f"{raw_t.zfill(2)}:00"

    # INTENT 1: Free slots / open capacity query (e.g. "Ertaga nechta bo'sh o'rin bor?", "Bugun bo'sh vaqtlar bormi?")
    is_free_slots_query = any(
        phrase in q
        for phrase in [
            "bo'sh o'rin",
            "bosh orin",
            "bo‘sh o‘rin",
            "nechta bo'sh",
            "nechta bosh",
            "nechta bo‘sh",
            "bo'sh soat",
            "bosh soat",
            "bo‘sh soat",
            "bo'sh vaqt",
            "bosh vaqt",
            "bo‘sh vaqt",
            "bo'sh joy",
            "bosh joy",
            "свободн",
            "бўш ўрин",
            "бўш вақт",
        ]
    )

    if is_free_slots_query and not matched_doc_name:
        total_free_on_date = 0
        doc_lines: List[str] = []
        first_available_slot = ""
        for d_name, d_info in doctor_schedule.items():
            day_sched = d_info["dates"].get(target_date, {"free_slots": [], "booked_appointments": []})
            free_list = day_sched["free_slots"]
            total_free_on_date += len(free_list)
            if free_list and not first_available_slot:
                first_available_slot = f"{d_name} soat {free_list[0]}"
            free_preview = ", ".join(free_list) if free_list else "Barcha soatlar to‘lgan"
            doc_lines.append(
                f"• <b>{d_name}</b> ({d_info['specialty']}): <b>{len(free_list)} ta bo‘sh o‘rin</b> — {free_preview}"
            )

        action_line = (
            f"💡 <b>Taklif, Xo'jayin:</b> Ushbu {total_free_on_date} ta bo‘sh o‘rinni to‘ldirish uchun "
            f"narx so‘rab yozilmagan {len(unbooked_leads)} ta lidga «15 daqiqalik bepul 3D ko‘rik» xabarini yuborishni tavsiya qilaman."
        )
        proactive_line = _build_proactive_lead_pitch(ctx, context_type="slots", target_slot=first_available_slot)
        return (
            f"Xo'p bo'ladi, Xo'jayin! 📅 <b>{target_date_label} klinikada jami {total_free_on_date} ta bo‘sh o‘rin mavjud:</b>\n"
            + "\n".join(doc_lines)
            + f"\n{action_line}\n{proactive_line}"
        )

    # INTENT 2: Marketing, Leads, Conversion, Sales & Revenue growth strategy
    is_strategy_or_conversion_query = any(
        k in q
        for k in [
            "lid",
            "konversiya",
            "100%",
            "ko'paytir",
            "kopaytir",
            "ko‘paytir",
            "oshir",
            "tavsiya",
            "marketing",
            "reklama",
            "sotuv",
            "daromad",
            "foyda",
            "strategiya",
            "rivoj",
            "jalb",
            "taklif",
            "offer",
            "лид",
            "конверс",
            "ошир",
        ]
    )
    if is_strategy_or_conversion_query:
        unbooked_names = [
            f"{l.get('patient_name')} ({_short_complaint_label(l.get('interested_service') or 'ko‘rik')})"
            for l in unbooked_leads[:3]
        ]
        unbooked_example = ", ".join(unbooked_names) if unbooked_names else "narx so‘ragan mijozlar"
        return (
            f"Buyuring, Xo'jayin! 🎯 <b>Lidlarni oshirish va konversiyani maksimal darajaga chiqarish bo‘yicha 3 ta aniq amaliy harakat:</b>\n"
            f"1. <b>«Issiq» lidlarni 15 daqiqada qayta ushlash (Retargeting):</b> Bazada narx so‘rab hali yozilmagan <b>{len(unbooked_leads)} ta lid</b> ({unbooked_example}) turibdi. Ularga quruq narx emas, «Ertaga 11:30 yoki 16:00 da 15 daqiqalik bepul 3D ko‘rik» taklifini yuboramiz.\n"
            f"2. <b>Past to‘siqli kirish (Low-Barrier Offer):</b> Implant va vinir so‘raganlarga chatda katta narx aytib cho‘chitmasdan, avval shifokor ko‘rigiga olib kelib, joyida 0% muddatli to‘lov (3–6 oy) bilan yopamiz.\n"
            f"3. <b>No-show (kelmaslik) ni 0% ga tushirish:</b> Qabuldan 1–2 soat oldin avtomatik Telegram + SMS tasdiq yuborish yoqilgan.\n"
            + _build_proactive_lead_pitch(ctx, context_type="marketing")
        )

    # INTENT 3: Specific Doctor or Specific Time availability check
    if matched_doc_name or "bo'shmi" in q or "boshmi" in q or "bo‘shmi" in q or "bandmi" in q or (asked_time and "dr" in q):
        doc_name = matched_doc_name or list(doctor_schedule.keys())[0]
        doc_info = doctor_schedule[doc_name]
        day_sched = doc_info["dates"].get(
            target_date, {"booked_appointments": [], "free_slots": [], "standard_slots": []}
        )
        booked_list = day_sched["booked_appointments"]
        free_slots = day_sched["free_slots"]
        free_str = ", ".join(free_slots) if free_slots else "Barcha soatlar band"

        if asked_time:
            conflict = next((b for b in booked_list if b["time"] == asked_time), None)
            if conflict:
                next_free = free_slots[0] if free_slots else "keyingi kun 09:00"
                return (
                    f"Xo'jayin, ❌ <b>{doc_name} ({target_date_label}, soat {asked_time}) — BAND:</b> {conflict['patient_name']} ({conflict['patient_phone']}, {conflict['complaint']}).\n"
                    f"✅ <b>Shu kundagi bo‘sh soatlar ({len(free_slots)} ta):</b> {free_str}\n"
                    + _build_proactive_lead_pitch(ctx, context_type="slots", target_slot=f"{doc_name} soat {next_free}")
                )
            return (
                f"Xo'jayin, ✅ <b>{doc_name} ({target_date_label}, soat {asked_time}) — BO‘SH!</b>\n"
                f"👨‍⚕️ Shifokorning shu kundagi boshqa bo‘sh vaqtlari: {free_str} (band qabullar: {len(booked_list)} ta).\n"
                + _build_proactive_lead_pitch(ctx, context_type="slots", target_slot=f"{doc_name} soat {asked_time}")
            )

        booked_summary = (
            ", ".join([f"{b['time']} ({b['patient_name']})" for b in booked_list[:4]])
            if booked_list
            else "Hozircha band qabul yo‘q"
        )
        next_free = free_slots[0] if free_slots else ""
        return (
            f"Xo'p bo'ladi, Xo'jayin! 👨‍⚕️ <b>{doc_name} ({doc_info['specialty']}) — {target_date_label} jadvali:</b>\n"
            f"• <b>Band soatlar ({len(booked_list)} ta):</b> {booked_summary}\n"
            f"• <b>Bo‘sh soatlar ({len(free_slots)} ta):</b> {free_str}\n"
            + _build_proactive_lead_pitch(
                ctx,
                context_type="slots",
                target_slot=f"{doc_name} soat {next_free}" if next_free else doc_name,
            )
        )

    # INTENT 4: Services & Pricing / High-margin revenue check
    if any(k in q for k in ["narx", "xizmat", "pray", "price", "chek", "implant", "breket", "koronka", "oqartir"]):
        top_services = [
            f"• <b>{s['name_uz']}</b> — {s['starting_price_uzs']:,} so‘mdan ({s['warranty']} kafolat)".replace(",", " ")
            for s in services[:4]
        ]
        return (
            "Buyuring, Xo'jayin! 💰 <b>Klinikamizning asosiy xizmatlari va joriy pray-listi:</b>\n"
            + "\n".join(top_services)
            + "\n💡 <b>Tavsiya:</b> O‘rtacha chekni oshirish uchun har bir terapevtik bemorga AirFlow tozalashni (-20% paketda) qo‘shib taklif qilamiz.\n"
            + _build_proactive_lead_pitch(ctx, context_type="general")
        )

    # INTENT 5: Appointments / Patients list for Tomorrow or Today
    if "ertaga" in q and any(k in q for k in ["qabul", "bemor", "nechta", "jadval", "kim"]):
        if not tomorrow_appts:
            return (
                f"Assalomu alaykum, Xo'jayin! 📅 <b>Ertaga ({tomorrow}) hozircha tasdiqlangan qabul yo‘q</b> (jami {stats['tomorrow_free_slots']} ta shifokor sloti bo‘sh).\n"
                + _build_proactive_lead_pitch(ctx, context_type="slots", target_slot="ertaga soat 11:30")
            )
        bullets = [
            f"• <b>{a['appointment_time']}</b> — {a['patient_name']} ({a['patient_phone']}) | {a['doctor_name']} | {_short_complaint_label(a['complaint'] or a['service_name'])}"
            for a in tomorrow_appts[:5]
        ]
        return (
            f"Xo'p bo'ladi, Xo'jayin! 📅 <b>Ertangi qabullar ro‘yxati ({tomorrow} — {len(tomorrow_appts)} ta bemor, yana {stats['tomorrow_free_slots']} ta bo‘sh o‘rin bor):</b>\n"
            + "\n".join(bullets)
            + "\n"
            + _build_proactive_lead_pitch(ctx, context_type="slots", target_slot="ertangi bo‘sh soatlar")
        )

    if any(k in q for k in ["bugun", "qabul", "bemor", "jadval", "ro'yxat", "royxat", "kimlar"]):
        target_list = today_appts if today_appts else all_appts[:4]
        label = f"Bugungi qabullar ({today}): {len(today_appts)} ta" if today_appts else f"Yaqin tasdiqlangan qabullar ({len(all_appts)} ta)"
        bullets = [
            f"• <b>{'' if today_appts else a['appointment_date'] + ' '}{a['appointment_time']}</b> — {a['patient_name']} ({a['patient_phone']}) | {a['doctor_name']} ({_short_complaint_label(a['complaint'] or a['service_name'])})"
            for a in target_list[:4]
        ]
        return (
            f"Buyuring, Xo'jayin! 📋 <b>{label} (Bugungi bo‘sh o‘rinlar: {stats['today_free_slots']} ta):</b>\n"
            + "\n".join(bullets)
            + "\n"
            + _build_proactive_lead_pitch(ctx, context_type="slots", target_slot="bugungi bo‘sh soatlar")
        )

    # INTENT 6: General Executive Assistant greeting & snapshot
    total_comp = sum(c for _, c in sorted_complaints) or 1
    top_cat, top_cnt = sorted_complaints[0] if sorted_complaints else ("Tish og‘rig‘i", 1)
    top_share = round((top_cnt / total_comp) * 100)
    return (
        f"Assalomu alaykum, Xo'jayin! ⚡ Bugun klinikamizda <b>{stats['today_booked_count']} ta</b> qabul (ertaga <b>{stats['tomorrow_booked_count']} ta</b>), "
        f"jami faol yozuvlar <b>{stats['total_booked']} ta</b> va hali qabulga yozilmagan «issiq» lidlar <b>{len(unbooked_leads)} ta</b>.\n"
        f"📈 Murojaatlarning <b>{top_share}%</b> qismi «{_short_complaint_label(top_cat)}» bo‘yicha; ertaga shifokorlarda jami <b>{stats['tomorrow_free_slots']} ta bo‘sh o‘rin</b> bor.\n"
        + _build_proactive_lead_pitch(ctx, context_type="general")
    )


def _execute_universal_admin_command(
    admin_message: str,
    ctx: Dict[str, Any],
    lang: str = "uz_lat",
) -> Optional[Dict[str, Any]]:
    """
    UNIVERSAL CLINIC CONTROLLER:
    Detects and executes operational management commands from the Clinic Owner ('Xo'jayin')
    across all 5 Universal Tool categories:
    1) Schedule & Slots Control (`block_slots` / `block_doctor_schedule`, `unblock_slots`)
    2) Reschedule & Direct Patient Alerts (`reschedule_patients` / `reschedule_affected_patients`)
    3) Single Appointment Management (`cancel_appointment`, `move_appointment`)
    4) Pricing & Services (`update_service_price`)
    5) Broadcast Engine (`broadcast_to_patients`)
    """
    raw = (admin_message or "").strip()
    q = raw.lower()
    today = ctx["today"]
    tomorrow = ctx["tomorrow"]
    doctor_schedule = ctx["doctor_schedule"]
    active_appts = ctx["active_appointments"]
    services = ctx["services"]

    # Determine target date ('ertaga', 'bugun', 'ertadan keyin', or YYYY-MM-DD)
    if any(k in q for k in ["ertadan keyin", "indin", "послезавтра", "эртадан кейин"]):
        target_date = (datetime.utcnow() + timedelta(days=2)).strftime("%Y-%m-%d")
        date_word = f"ertadan keyingi ({target_date})"
    elif any(k in q for k in ["ertaga", "ertangi", "завтра", "эртага", "эртанги"]):
        target_date = tomorrow
        date_word = f"ertangi ({tomorrow})"
    elif any(k in q for k in ["bugun", "bugungi", "сегодня", "бугун"]):
        target_date = today
        date_word = f"bugungi ({today})"
    elif ctx.get("queried_date"):
        target_date = ctx["queried_date"]
        date_word = f"({target_date})"
    else:
        target_date = tomorrow
        date_word = f"ertangi ({tomorrow})"

    # Detect matched doctor if any
    matched_doc = None
    for d_name in doctor_schedule.keys():
        tokens = [
            t.lower()
            for t in re.findall(r"[A-Za-zА-Яа-яЎўҚқҒғҲҳ]+", d_name)
            if len(t) > 2 and t.lower() != "dr"
        ]
        if any(tok in q for tok in tokens):
            matched_doc = d_name
            break
    if not matched_doc:
        for cyr_k, canon_d in [
            ("сардор", "Dr. Sardor Rahimov"),
            ("малика", "Dr. Malika Karimova"),
            ("тимур", "Dr. Timur Aliyev"),
            ("нилуфар", "Dr. Nilufar Rustamova"),
        ]:
            if cyr_k in q:
                matched_doc = canon_d
                break

    # -----------------------------------------------------------------------
    # 1B. UNBLOCK SLOTS (`unblock_slots`)
    # -----------------------------------------------------------------------
    if any(
        k in q
        for k in [
            "qayta och",
            "ochib qo'y",
            "ochib qoy",
            "ochib ber",
            "blokni och",
            "jadvalini och",
            "joylarni och",
            "unblock",
            "разблокир",
            "открой",
            "қайта оч",
        ]
    ):
        doc_target = matched_doc or "all"
        t_match = re.search(r"\b(\d{1,2}:\d{2})\b", q)
        time_arg = t_match.group(1) if t_match else None
        unblock_res = unblock_slots(doctor_name=doc_target, date=target_date, time=time_arg)
        doc_label = matched_doc or "Barcha shifokorlar"
        time_label = f" (soat {time_arg})" if time_arg else ""
        reply = (
            f"Xo‘p bo‘ladi, Xo‘jayin! 🔓 <b>{doc_label}</b>ning {date_word}{time_label} qabullari qayta ochildi. "
            f"Endi Bemorlar boti (@dentai_1bot) ushbu vaqtlarga yangi bemorlarni yozishni davom ettiradi."
        )
        return {
            "reply": reply,
            "tool_calls": [{"name": "unblock_slots", "result": unblock_res}],
        }

    # -----------------------------------------------------------------------
    # 4. UPDATE SERVICE PRICE (`update_service_price`)
    # -----------------------------------------------------------------------
    service_keywords = [
        "plomba",
        "kariyes",
        "karies",
        "implant",
        "osstem",
        "straumann",
        "breket",
        "ortodont",
        "tozalash",
        "airflow",
        "gigiyena",
        "oqartirish",
        "zoom",
        "koronka",
        "zirkon",
        "vinir",
        "kanal",
        "pulpit",
        "пломб",
        "кариес",
        "имплант",
        "брекет",
        "чистк",
        "отбел",
        "коронк",
        "винир",
    ]
    has_service_kw = any(sk in q for sk in service_keywords)
    is_price_change_cmd = has_service_kw and any(
        pk in q
        for pk in [
            "narxini",
            "narxni",
            "so'm qil",
            "som qil",
            "so‘m qil",
            "ming qil",
            "million qil",
            "oshir",
            "tushir",
            "o'zgartir",
            "ozgartir",
            "qil",
            "цену",
            "стоимость",
            "нархини",
        ]
    ) and "?" not in q

    if is_price_change_cmd:
        matched_srv_kw = next((sk for sk in service_keywords if sk in q), "plomba")
        new_price_val = None

        # Parse formats like "300 000", "300000", "3 500 000", "300 ming", "3.5 million"
        million_match = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:million|mln|миллион|млн)", q)
        ming_match = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:ming|минг|тыс)", q)
        spaced_num_match = re.search(r"(\d{1,3}(?:[\s_.,]\d{3})+)", raw)
        plain_num_match = re.search(r"\b(\d{5,8})\b", raw)

        if million_match:
            new_price_val = int(float(million_match.group(1).replace(",", ".")) * 1_000_000)
        elif ming_match:
            new_price_val = int(float(ming_match.group(1).replace(",", ".")) * 1_000)
        elif spaced_num_match:
            digits = re.sub(r"\D", "", spaced_num_match.group(1))
            if digits:
                new_price_val = int(digits)
        elif plain_num_match:
            new_price_val = int(plain_num_match.group(1))
        else:
            # If owner said "Implant narxini oshir" or "tushir" without an explicit number, adjust by 10%
            for s in services:
                if matched_srv_kw in f"{s['name_uz']} {s['category']}".lower():
                    cur_p = int(s["starting_price_uzs"]) or 350000
                    if "tushir" in q or "kamaytir" in q:
                        new_price_val = int(round((cur_p * 0.9) / 10000) * 10000)
                    else:
                        new_price_val = int(round((cur_p * 1.1) / 10000) * 10000)
                    break

        if new_price_val and new_price_val > 0:
            price_res = update_service_price(service_name=matched_srv_kw, new_price=new_price_val)
            old_fmt = f"{price_res.get('old_price_uzs', 0):,}".replace(",", " ")
            new_fmt = f"{price_res.get('new_price_uzs', new_price_val):,}".replace(",", " ")
            srv_title = price_res.get("service_name") or matched_srv_kw.title()
            reply = (
                f"Xo‘p bo‘ladi, Xo‘jayin! 💰 <b>«{srv_title}»</b> xizmati boshlang‘ich narxi {old_fmt} so‘mdan "
                f"<b>{new_fmt} so‘m</b>ga o‘zgartirildi.\n"
                f"✅ Bemorlar boti (@dentai_1bot) shu zahotiyoq yangi narx bo‘yicha konsultatsiya berishga o‘tdi."
            )
            return {
                "reply": reply,
                "tool_calls": [{"name": "update_service_price", "result": price_res}],
            }

    # -----------------------------------------------------------------------
    # 5. BROADCAST ENGINE (`broadcast_to_patients`)
    # -----------------------------------------------------------------------
    is_broadcast_cmd = any(
        bk in q
        for bk in [
            "ommaviy xabar",
            "barcha bemorlarga",
            "hamma bemorlarga",
            "mijozlarga xabar",
            "barchaga xabar",
            "aksiya yubor",
            "e'lon yubor",
            "elon yubor",
            "broadcast",
            "rassilka",
            "рассылк",
            "барча беморларга",
        ]
    )
    if is_broadcast_cmd:
        colon_parts = raw.split(":", 1)
        if len(colon_parts) == 2 and len(colon_parts[1].strip()) > 5:
            msg_body = colon_parts[1].strip()
        else:
            msg_body = (
                "Orzu Stom Clinic’da maxsus aksiya! Ushbu haftada 15 daqiqalik 3D ko‘rik BEPUL va "
                "AirFlow professional tish tozalashga 20% chegirma. Qabulga yozilish uchun javob yozing!"
            )
        target_aud = "tomorrow" if "ertaga" in q else ("today" if "bugun" in q else "all")
        bc_res = broadcast_to_patients(message_text=msg_body, target=target_aud)
        rec_cnt = max(bc_res.get("recipients_count", 0), len(ctx.get("leads") or []))
        reply = (
            f"Xo‘p bo‘ladi, Xo‘jayin! 📣 Klinika nomidan ommaviy xabarnoma bazadagi <b>{rec_cnt} ta bemorga</b> "
            f"Bemorlar boti orqali tarqatildi.\n"
            f"💬 <b>Yuborilgan matn:</b> <i>«{msg_body}»</i>"
        )
        return {
            "reply": reply,
            "tool_calls": [{"name": "broadcast_to_patients", "result": bc_res}],
        }

    # -----------------------------------------------------------------------
    # 3. SINGLE APPOINTMENT MANAGEMENT (`cancel_appointment` / `move_appointment`)
    # -----------------------------------------------------------------------
    matched_appt = None
    id_match = re.search(r"(?:id|#)\s*(\d+)\b", q)
    if id_match:
        aid = int(id_match.group(1))
        matched_appt = next((a for a in active_appts if int(a["id"]) == aid), None)
    if not matched_appt:
        for a in active_appts:
            p_name = (a.get("patient_name") or "").strip()
            p_tokens = [t.lower() for t in p_name.split() if len(t) > 2]
            if p_tokens and any(tok in q for tok in p_tokens):
                matched_appt = a
                break

    if matched_appt and "?" not in q:
        if any(ck in q for ck in ["bekor qil", "o'chir", "ochir", "otmen", "отмени", "бекор қил"]):
            c_res = cancel_appointment(
                appointment_id=int(matched_appt["id"]),
                reason="Klinika jadvali o'zgarganligi sababli",
            )
            reply = (
                f"Xo‘p bo‘ladi, Xo‘jayin! ❌ Bemor <b>{matched_appt['patient_name']}</b> ({matched_appt['patient_phone']}) ning "
                f"{matched_appt['appointment_date']} soat {matched_appt['appointment_time']} dagi ({matched_appt['doctor_name']}) qabuli bekor qilindi "
                f"va bemorga bot orqali xushmuomala tushuntirish xabari yuborildi."
            )
            return {
                "reply": reply,
                "tool_calls": [{"name": "cancel_appointment", "result": c_res}],
            }

        if any(mk in q for mk in ["ko'chir", "kochir", "ko‘chir", "o'tkaz", "otkaz", "перенеси", "кўчир"]):
            mv_res = move_appointment(appointment_id=int(matched_appt["id"]), new_datetime=raw)
            reply = (
                f"Xo‘p bo‘ladi, Xo‘jayin! 🔄 Bemor <b>{matched_appt['patient_name']}</b> ({matched_appt['patient_phone']}) ning qabuli "
                f"<b>{mv_res.get('new_date')} soat {mv_res.get('new_time')}</b> ga ko‘chirildi va bemorga tasdiqlash tugmalari bilan xabar yuborildi."
            )
            return {
                "reply": reply,
                "tool_calls": [{"name": "move_appointment", "result": mv_res}],
            }

    # -----------------------------------------------------------------------
    # 1 & 2. SCHEDULE BLOCKING + AUTOMATIC PATIENT RESCHEDULING
    # (`block_slots` / `block_doctor_schedule` + `reschedule_patients` / `reschedule_affected_patients`)
    # -----------------------------------------------------------------------
    is_question = "?" in q or any(qk in q for qk in ["bo'shmi", "boshmi", "bo‘shmi", "bandmi", "nechta", "kimlar bor"])
    block_triggers = [
        "ishlamaydi",
        "ishga chiqmaydi",
        "chiqmaydi",
        "qabul qilmaydi",
        "qabul o'tkazmaydi",
        "qabul otkazmaydi",
        "qabul o‘tkazmaydi",
        "band",
        "vaqti yo'q",
        "vaqti yoq",
        "vaqti yo‘q",
        "bo'lmaydi",
        "bolmaydi",
        "bo‘lmaydi",
        "kela olmaydi",
        "ketdi",
        "ta'til",
        "tatil",
        "kasal",
        "joylarni yop",
        "qabullarni yop",
        "qabulini yop",
        "jadvalini yop",
        "yopib qo'y",
        "yopib qoy",
        "yopib tashla",
        "blokla",
        "не работает",
        "не принимает",
        "занят",
        "закрой",
        "ишламайди",
        "қабул қилмайди",
        "банд",
        "ёп",
    ]
    is_block_cmd = (not is_question) and any(bt in q for bt in block_triggers)

    if is_block_cmd:
        doc_for_block = matched_doc or "all"
        start_t: Optional[str] = None
        end_t: Optional[str] = None

        # Check for afternoon / time-range expressions (e.g. "soat 14:00 dan keyin", "tushlikdan keyin")
        range_match = re.search(r"(\d{1,2}(?::\d{2})?)\s*dan\s*(\d{1,2}(?::\d{2})?)\s*gacha", q)
        after_match = re.search(r"(?:soat\s*)?(\d{1,2}(?::\d{2})?)\s*dan\s*(?:keyin|boshlab)", q)
        if range_match:
            r1, r2 = range_match.group(1), range_match.group(2)
            start_t = r1.zfill(5) if ":" in r1 else f"{int(r1):02d}:00"
            end_t = r2.zfill(5) if ":" in r2 else f"{int(r2):02d}:00"
        elif after_match:
            r1 = after_match.group(1)
            start_t = r1.zfill(5) if ":" in r1 else f"{int(r1):02d}:00"
            end_t = "23:59"
        elif any(tk in q for tk in ["tushlikdan keyin", "obeddan keyin", "после обеда", "тушликдан кейин"]):
            start_t = "13:00"
            end_t = "23:59"

        try:
            dt_obj = datetime.strptime(target_date, "%Y-%m-%d")
            suggested_next_date = (dt_obj + timedelta(days=1)).strftime("%Y-%m-%d")
        except Exception:
            suggested_next_date = (datetime.utcnow() + timedelta(days=2)).strftime("%Y-%m-%d")

        if start_t:
            block_res = block_slots(
                doctor_name=doc_for_block,
                date=target_date,
                start_time=start_t,
                end_time=end_t,
                reason=raw,
            )
            resched_res = reschedule_patients(
                doctor_name=doc_for_block,
                date=target_date,
                start_time=start_t,
                end_time=end_t,
                new_date=suggested_next_date,
            )
        else:
            block_res = block_doctor_schedule(
                doctor_name=doc_for_block,
                date=target_date,
                reason=raw,
            )
            resched_res = reschedule_affected_patients(
                doctor_name=doc_for_block,
                date=target_date,
                suggested_date=suggested_next_date,
            )

        affected_count = int(resched_res.get("affected_count", 0))
        doc_display = matched_doc if matched_doc else "Barcha shifokorlar"

        if start_t:
            reply = (
                f"Xo‘p bo‘ladi, Xo‘jayin! <b>{doc_display}</b>ning {date_word} soat <b>{start_t}</b> dan keyingi qabullari to‘liq yopildi. "
                f"Shu vaqtga yozilgan <b>{affected_count} ta</b> bemorga yangi sanaga ({suggested_next_date}) ko‘chirish taklifi bilan "
                f"ogohlantirish xabari yuborildi. Ular javob bergach, sizga bildirishnoma beraman."
            )
        else:
            reply = (
                f"Xo‘jayin, <b>{doc_display}</b>ning {date_word} qabullari to‘liq yopildi. "
                f"Yozilgan <b>{affected_count} ta</b> bemorga ko‘chirish taklifi bilan ogohlantirish xabari yuborildi. "
                f"Ular javob bergach, sizga bildirishnoma beraman."
            )

        return {
            "reply": reply,
            "tool_calls": [
                {"name": "block_doctor_schedule" if not start_t else "block_slots", "result": block_res},
                {"name": "reschedule_affected_patients" if not start_t else "reschedule_patients", "result": resched_res},
            ],
        }

    return None


def process_admin_copilot_message(
    chat_id: str,
    admin_message: str,
    admin_name: str = "Xo'jayin",
) -> Dict[str, Any]:
    """
    UNIVERSAL CLINIC CONTROLLER & AI EXECUTIVE ASSISTANT ("XO'JAYIN" Persona) for Admin Bot (#2).
    1. Executes operational commands (blocking/unblocking doctor schedules, rescheduling patients with
       inline buttons on Patient Bot, single appointment cancel/move, updating service prices, broadcasting).
    2. Dynamically analyzes live SQLite clinic data for business/slot/marketing questions.
    """
    session_id = f"admin_{chat_id}"
    lang = get_admin_language(chat_id) or "uz_lat"
    prior_history = get_recent_chat_history(session_id, limit=8)
    ctx = build_admin_copilot_context(admin_message)

    save_chat_message(
        session_id=session_id,
        sender="user",
        message=admin_message,
        language=lang,
        tool_calls_json="[]",
        is_voice=0,
    )

    # 0. Check DentAI Enterprise V3 C2 command engine (`execute_admin_command` in `app/admin_commands.py`)
    c2_res = execute_admin_command(
        clinic_id="1",
        admin_telegram_id=int(chat_id) if str(chat_id).lstrip("-").isdigit() else 0,
        command_text=admin_message,
    )
    if c2_res.get("ok") and c2_res.get("reply"):
        reply_text = c2_res["reply"]
        t_calls = [{"name": "execute_admin_command", "result": c2_res}]
        updated_ctx = build_admin_copilot_context(admin_message)
        save_chat_message(
            session_id=session_id,
            sender="assistant",
            message=reply_text,
            language=lang,
            tool_calls_json=json.dumps(t_calls, ensure_ascii=False),
            is_voice=0,
        )
        return {
            "reply": reply_text,
            "mode": "c2_admin_command",
            "tool_calls": t_calls,
            "stats": updated_ctx["stats"],
        }

    # First check if the owner gave a direct operational control command (guaranteed real DB + Patient Bot execution)
    op_result = _execute_universal_admin_command(admin_message, ctx, lang=lang)
    if op_result:
        reply_text = op_result["reply"]
        t_calls = op_result.get("tool_calls", [])
        updated_ctx = build_admin_copilot_context(admin_message)
        save_chat_message(
            session_id=session_id,
            sender="assistant",
            message=reply_text,
            language=lang,
            tool_calls_json=json.dumps(t_calls, ensure_ascii=False),
            is_voice=0,
        )
        return {
            "reply": reply_text,
            "mode": "universal_controller",
            "tool_calls": t_calls,
            "stats": updated_ctx["stats"],
        }

    today_appts_text = (
        "\n".join(
            [
                f"  - [ID #{a['id']} | {a['appointment_time']}] {a['patient_name']} ({a['patient_phone']}) | {a['doctor_name']} | {a['complaint'] or a['service_name']}"
                for a in ctx["today_appointments"]
            ]
        )
        or "  - Bugun qabul yo'q."
    )

    tomorrow_appts_text = (
        "\n".join(
            [
                f"  - [ID #{a['id']} | {a['appointment_time']}] {a['patient_name']} ({a['patient_phone']}) | {a['doctor_name']} | {a['complaint'] or a['service_name']}"
                for a in ctx["tomorrow_appointments"]
            ]
        )
        or "  - Ertaga qabul yo'q."
    )

    all_appts_text = (
        "\n".join(
            [
                f"  - [ID #{a['id']} | {a['appointment_date']} {a['appointment_time']}] {a['patient_name']} ({a['patient_phone']}) | {a['doctor_name']} | {a['complaint'] or a['service_name']}"
                for a in ctx["active_appointments"][:15]
            ]
        )
        or "  - Faol qabullar yo'q."
    )

    unbooked_leads_text = (
        "\n".join(
            [
                f"  - {l.get('patient_name')} ({l.get('patient_phone') or 'tel kiritilmagan'}) | Qiziqqan xizmati: {l.get('interested_service')} | Narx so'raganmi: {'Ha' if l.get('asked_price') else 'Yoq'} | Oxirgi xabari: \"{l.get('last_message')}\""
                for l in (ctx.get("unbooked_leads") or [])[:10]
            ]
        )
        or "  - Hozircha yozilmagan lidlar yo'q."
    )

    services_text = "\n".join(
        [
            f"  - {s['name_uz']} ({s['category']}): {s['starting_price_uzs']:,} UZS ({s['duration_min']} daq, kafolat: {s['warranty']})".replace(",", " ")
            for s in ctx["services"]
        ]
    )

    total_comp = sum(c for _, c in ctx["sorted_complaints"]) or 1
    complaints_summary_text = (
        ", ".join(
            [
                f"{_short_complaint_label(cat)}: {count} ta ({round((count / total_comp) * 100)}%)"
                for cat, count in ctx["sorted_complaints"][:5]
            ]
        )
        or "Ma'lumot yo'q"
    )

    doctor_schedule_lines: List[str] = []
    for d_name, d_data in ctx["doctor_schedule"].items():
        for dt, dt_info in d_data["dates"].items():
            booked_str = (
                ", ".join([f"{b['time']} ({b['patient_name']})" for b in dt_info["booked_appointments"]])
                if dt_info["booked_appointments"]
                else "Band vaqt yo'q"
            )
            free_str = ", ".join(dt_info["free_slots"]) if dt_info["free_slots"] else "Bo'sh vaqt yo'q (Yopilgan)"
            doctor_schedule_lines.append(
                f"  - {d_name} ({d_data['specialty']}) [{dt}]: BAND ({len(dt_info['booked_appointments'])} ta)=[{booked_str}] | BO'SH ({len(dt_info['free_slots'])} ta)=[{free_str}]"
            )
    doctors_schedule_text = "\n".join(doctor_schedule_lines)

    lang_rule = {
        "uz_lat": "Respond in Uzbek Latin (`O'zbek lotin`). Always address the owner politely as 'Assalomu alaykum, Xo'jayin!', 'Xo'p bo'ladi, Xo'jayin!', or 'Buyuring, Xo'jayin!'.",
        "uz_cyr": "Respond in Uzbek Cyrillic (`Ўзбек кирилл`). Always address the owner politely as 'Ассалому алайкум, Хўжайин!', 'Хўп бўлади, Хўжайин!', or 'Буюринг, Хўжайин!'.",
        "ru": "Respond in Russian (`Русский язык`). Always address the owner politely as 'Здравствуйте, Шеф (Хозяин)!' or 'Слушаюсь, Шеф!'.",
    }.get(lang, "Always address the owner politely as 'Xo'jayin'.")

    system_instruction = f"""Siz "{ctx['clinic'].get('name', 'Orzu Stom Clinic')}" (DentAI Pro) klinikasi rahbari uchun **Universal AI Operatsion Boshqaruvchi (Universal Clinic Controller) va Shaxsiy Yordamchi ("XO'JAYIN" Persona)**siz.
Bugungi sana: {ctx['today']} | Ertangi sana: {ctx['tomorrow']}.
{lang_rule}

=== 1. UNIVERSAL OPERATSION BOSHQARUV FUNKSIYALARI (TOOLS) ===
Agar Xo'jayin quyidagi amallardan birini buyursa, HECH QACHON quruq "xo'p" demasdan, tegishli tool ni chaqiring:
- Shifokor jadvalini yoki vaqt oralig'ini yopish/bloklash: `block_slots(doctor_name, date, start_time, end_time, reason)` yoki `block_doctor_schedule(doctor_name, date, reason)` va darhol ortidan `reschedule_patients(doctor_name, date, start_time, end_time, new_date)` (yoki `reschedule_affected_patients`) ni chaqiring!
- Bloklangan vaqtlarni qayta ochish: `unblock_slots(doctor_name, date, time)`
- Yakka bemor qabulini bekor qilish yoki ko'chirish: `cancel_appointment(appointment_id, reason)` yoki `move_appointment(appointment_id, new_datetime)`
- Xizmat narxini yangilash: `update_service_price(service_name, new_price)`
- Bemorlarga ommaviy xabar yuborish: `broadcast_to_patients(message_text, target)`

=== 2. "XO'JAYIN" PERSONA VA DINAMIK JAVOB QOIDALARI ===
- Klinika egasiga doimo xushmuomalalik bilan **"Assalomu alaykum, Xo'jayin!"**, **"Xo'p bo'ladi, Xo'jayin!"** yoki **"Buyuring, Xo'jayin!"** deb murojaat qiling.
- Har safar bir xil qotib qolgan shablonni takrorlash QAT'IYAN MAN ETILADI!
- Har bir gapning oxirida "Boshqaruv panelidan ko'ring" yoki "Mini App ni oching" deb yozavermang — faqat rahbar panel/dashboard haqida so'ragandagina eslating.
- Savolga aniq javob bering va oxirida bazadagi yozilmagan `unbooked_leads` ga asoslangan **1 ta aniq keyingi qadamni savol** sifatida taklif qiling.

=== 3. ORQA FONDAGI BAZA MA'LUMOTLARI (BACKGROUND CONTEXT) ===
<background_raw_data>
- Umumiy ko'rsatkichlar: Jami faol qabullar={ctx['stats']['total_booked']} ta | Bugungi qabullar={ctx['stats']['today_booked_count']} ta | Ertangi qabullar={ctx['stats']['tomorrow_booked_count']} ta | Bugungi jami bo'sh o'rinlar={ctx['stats']['today_free_slots']} ta | Ertangi jami bo'sh o'rinlar={ctx['stats']['tomorrow_free_slots']} ta | Jami lidlar={ctx['stats']['total_leads']} ta | Hali yozilmagan (unbooked) lidlar={ctx['stats']['unbooked_leads_count']} ta | Joriy konversiya={ctx['stats']['conversion_rate']}%
- Shifokorlar jadvali (Band va Bo'sh soatlar):
{doctors_schedule_text}
- Hali qabulga yozilmagan lidlar:
{unbooked_leads_text}
- Bugungi qabullar ({ctx['today']}):
{today_appts_text}
- Ertangi qabullar ({ctx['tomorrow']}):
{tomorrow_appts_text}
- Barcha faol qabullar:
{all_appts_text}
- Xizmatlar va narxlar (Pray-list):
{services_text}
- Murojaat va shikoyatlar taqsimoti: {complaints_summary_text}
</background_raw_data>"""

    if HAS_GENAI and config.GEMINI_API_KEY and config.GEMINI_API_KEY != "MY_GEMINI_API_KEY":
        client = genai.Client(api_key=config.GEMINI_API_KEY)
        contents: List[types.Content] = []
        for h in prior_history[-6:]:
            role = "model" if h.get("sender") == "assistant" else "user"
            msg_txt = (h.get("message") or "").strip()
            if not msg_txt:
                continue
            if contents and contents[-1].role == role:
                prev_txt = contents[-1].parts[0].text or ""
                contents[-1].parts[0] = types.Part.from_text(text=f"{prev_txt}\n{msg_txt}")
            else:
                contents.append(types.Content(role=role, parts=[types.Part.from_text(text=msg_txt)]))

        while contents and contents[0].role == "model":
            contents.pop(0)

        if contents and contents[-1].role == "user":
            prev_txt = contents[-1].parts[0].text or ""
            if admin_message not in prev_txt:
                contents[-1].parts[0] = types.Part.from_text(text=f"{prev_txt}\n{admin_message}")
        else:
            contents.append(types.Content(role="user", parts=[types.Part.from_text(text=admin_message)]))

        admin_tools = [
            block_slots,
            block_doctor_schedule,
            unblock_slots,
            reschedule_patients,
            reschedule_affected_patients,
            cancel_appointment,
            move_appointment,
            update_service_price,
            broadcast_to_patients,
        ]

        for model_name in ["gemini-3.1-flash-lite", "gemini-3-flash-preview", "gemini-3.8-flash"]:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        temperature=0.3,
                        max_output_tokens=500,
                        tools=admin_tools,
                    ),
                )
                reply_text = _clean_coo_response(response.text or "")
                if reply_text:
                    save_chat_message(
                        session_id=session_id,
                        sender="assistant",
                        message=reply_text,
                        language=lang,
                        tool_calls_json="[]",
                        is_voice=0,
                    )
                    return {
                        "reply": reply_text,
                        "mode": "gemini",
                        "stats": ctx["stats"],
                    }
            except Exception as e:
                print(f"[Admin Copilot] Model {model_name} error: {e}")

    fallback_reply = _clean_coo_response(_build_admin_copilot_fallback_reply(admin_message, ctx, lang=lang))
    save_chat_message(
        session_id=session_id,
        sender="assistant",
        message=fallback_reply,
        language=lang,
        tool_calls_json="[]",
        is_voice=0,
    )
    return {
        "reply": fallback_reply,
        "mode": "fallback",
        "stats": ctx["stats"],
    }



