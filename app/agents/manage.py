"""ManageAgent: mavjud qabulni bekor qilish yoki boshqa vaqtga ko'chirish (shablonlar bilan, AI'siz).

Bekor qilish har doim tasdiq so'raydi ("Ha"/"Yo'q"). Ko'chirishda yangi vaqt haqiqatan bo'shligi tekshiriladi.
"""
from __future__ import annotations

import re

from app.agents import actions
from app.agents import scheduling as sch
from app.agents.context import AgentContext, AgentResult
from app.agents.data import get_active_appointment
from app.agents.i18n import join_options, t
from app.agents.router import _CANCEL, _CANCEL_ASKED, _NO_WORD, _RESCHED_ASKED, norm
from app.agents.slots import message_time, offered_times, pick_options


def _result(ctx: AgentContext, reply: str) -> AgentResult:
    return AgentResult(reply, "manage", "manage", tool_calls=ctx.executed_tools)


def _apply(ctx: AgentContext, appt: dict, action: str, new_date: str = "", new_time: str = "") -> dict:
    from app.tools import reschedule_or_cancel_appointment

    args = {
        "patient_identifier": str(ctx.session_id),
        "action": action,
        "new_date": new_date,
        "new_time": new_time,
        "appointment_id": appt["id"],
    }
    res = reschedule_or_cancel_appointment(**args)
    ctx.record_tool("reschedule_or_cancel_appointment", args, res)
    return res


def _ask_new_time(ctx: AgentContext, appt: dict, start_iso: str, taken: bool = False) -> AgentResult:
    doctor = appt.get("doctor_name") or ""
    found = sch.find_offer(ctx, doctor, start_iso)
    if not found:
        actions.escalate(ctx, f"Qabulni ko'chirish uchun bo'sh vaqt topilmadi ({doctor})")
        return _result(ctx, t("no_slots", ctx.lang))
    iso, free = found
    options = join_options(pick_options(free, 3), ctx.lang)
    if taken:
        return _result(ctx, t("slot_taken", ctx.lang, date=sch.label(ctx, iso), options=options))
    return _result(ctx, t(
        "resched_ask", ctx.lang,
        date=sch.label(ctx, appt["appointment_date"]), time=appt["appointment_time"], doctor=doctor,
        newdate=sch.label(ctx, iso), options=options,
    ))


def _do_resched(ctx: AgentContext, appt: dict, new_date: str, new_time: str) -> AgentResult:
    doctor = appt.get("doctor_name") or ""
    if new_time not in sch.free_on(ctx, doctor, new_date):
        return _ask_new_time(ctx, appt, new_date, taken=True)
    res = _apply(ctx, appt, "reschedule", new_date, new_time)
    if res.get("status") != "rescheduled":
        return _result(ctx, t("no_appointment", ctx.lang))
    actions.notify_admin_text(
        f"🔄 Qabul ko'chirildi\nBemor: {appt.get('patient_name')} ({appt.get('patient_phone')})\n"
        f"Shifokor: {doctor}\nEski: {appt['appointment_date']} {appt['appointment_time']}\nYangi: {new_date} {new_time}"
    )
    return _result(ctx, t("resched_done", ctx.lang, date=sch.label(ctx, new_date), time=new_time, doctor=doctor))


def run(ctx: AgentContext) -> AgentResult:
    from app.ai_agent import is_explicit_confirmation

    lang = ctx.lang
    appt = get_active_appointment(ctx.session_id, actions.patient_phone(ctx), ctx.now)
    if not appt:
        return _result(ctx, t("no_appointment", lang))

    msg = ctx.user_message
    low = norm(msg)
    last_bot = norm(ctx.last_assistant_message)
    a_date = sch.label(ctx, appt["appointment_date"])
    a_time = appt["appointment_time"]
    doctor = appt.get("doctor_name") or ""

    # --- bekor qilish tasdig'iga javob
    if _CANCEL_ASKED.search(last_bot):
        if is_explicit_confirmation(msg):
            _apply(ctx, appt, "cancel")
            actions.notify_admin_text(
                f"❌ Qabul bekor qilindi\nBemor: {appt.get('patient_name')} ({appt.get('patient_phone')})\n"
                f"Shifokor: {doctor}\nVaqt: {appt['appointment_date']} {a_time} (bo'shadi)"
            )
            return _result(ctx, t("cancel_done", lang))
        if _NO_WORD.match(low):
            return _result(ctx, t("cancel_abort", lang, date=a_date, time=a_time))
        return _result(ctx, t("cancel_ask", lang, date=a_date, time=a_time, doctor=doctor))

    # --- ko'chirish uchun vaqt tanlandi
    if _RESCHED_ASKED.search(last_bot):
        new_time = message_time(msg)
        if not new_time:
            ex = (offered_times(ctx.last_assistant_message) or ["10:00"])[-1]
            return _result(ctx, t("slot_unclear", lang, example=ex))
        # resched_ask matnida avval qabulning eski sanasi, keyin taklif qilingan yangi sana turadi
        dates_in_bot = re.findall(r"20\d{2}-\d{2}-\d{2}", ctx.last_assistant_message)
        new_date = sch.parse_date(msg, ctx) or (dates_in_bot[-1] if dates_in_bot else appt["appointment_date"])
        return _do_resched(ctx, appt, new_date, new_time)

    # --- yangi so'rov
    if _CANCEL.search(low):
        return _result(ctx, t("cancel_ask", lang, date=a_date, time=a_time, doctor=doctor))

    new_time = message_time(msg)
    new_date = sch.parse_date(msg, ctx)
    if new_time:
        return _do_resched(ctx, appt, new_date or appt["appointment_date"], new_time)
    return _ask_new_time(ctx, appt, new_date or max(sch.tomorrow_iso(ctx), sch.today_iso(ctx)))
