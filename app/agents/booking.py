"""BookingAgent: qabulga yozish bosqichlari.

Holat mashinasi (bosqichlarni KOD boshqaradi, AI emas):
  1. ehtiyoj noma'lum      -> "nima bezovta qilyapti?" (shablon)
  2. vaqt tanlanmagan      -> bo'sh vaqtlarni taklif qilish (AI yozadi, guard tekshiradi, shablon zaxira)
  3. tanlangan vaqt band   -> boshqa vaqtlar (shablon)
  4. ism yo'q              -> haqiqiy ism-sharif so'rash (shablon)
  5. telefon yo'q          -> telefon so'rash (shablon)
  6. hammasi tayyor        -> "Aniq kela olasizmi?" tasdiq savoli. Haqiqiy yozish (bron) eski, sinalgan
                              ikki bosqichli tasdiq mantiqida (ai_agent.py 5A/5B) bajariladi.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from app.agents import actions, facts
from app.agents import scheduling as sch
from app.agents.compose import compose
from app.agents.context import AgentContext, AgentResult
from app.agents.data import detect_need, find_services
from app.agents.i18n import join_options, t
from app.agents.prompt_loader import LANG_NAMES, render
from app.agents.slots import chosen_time, is_slot_offer, message_time, offered_times, pick_options

_ASKED_NAME = re.compile(r"(ism-sharifingizni|имя и фамилию|исм-шарифингизни)", re.IGNORECASE)
_ASKED_PHONE = re.compile(r"(telefon raqamingizni|номер телефона|телефон рақамингизни)", re.IGNORECASE)
_DECLINE = re.compile(r"^\W*(yo'?q|yoq|нет|йўқ)\b|boshqa (kun|vaqt)|другой (день|время)|бошқа (кун|вақт)", re.IGNORECASE)


def _first_name(full: str) -> str:
    return (full or "").split()[0] if full else ""


def _remember(ctx: AgentContext, doctor: str, service: str, date_iso: str) -> None:
    from app.database import save_booking_state

    save_booking_state(
        ctx.session_id,
        {"doctor": doctor, "service": service, "date": date_iso, "at": datetime.utcnow().isoformat()},
    )


def _load_state(ctx: AgentContext) -> dict:
    """Saqlangan tanlov (6 soatdan eski bo'lmasa)."""
    from app.database import get_booking_state

    st = get_booking_state(ctx.session_id) or {}
    try:
        if st and datetime.utcnow() - datetime.fromisoformat(st.get("at", "")) > timedelta(hours=6):
            return {}
    except Exception:
        return {}
    return st


def _offer(ctx: AgentContext, doctor: str, specialty: str, start_iso: str, prefix_key: str = "",
           exclude: "tuple[str, ...]" = (), service: str = "") -> AgentResult:
    found = sch.find_offer(ctx, doctor, start_iso)
    if found and exclude:
        iso0, free0 = found
        remaining = [x for x in free0 if x not in exclude]
        found = (iso0, remaining) if remaining else sch.find_offer(ctx, doctor, sch.add_days(iso0, 1))
    if not found:
        actions.escalate(ctx, f"{doctor} uchun yaqin 3 kunda bo'sh vaqt topilmadi")
        return AgentResult(t("no_slots", ctx.lang), "booking", "booking", tool_calls=ctx.executed_tools)
    iso, free = found
    _remember(ctx, doctor, service, iso)
    options = pick_options(free, 3)
    date_text = sch.label(ctx, iso)
    opts_text = join_options(options, ctx.lang)

    if prefix_key == "slot_taken":  # tanlangan vaqt band: aniq, qisqa shablon
        reply = t("slot_taken", ctx.lang, date=date_text, options=opts_text)
        return AgentResult(reply, "booking", "booking", tool_calls=ctx.executed_tools)

    fallback = t("offer_slots", ctx.lang, doctor=doctor, specialty=specialty, date=date_text, options=opts_text)
    system = "\n\n".join([
        render("base", clinic_name=ctx.clinic.get("name", "klinika"), lang_name=LANG_NAMES.get(ctx.lang, LANG_NAMES["uz_lat"])),
        render("booking", extra=""),
        f"MA'LUMOTLAR:\nShifokor: {doctor} ({specialty})\nSana: {date_text}\n"
        f"TAKLIF QILINADIGAN VAQTLAR: {', '.join(options)}\n{facts.need_status(ctx)}",
    ])
    rules = facts.guard_rules(ctx, allowed_times=set(options), required_times=set(options), min_questions=1)
    comp = compose(ctx, system, rules, fallback)
    return AgentResult(
        comp.reply, "booking", "booking", tool_calls=ctx.executed_tools,
        used_llm=comp.used_llm, used_fallback=comp.used_fallback, violations=comp.violations,
    )


def run(ctx: AgentContext) -> AgentResult:
    from app.ai_agent import build_polite_confirmation_message
    from app.database import save_pending_booking_confirmation

    bc = ctx.booking_ctx
    lang = ctx.lang
    # Shifokor/xizmat/sana: xabarda yangi xizmat tilga olinmagan bo'lsa, avval tanlangani saqlanadi
    # (eski mantiq oxirgi 10 xabardan qayta taxmin qilib, uzun suhbatda shifokorni almashtirib yuborardi)
    state = _load_state(ctx)
    new_topic = bool(find_services(ctx.user_message, ctx.services))
    if state.get("doctor") and not new_topic:
        doctor = state["doctor"]
        service_name = state.get("service") or bc.get("service_name") or ""
        date = sch.parse_date(ctx.user_message, ctx) or state.get("date") or bc.get("appointment_date") or sch.tomorrow_iso(ctx)
    else:
        doctor = bc.get("doctor_name") or ""
        service_name = bc.get("service_name") or ""
        date = bc.get("appointment_date") or sch.tomorrow_iso(ctx)
    doc_row = next((d for d in ctx.doctors if d.get("name") == doctor), {})
    specialty = facts.specialty(doc_row, lang)
    time_ = chosen_time(ctx.history, ctx.user_message)
    last_bot = ctx.last_assistant_message
    name = bc.get("patient_name") if bc.get("has_valid_human_name") else ""
    phone = bc.get("patient_phone") or ""

    # 0) bemor taklifni/tasdiq savolini rad etdi ("yo'q", "boshqa vaqt") -> boshqa variantlar
    from app.ai_agent import is_assistant_confirmation_prompt

    if _DECLINE.search(ctx.user_message) and not message_time(ctx.user_message) and detect_need(ctx.user_messages):
        if is_slot_offer(last_bot):
            return _offer(ctx, doctor, specialty, sch.add_days(sch.iso_in(last_bot) or date, 1), service=service_name)
        if is_assistant_confirmation_prompt(last_bot):
            return _offer(ctx, doctor, specialty, sch.iso_in(last_bot) or date, exclude=tuple(offered_times(last_bot)), service=service_name)

    # 1) ehtiyoj noma'lum
    if not detect_need(ctx.user_messages):
        return AgentResult(t("ask_need", lang), "booking", "booking", tool_calls=ctx.executed_tools)

    # 2) vaqt hali tanlanmagan -> taklif
    if not time_:
        start = date
        if is_slot_offer(last_bot) and _DECLINE.search(ctx.user_message):
            offered = sch.iso_in(last_bot) or date
            start = sch.add_days(offered, 1)  # rad etilgan kundan keyingi kunni ko'rsatamiz
        return _offer(ctx, doctor, specialty, start, service=service_name)

    # 3) tanlangan vaqt haqiqatan bo'shmi?
    free = sch.free_on(ctx, doctor, date)
    if time_ not in free:
        return _offer(ctx, doctor, specialty, date, prefix_key="slot_taken", service=service_name)

    # 4) ism
    if not name:
        key = "ask_name_retry" if _ASKED_NAME.search(last_bot) else "ask_name"
        return AgentResult(t(key, lang), "booking", "booking", tool_calls=ctx.executed_tools)

    # 5) telefon
    if not phone:
        key = "ask_phone_retry" if _ASKED_PHONE.search(last_bot) else "ask_phone"
        return AgentResult(t(key, lang, name=_first_name(name)), "booking", "booking", tool_calls=ctx.executed_tools)

    # 6) hammasi tayyor -> tasdiq savoli (bron eski tasdiq mantiqida bajariladi)
    pending = {
        **bc, "appointment_time": time_, "appointment_date": date, "patient_name": name, "patient_phone": phone,
        "doctor_name": doctor, "service_name": service_name,
    }
    save_pending_booking_confirmation(ctx.session_id, pending)
    reply = build_polite_confirmation_message(
        patient_name=name, appointment_date=date, appointment_time=time_, doctor_name=doctor, lang=lang
    )
    return AgentResult(reply, "booking", "booking", tool_calls=ctx.executed_tools)
