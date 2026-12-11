"""Agentlar chaqiradigan asboblar (tools) uchun ko'prik. Natijalar ctx.executed_tools ga yoziladi,
shunda Telegram/Instagram qismi (masalan, lokatsiya pinini yuborish) avvalgidek ishlaydi."""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from app.agents.context import AgentContext
from app.database import is_valid_human_full_name

logger = logging.getLogger("dentai.agents.actions")


def patient_name(ctx: AgentContext) -> str:
    for cand in (ctx.booking_ctx.get("patient_name"), ctx.user_record.get("full_name")):
        if cand and is_valid_human_full_name(str(cand)):
            return str(cand)
    return "Bemor"


def patient_phone(ctx: AgentContext) -> str:
    return str(ctx.booking_ctx.get("patient_phone") or ctx.user_record.get("phone") or "")


def summary(ctx: AgentContext, last_n: int = 4) -> str:
    rows = [f"{'Bemor' if r.get('sender') == 'user' else 'Bot'}: {r.get('message', '')}" for r in ctx.history[-last_n:]]
    rows.append(f"Bemor: {ctx.user_message}")
    return " | ".join(rows)[:600]


def escalate(ctx: AgentContext, reason: str) -> Dict[str, Any]:
    """Administratorga (Telegram orqali) xabar yuboradi va natijani yozib qo'yadi."""
    from app.tools import escalate_to_human_admin

    args = {
        "user_id": ctx.session_id,
        "patient_name": patient_name(ctx),
        "reason": reason,
        "last_messages_summary": summary(ctx),
    }
    try:
        res = escalate_to_human_admin(**args)
    except Exception as exc:  # administratorga yetkazib bo'lmasa ham bemorga javob beramiz
        logger.exception("escalate xatosi: %s", exc)
        res = {"status": "error", "error": str(exc)}
    ctx.record_tool("escalate_to_human_admin", args, res)
    return res


def notify_admin_text(text: str) -> None:
    """Oddiy matnli bildirishnoma (masalan, qabul bekor qilingani). Xato bo'lsa jimgina o'tib ketadi."""
    try:
        from app.telegram_bot import _send_telegram_admin_Sync

        _send_telegram_admin_Sync(text)
    except Exception as exc:
        logger.warning("Admin bildirishnomasi yuborilmadi: %s", exc)


def location(ctx: AgentContext) -> Dict[str, Any]:
    from app.tools import send_clinic_location

    defer = ctx.channel in {"telegram", "telegram_voice"}
    try:
        res = send_clinic_location(channel=ctx.channel, user_id=ctx.session_id, defer_telegram_pin=defer)
    except Exception as exc:
        logger.exception("send_clinic_location xatosi: %s", exc)
        res = {}
    ctx.record_tool("send_clinic_location", {"channel": ctx.channel, "user_id": ctx.session_id}, res)
    return res


def free_slots_for(ctx: AgentContext, doctor_name: str, date_iso: str) -> Dict[str, Any]:
    """check_available_slots natijasidan bitta shifokor uchun {'free': [...], 'blocked': bool} ajratadi."""
    from app.tools import check_available_slots

    res = check_available_slots(doctor_specialty=doctor_name, preferred_date=date_iso)
    ctx.record_tool("check_available_slots", {"doctor_specialty": doctor_name, "preferred_date": date_iso}, res)
    for d in res.get("available_doctors", []):
        if str(d.get("doctor_name", "")).lower() == doctor_name.lower():
            return {"free": list(d.get("free_slots") or []), "blocked": bool(d.get("is_blocked")), "doctor": d}
    return {"free": [], "blocked": False, "doctor": None}
