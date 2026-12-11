"""Vaqt (slot) bilan bog'liq yordamchilar.

* offered_times        - bot xabaridagi vaqtlarni ajratadi
* is_slot_offer        - bot xabari "vaqt taklifi" ekanini aniqlaydi
* resolve_slot_choice  - "birinchisi", "ertalabki", "oxirgisi" kabi javobni aniq vaqtga aylantiradi
* chosen_time          - bemor suhbatda tanlagan oxirgi vaqt
* pick_options         - bo'sh vaqtlardan 2-3 ta ajratilgan variant tanlaydi
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

_TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
# eski kod (extract_booking_context_from_history) bilan bir xil: "soat 15", "соат 15", "в 15"
_SOAT_RE = re.compile(r"(?:soat|соат|в)\s*(\d{1,2})\b", re.IGNORECASE)

_FIRST = re.compile(
    r"^\W*(?:1|1[-\s]?(?:si|chi|inchi|й|ый)|birinchi\w*|перв\w+|биринчи\w*|birinchisini?)\W*$", re.IGNORECASE
)
_SECOND = re.compile(
    r"^\W*(?:2|2[-\s]?(?:si|chi|inchi|й|ой)|ikkinchi\w*|втор\w+|иккинчи\w*)\W*$", re.IGNORECASE
)
_THIRD = re.compile(
    r"^\W*(?:3|3[-\s]?(?:si|chi|inchi|й|ий)|uchinchi\w*|трет\w+|учинчи\w*)\W*$", re.IGNORECASE
)
_LAST = re.compile(
    r"^\W*(?:oxirgi\w*|охирги\w*|последн\w+|keyingisi|кейингиси)\W*$", re.IGNORECASE
)
_RESCHED_OFFER = re.compile(r"(ko'chirish uchun|для переноса|кўчириш учун)", re.IGNORECASE)
_MORNING = re.compile(r"(ertalab|erta\b|эрталаб|утр\w+|ertalabki)", re.IGNORECASE)
_EVENING = re.compile(r"(kechqurun|kechki|kechroq|tushdan keyin|кечқурун|кечки|вечер\w*|после обеда|днём|днем)", re.IGNORECASE)


def _norm(h: str, m: str) -> str:
    return f"{int(h):02d}:{m}"


def offered_times(text: str) -> List[str]:
    seen: List[str] = []
    for h, m in _TIME_RE.findall(text or ""):
        tm = _norm(h, m)
        if tm not in seen:
            seen.append(tm)
    return seen


def is_slot_offer(text: str) -> bool:
    """Bot xabari bir nechta vaqt taklif qilib, tanlashni so'ragan bo'lsa True."""
    return bool(text) and "?" in text and len(offered_times(text)) >= 2


def message_time(text: str) -> Optional[str]:
    """Bemor xabaridagi vaqt (HH:MM) - "15:00" yoki "soat 15" ko'rinishida."""
    m = _TIME_RE.search(text or "")
    if m:
        return _norm(m.group(1), m.group(2))
    m2 = _SOAT_RE.search(text or "")
    if m2:
        return f"{int(m2.group(1)):02d}:00"
    return None


def resolve_slot_choice(history: Sequence[Dict[str, Any]], user_message: str) -> Optional[str]:
    """Bot ikki-uch vaqt taklif qilgan bo'lsa va bemor "ikkinchisi" / "ertalabki" desa - aniq vaqtni qaytaradi."""
    msg = (user_message or "").strip()
    if not msg or message_time(msg) or len(msg.split()) > 5:
        return None
    last_bot = ""
    for row in reversed(history):
        if row.get("sender") == "assistant" and row.get("message"):
            last_bot = str(row["message"])
            break
    if not is_slot_offer(last_bot):
        return None
    times = offered_times(last_bot)
    if _RESCHED_OFFER.search(last_bot):
        times = times[1:]  # birinchi vaqt - qabulning joriy vaqti, variant emas
    if _FIRST.match(msg):
        return times[0]
    if _SECOND.match(msg) and len(times) >= 2:
        return times[1]
    if _THIRD.match(msg) and len(times) >= 3:
        return times[2]
    if _LAST.match(msg):
        return times[-1]
    if _MORNING.search(msg):
        morning = [t for t in times if t < "12:00"]
        return morning[0] if morning else None
    if _EVENING.search(msg):
        late = [t for t in times if t >= "13:00"]
        return late[-1] if late else None
    return None


def chosen_time(history: Sequence[Dict[str, Any]], user_message: str) -> Optional[str]:
    """Bemor suhbatda tanlagan OXIRGI vaqt. Bot yangi vaqtlar taklif qilsa, oldingi tanlov bekor bo'ladi."""
    chosen: Optional[str] = None
    for row in history:
        text = str(row.get("message") or "")
        if row.get("sender") == "assistant":
            if is_slot_offer(text):
                chosen = None
        else:
            tm = message_time(text)
            if tm:
                chosen = tm
    tm_now = message_time(user_message)
    return tm_now or chosen


def pick_options(free_slots: Sequence[str], max_options: int = 3) -> List[str]:
    """2-3 ta bir-biridan uzoq (ertalab / kunduz / kechqurun) vaqt tanlaydi."""
    slots = sorted(dict.fromkeys(free_slots))
    if len(slots) <= max_options:
        return slots
    if max_options >= 3:
        return [slots[0], slots[len(slots) // 2], slots[-1]]
    return [slots[0], slots[-1]]
