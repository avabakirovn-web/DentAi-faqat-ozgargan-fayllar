"""Agentlar uchun umumiy ma'lumot tuzilmalari.

AgentContext  - bitta xabarni qayta ishlash uchun kerak bo'lgan hamma narsa.
AgentResult   - agent qaytaradigan natija (javob matni + qaysi asboblar chaqirilgani).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional


@dataclass
class AgentContext:
    session_id: str
    user_message: str
    lang: str  # "uz_lat" | "uz_cyr" | "ru"
    channel: str
    history: List[Dict[str, Any]]  # joriy xabardan OLDINGI suhbat: {"sender": "user"|"assistant", "message": str}
    booking_ctx: Dict[str, Any]
    user_record: Dict[str, Any]
    kb: Dict[str, Any]  # {"clinic": {...}, "doctors": [...], "services": [...]}
    now: datetime  # Toshkent vaqti
    is_voice: bool = False
    executed_tools: List[Dict[str, Any]] = field(default_factory=list)

    # ---- yordamchi xususiyatlar -------------------------------------------------
    @property
    def clinic(self) -> Dict[str, Any]:
        return self.kb.get("clinic") or {}

    @property
    def doctors(self) -> List[Dict[str, Any]]:
        return self.kb.get("doctors") or []

    @property
    def services(self) -> List[Dict[str, Any]]:
        return self.kb.get("services") or []

    @property
    def last_assistant_message(self) -> str:
        for row in reversed(self.history):
            if row.get("sender") == "assistant" and row.get("message"):
                return str(row["message"])
        return ""

    @property
    def is_first_assistant_reply(self) -> bool:
        """Bot hali bu bemorga hech narsa yozmagan bo'lsa True."""
        return not any(r.get("sender") == "assistant" for r in self.history)

    @property
    def user_messages(self) -> List[str]:
        """Bemorning barcha xabarlari (tarix + joriy), eskidan yangiga."""
        msgs = [str(r.get("message") or "") for r in self.history if r.get("sender") == "user"]
        if not msgs or msgs[-1] != self.user_message:
            msgs.append(self.user_message)
        return msgs

    def record_tool(self, name: str, args: Dict[str, Any], result: Any) -> None:
        self.executed_tools.append({"name": name, "args": args, "result": result})


@dataclass
class AgentResult:
    reply: str
    agent: str  # triage | location | manage | booking | info | objection | greeting | thanks | handoff
    intent: str
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    booked: bool = False
    used_llm: bool = False
    used_fallback: bool = False
    violations: List[str] = field(default_factory=list)

    @property
    def mode(self) -> str:
        return f"agent:{self.agent}"
