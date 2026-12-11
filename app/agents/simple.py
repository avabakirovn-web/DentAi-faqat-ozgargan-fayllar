"""Oddiy agentlar: AI'siz, qat'iy shablonlar bilan ishlaydi (xato qilish ehtimoli yo'q)."""
from __future__ import annotations

from urllib.parse import quote_plus

from app.agents import actions
from app.agents.context import AgentContext, AgentResult
from app.agents.data import has_recent_open_escalation
from app.agents.i18n import t


def greeting(ctx: AgentContext) -> AgentResult:
    return AgentResult(t("greeting", ctx.lang, clinic=ctx.clinic.get("name") or "klinika"), "greeting", "greeting")


def thanks(ctx: AgentContext) -> AgentResult:
    return AgentResult(t("thanks", ctx.lang), "thanks", "thanks")


def other(ctx: AgentContext) -> AgentResult:
    return AgentResult(t("other", ctx.lang), "info", "other", used_fallback=True)


def triage(ctx: AgentContext) -> AgentResult:
    """Shoshilinch holat: bahslashmaydi, darhol administratorga uzatadi."""
    phone = actions.patient_phone(ctx)
    repeat = has_recent_open_escalation(ctx.session_id)
    if not repeat:
        actions.escalate(ctx, f"SHOSHILINCH holat (kuchli og'riq/shish/qon/isitma): {ctx.user_message[:200]}")
    if repeat:
        reply = t("triage_repeat", ctx.lang)
    elif phone:
        reply = t("triage_phone", ctx.lang, phone=phone)
    else:
        reply = t("triage_no_phone", ctx.lang)
    return AgentResult(reply, "triage", "urgent", tool_calls=ctx.executed_tools)


def handoff(ctx: AgentContext) -> AgentResult:
    """Bemor operator/administrator so'raganda yoki norozi bo'lganda."""
    phone = actions.patient_phone(ctx)
    if not has_recent_open_escalation(ctx.session_id):
        actions.escalate(ctx, f"Bemor administrator bilan gaplashmoqchi yoki norozi: {ctx.user_message[:200]}")
    reply = t("handoff_phone", ctx.lang, phone=phone) if phone else t("handoff_no_phone", ctx.lang)
    return AgentResult(reply, "handoff", "human", tool_calls=ctx.executed_tools)


def phone_followup(ctx: AgentContext) -> AgentResult:
    """Shoshilinch/operator xabaridan keyin bemor telefon raqamini yubordi: administratorga qayta yetkaziladi."""
    actions.escalate(ctx, f"Bemor bog'lanish uchun telefon raqamini yubordi: {actions.patient_phone(ctx) or ctx.user_message[:60]}")
    return AgentResult(t("phone_received", ctx.lang), "handoff", "phone_followup", tool_calls=ctx.executed_tools)


def location(ctx: AgentContext) -> AgentResult:
    res = actions.location(ctx)
    c = ctx.clinic
    address = c.get("address") or ""
    maps = res.get("google_maps_url") or f"https://maps.google.com/?q={quote_plus(address)}"
    reply = t("location", ctx.lang, address=address, landmark=c.get("landmark") or "-", maps=maps)
    return AgentResult(reply, "location", "location", tool_calls=ctx.executed_tools)
