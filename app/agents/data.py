"""Bazadan o'qish va matnni tahlil qiluvchi yordamchilar (agentlar uchun)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from app.database import get_db_connection

INACTIVE_STATUSES = {"cancelled", "canceled", "no_show", "attended", "completed"}

# Shikoyat yoki xizmat so'zlari: bemor ehtiyojini aytganini bildiradi
_NEED_RE = re.compile(
    r"(og'?ri|ogri|tish|plomba|kariyes|implant|breket|tozala|oqart|oldir|sug'?ur|kanal|pulpit|"
    r"protez|koronka|vinir|ko'?rik|konsultatsiya|maslahat|qiyshiq|milk|rentgen|tomograf|shish|"
    r"оғри|тиш|пломба|кўрик|"
    r"боль|болит|зуб|пломб|кариес|имплант|брекет|чистк|отбел|удал|канал|протез|коронк|винир|осмотр|"
    r"консультац|десн|рентген)",
    re.IGNORECASE,
)

_GENERIC_STEMS = {"stomat", "tishla", "davola", "diagno", "rentge", "profes", "birlam", "лечени", "первич", "диагно", "профес", "стомат"}

_CATEGORY_KEYWORDS = {
    "terapiya": r"plomba|kariyes|kanal|pulpit|пломб|кариес|канал|пульпит|пломба|қариес",
    "implantatsiya": r"implant|имплант",
    "ortodontiya": r"breket|elayner|qiyshiq|брекет|элайнер|кривы|прикус",
    "estetika": r"vinir|koronka|zirkon|oqartir|виниры?|коронк|циркон|отбел|эстетик",
    "gigiyena": r"tozala|gigiyen|airflow|тозала|чистк|гигиен|налет",
    "jarrohlik": r"oldir|sug'?ur|aql tish|jarroh|удал|мудрост|хирург|олдир",
    "konsultatsiya": r"ko'?rik|konsultatsiya|rentgen|tomograf|осмотр|консультац|рентген|кўрик",
    "maxsus": r"\bbola|farzand|детск|ребен|бола",
}


def detect_need(texts: Iterable[str]) -> bool:
    """Bemor ehtiyoji yoki shikoyatini aytganmi (og'riq, plomba, implant, ko'rik ...)."""
    return any(_NEED_RE.search(t or "") for t in texts)


def find_services(text: str, services: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Xabarga mos xizmatlarni topadi: kategoriya kalit so'zlari yoki xizmat nomidagi so'zlar bo'yicha."""
    low = (text or "").lower().replace("ё", "е")
    found: List[Dict[str, Any]] = []
    for svc in services:
        cat = str(svc.get("category") or "").lower()
        kw = _CATEGORY_KEYWORDS.get(cat)
        hit = bool(kw and re.search(kw, low))
        if not hit:
            # Umumiy so'zlar ("tish", "stomatologiya", "davolash") xizmatga tasodifan mos kelib qolmasin
            tokens = re.findall(r"[a-zа-яёўқғҳ']{7,}", f"{svc.get('name_uz', '')} {svc.get('name_ru', '')}".lower())
            hit = any(tok[:6] in low for tok in tokens if tok[:6] not in _GENERIC_STEMS)
        if hit:
            found.append(svc)
    return found


def format_price(value: int) -> str:
    return f"{int(value):,}".replace(",", " ")


def get_active_appointment(session_id: str, phone: str, now: datetime) -> Optional[Dict[str, Any]]:
    """Shu suhbat (user_id) egasining eng yaqin kelajakdagi, bekor qilinmagan qabuli.

    Xavfsizlik: telefon raqami bo'yicha QIDIRILMAYDI - aks holda kimdir birovning raqamini yozib,
    uning qabulini bekor qilishi yoki ko'chirishi mumkin bo'lardi. `phone` parametri moslik uchun qoldirilgan.
    """
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT * FROM appointments
            WHERE user_id = ?
            ORDER BY appointment_date ASC, appointment_time ASC
            """,
            (str(session_id),),
        )
        rows = [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()

    today = now.strftime("%Y-%m-%d")
    hm = now.strftime("%H:%M")
    upcoming = []
    for r in rows:
        if str(r.get("status") or "").lower() in INACTIVE_STATUSES:
            continue
        d = str(r.get("appointment_date") or "")
        tm = str(r.get("appointment_time") or "00:00")
        if not re.match(r"^20\d{2}-\d{2}-\d{2}$", d):
            continue
        if d > today or (d == today and tm >= hm):
            upcoming.append(r)
    return upcoming[0] if upcoming else None


def has_recent_open_escalation(session_id: str, hours: int = 6) -> bool:
    """Shu bemor uchun yaqinda ochilgan (hal qilinmagan) eskalatsiya bormi - takroriy xabarni oldini oladi."""
    since = (datetime.utcnow() - timedelta(hours=hours)).isoformat()
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM escalations WHERE session_id = ? AND status = 'open' AND created_at >= ?",
            (str(session_id), since),
        )
        row = cur.fetchone()
        return bool(row and row["cnt"] > 0)
    finally:
        conn.close()


def clinic_phone_digits(clinic: Dict[str, Any]) -> set:
    digits = re.sub(r"\D", "", str(clinic.get("phone") or ""))
    return {digits} if digits else set()


def doctor_name_tokens(doctors: List[Dict[str, Any]]) -> set:
    toks = set()
    for d in doctors:
        for part in re.split(r"[\s.]+", str(d.get("name") or "")):
            if len(part) > 2:
                toks.add(part.lower())
    toks.add("dr")
    return toks
