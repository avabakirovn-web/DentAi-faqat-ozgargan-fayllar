"""DentAI ko'p-agentli "miya".

Bitta katta promptli AI o'rniga ish bo'lib berilgan:

    Router  ->  TriageAgent      (shoshilinch holat)
            ->  HandoffAgent     (operator/norozilik)
            ->  ManageAgent      (qabulni bekor qilish/ko'chirish)
            ->  LocationAgent    (manzil)
            ->  ObjectionAgent   (e'tirozlar)       [AI + guard]
            ->  BookingAgent     (qabulga yozish)   [holat mashinasi + AI + guard]
            ->  InfoAgent        (narx/xizmat)      [AI + guard]
            ->  greeting / thanks

Yoqish: muhit o'zgaruvchisi USE_AGENTS=1 (standart: o'chiq - eski mantiq ishlaydi).
"""
from __future__ import annotations

import logging
import os
from typing import Optional

from app.agents.context import AgentContext, AgentResult
from app.agents.router import Route, route

logger = logging.getLogger("dentai.agents")

__all__ = ["AgentContext", "AgentResult", "Route", "agents_enabled", "route_message", "run_route"]


def agents_enabled() -> bool:
    return (os.getenv("USE_AGENTS") or "0").strip().lower() in {"1", "true", "yes", "on"}


def route_message(ctx: AgentContext) -> Route:
    from app.agents.data import get_active_appointment
    from app.agents.actions import patient_phone

    has_appt = get_active_appointment(ctx.session_id, patient_phone(ctx), ctx.now) is not None
    decision = route(ctx, has_appt)
    logger.info("router: %s (%s) %s", decision.intent, decision.source, decision.reason)
    return decision


def run_route(ctx: AgentContext, decision: Route) -> AgentResult:
    from app.agents import booking, info, manage, simple

    intent = decision.intent
    if intent == "urgent":
        return simple.triage(ctx)
    if intent == "human":
        return simple.handoff(ctx)
    if intent == "phone_followup":
        return simple.phone_followup(ctx)
    if intent == "manage":
        return manage.run(ctx)
    if intent == "location":
        return simple.location(ctx)
    if intent in {"objection"}:
        return info.run(ctx, "objection")
    if intent == "booking":
        return booking.run(ctx)
    if intent == "greeting":
        return simple.greeting(ctx)
    if intent == "thanks":
        return simple.thanks(ctx)
    if intent == "other":
        return simple.other(ctx)
    return info.run(ctx, "info")
