"""InfoAgent (narx/xizmat/savollar + insoniy sotuv) va ObjectionAgent (e'tirozlar). AI + guard + zaxira shablon."""
from __future__ import annotations

import re

from app.agents import actions, facts
from app.agents.compose import compose
from app.agents.context import AgentContext, AgentResult
from app.agents.data import find_services, format_price
from app.agents.i18n import t

_HOURS_Q = re.compile(r"(ish vaqt|ishlaysiz|soat nechada|график|режим работы|ish kun|иш вақт)", re.IGNORECASE)
_THINK = re.compile(r"(o'?ylab|keyinroq|keyin yoz|maslahatlash|подума|позже|потом|попозже|ўйлаб|кейинроқ)", re.IGNORECASE)


def _fallback(ctx: AgentContext, intent: str) -> str:
    lang = ctx.lang
    if intent == "objection":
        return t("thinking_fallback" if _THINK.search(ctx.user_message) else "objection_fallback", lang)
    found = find_services(ctx.user_message, ctx.services)
    if found:
        svc = found[0]
        price = int(svc.get("starting_price_uzs") or 0)
        name = facts.service_name(svc, lang)
        if price == 0:
            return t("info_fallback_free", lang, service=name)
        return t("info_fallback_service", lang, service=name, price=format_price(price))
    if _HOURS_Q.search(ctx.user_message) and ctx.clinic.get("working_hours"):
        return t("info_fallback_hours", lang, hours=ctx.clinic["working_hours"])
    return t("other", lang)


def run(ctx: AgentContext, intent: str = "info") -> AgentResult:
    prompt = "objection" if intent == "objection" else "info_sales"
    system = facts.system_prompt(ctx, prompt, need_status=facts.need_status(ctx))
    rules = facts.guard_rules(ctx)
    comp = compose(ctx, system, rules, _fallback(ctx, intent))

    if comp.need_admin:
        # Ma'lumot bazada yo'q: to'qimaymiz, administratorga uzatamiz
        actions.escalate(ctx, f"Bot javob bera olmagan savol: {ctx.user_message[:200]}")
        return AgentResult(t("need_admin", ctx.lang), "info", intent, tool_calls=ctx.executed_tools, used_llm=True)

    return AgentResult(
        comp.reply,
        "objection" if intent == "objection" else "info",
        intent,
        tool_calls=ctx.executed_tools,
        used_llm=comp.used_llm,
        used_fallback=comp.used_fallback,
        violations=comp.violations,
    )
