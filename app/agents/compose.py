"""AI orqali javob yozish: prompt -> AI -> guard tekshiruvi -> (kerak bo'lsa) bir marta qayta yozish -> zaxira shablon."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Dict, List

from app.agents import llm
from app.agents.context import AgentContext
from app.agents.guard import GuardRules, check_reply, clean_reply, explain

logger = logging.getLogger("dentai.agents.compose")

MAX_HISTORY_TURNS = 6
NEED_ADMIN_MARK = "[NEED_ADMIN]"


@dataclass
class Composed:
    reply: str
    used_llm: bool = False
    used_fallback: bool = False
    need_admin: bool = False
    violations: List[str] = field(default_factory=list)


def build_turns(ctx: AgentContext) -> List[Dict[str, str]]:
    turns: List[Dict[str, str]] = []
    for row in ctx.history[-MAX_HISTORY_TURNS:]:
        text = str(row.get("message") or "").strip()
        if not text:
            continue
        turns.append({"role": "model" if row.get("sender") == "assistant" else "user", "text": text})
    turns.append({"role": "user", "text": ctx.user_message})
    return turns


def compose(ctx: AgentContext, system: str, rules: GuardRules, fallback: str) -> Composed:
    turns = build_turns(ctx)
    raw = llm.generate(system, turns)
    if not raw:
        return Composed(fallback, used_fallback=True, violations=["AI javob bermadi"])
    if NEED_ADMIN_MARK in raw:
        return Composed("", used_llm=True, need_admin=True)

    reply = clean_reply(raw)
    problems = check_reply(reply, rules)
    if not problems:
        return Composed(reply, used_llm=True)

    logger.info("Guard buzilish topdi (1-urinish): %s", explain(problems))
    repair_turns = turns + [
        {"role": "model", "text": reply},
        {
            "role": "user",
            "text": f"QOIDA BUZILDI: {explain(problems)}. Shularni tuzatib, javobni qaytadan yoz. "
            "Faqat tayyor javob matnini yoz.",
        },
    ]
    raw2 = llm.generate(system, repair_turns)
    if raw2 and NEED_ADMIN_MARK in raw2:
        return Composed("", used_llm=True, need_admin=True)
    if raw2:
        reply2 = clean_reply(raw2)
        problems2 = check_reply(reply2, rules)
        if not problems2:
            return Composed(reply2, used_llm=True, violations=problems)
        logger.warning("Guard buzilish topdi (2-urinish): %s", explain(problems2))
        problems = problems2
    return Composed(fallback, used_llm=True, used_fallback=True, violations=problems)
