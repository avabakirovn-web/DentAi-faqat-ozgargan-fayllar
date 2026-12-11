"""Sana/vaqt bilan ishlash: sanani matndan ajratish, eng yaqin bo'sh kunni topish."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from app.agents import actions
from app.agents.context import AgentContext
from app.agents.i18n import date_label as _date_label

_ISO_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
_TODAY = re.compile(r"(bugun|бугун|сегодня)", re.IGNORECASE)
_TOMORROW = re.compile(r"(ertaga|ertanga|эртага|завтра)", re.IGNORECASE)
_AFTER = re.compile(r"(indinga|indin\b|иртага|послезавтра|индин)", re.IGNORECASE)


def today_iso(ctx: AgentContext) -> str:
    return ctx.now.strftime("%Y-%m-%d")


def tomorrow_iso(ctx: AgentContext) -> str:
    return (ctx.now + timedelta(days=1)).strftime("%Y-%m-%d")


def add_days(iso: str, n: int) -> str:
    return (datetime.strptime(iso, "%Y-%m-%d") + timedelta(days=n)).strftime("%Y-%m-%d")


def parse_date(text: str, ctx: AgentContext) -> Optional[str]:
    m = _ISO_RE.search(text or "")
    if m:
        return m.group(1)
    if _AFTER.search(text or ""):
        return add_days(today_iso(ctx), 2)
    if _TOMORROW.search(text or ""):
        return tomorrow_iso(ctx)
    if _TODAY.search(text or ""):
        return today_iso(ctx)
    return None


def iso_in(text: str) -> Optional[str]:
    m = _ISO_RE.search(text or "")
    return m.group(1) if m else None


def label(ctx: AgentContext, iso: str) -> str:
    return _date_label(iso, today_iso(ctx), tomorrow_iso(ctx), ctx.lang)


def _not_past(ctx: AgentContext, iso: str, slots: List[str]) -> List[str]:
    """Bugungi kun uchun o'tib ketgan (va 30 daqiqadan kam qolgan) vaqtlarni olib tashlaydi."""
    if iso != today_iso(ctx):
        return slots
    limit = (ctx.now + timedelta(minutes=30)).strftime("%H:%M")
    return [s for s in slots if s > limit]


def free_on(ctx: AgentContext, doctor: str, iso: str) -> List[str]:
    info = actions.free_slots_for(ctx, doctor, iso)
    if info["blocked"]:
        return []
    return _not_past(ctx, iso, info["free"])


def find_offer(ctx: AgentContext, doctor: str, start_iso: str, days: int = 3) -> Optional[Tuple[str, List[str]]]:
    """start_iso dan boshlab, `days` kun ichida birinchi bo'sh vaqti bor kunni topadi."""
    for i in range(days):
        iso = add_days(start_iso, i)
        if iso < today_iso(ctx):
            continue
        free = free_on(ctx, doctor, iso)
        if free:
            return iso, free
    return None
