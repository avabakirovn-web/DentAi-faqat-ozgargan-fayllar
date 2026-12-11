"""Klinika ma'lumotlarini (faktlar) qisqa matn ko'rinishida tayyorlaydi va guard qoidalarini quradi."""
from __future__ import annotations

from typing import Set

from app.agents.context import AgentContext
from app.agents.data import clinic_phone_digits, detect_need, doctor_name_tokens, format_price
from app.agents.guard import GuardRules, extract_times
from app.agents.prompt_loader import LANG_NAMES, render


def service_name(svc: dict, lang: str) -> str:
    return (svc.get("name_ru") if lang == "ru" else svc.get("name_uz")) or svc.get("name_uz") or ""


def specialty(doc: dict, lang: str) -> str:
    return (doc.get("specialty_ru") if lang == "ru" else doc.get("specialty_uz")) or ""


def price_text(svc: dict) -> str:
    p = int(svc.get("starting_price_uzs") or 0)
    return "BEPUL" if p == 0 else f"{format_price(p)} so'mdan boshlanadi"


def build_facts(ctx: AgentContext) -> str:
    c = ctx.clinic
    lines = [
        "MA'LUMOTLAR:",
        f"Klinika: {c.get('name', '')}",
        f"Manzil: {c.get('address', '')} (mo'ljal: {c.get('landmark', '')})",
        f"Ish vaqti: {c.get('working_hours', '')}",
        f"Telefon: {c.get('phone', '')}",
    ]
    if c.get("installment_info"):
        lines.append(f"Muddatli to'lov va bepul ko'rik: {c['installment_info']}")
    if c.get("warranty_info"):
        lines.append(f"Kafolat: {c['warranty_info']}")
    lines.append("XIZMATLAR (nomi | boshlang'ich narx | davomiyligi | kafolat):")
    for s in ctx.services:
        lines.append(
            f"- {service_name(s, ctx.lang)} | {price_text(s)} | {s.get('duration_min', '')} daqiqa | {s.get('warranty', '')}"
        )
    lines.append("SHIFOKORLAR:")
    for d in ctx.doctors:
        lines.append(f"- {d.get('name', '')} — {specialty(d, ctx.lang)} (ish kunlari: {d.get('work_days', '')})")
    return "\n".join(lines)


def need_status(ctx: AgentContext) -> str:
    needy = [m for m in ctx.user_messages if detect_need([m])]
    if not needy:
        return "bemorning shikoyati/ehtiyoji HALI NOMA'LUM."
    return f"bemor shikoyati/ehtiyoji MA'LUM: «{needy[-1][:140]}»."


def system_prompt(ctx: AgentContext, agent_prompt: str, **agent_vars: object) -> str:
    base = render("base", clinic_name=ctx.clinic.get("name", "klinika"), lang_name=LANG_NAMES.get(ctx.lang, LANG_NAMES["uz_lat"]))
    agent = render(agent_prompt, **agent_vars)
    return f"{base}\n\n{agent}\n\n{build_facts(ctx)}"


def guard_rules(ctx: AgentContext, *, allowed_times: "Set[str] | None" = None, required_times: "Set[str] | None" = None,
                min_questions: int = 0) -> GuardRules:
    prices = {int(s.get("starting_price_uzs") or 0) for s in ctx.services if int(s.get("starting_price_uzs") or 0) > 0}
    names = [s.get("name_uz", "") for s in ctx.services] + [s.get("name_ru", "") for s in ctx.services]
    if allowed_times is None:
        allowed_times = extract_times(str(ctx.clinic.get("working_hours") or ""))
    return GuardRules(
        lang=ctx.lang,
        allowed_prices=prices,
        allowed_times=allowed_times,
        required_times=required_times or set(),
        allowed_doctor_tokens=doctor_name_tokens(ctx.doctors),
        allowed_phone_digits=clinic_phone_digits(ctx.clinic),
        service_names=[n for n in names if n],
        min_questions=min_questions,
        first_reply=ctx.is_first_assistant_reply,
    )
