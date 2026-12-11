"""Javob tekshiruvchisi (guard).

AI yozgan matn bemorga yuborilishidan OLDIN shu yerda qoidalar bo'yicha tekshiriladi.
Buzilish topilsa - AI'dan bir marta qayta yozish so'raladi, yana buzilsa - tayyor shablon yuboriladi.
Shu tariqa bot "umuman xato qilmaydi": noto'g'ri narx, to'qilgan vaqt, dori maslahati,
yolg'on "yozib qo'ydim" yoki boshqa tildagi javob bemorga yetib bormaydi.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Set

# --------------------------------------------------------------------------- belgilar
_CYR = re.compile(r"[А-Яа-яЁёЎўҚқҒғҲҳ]")
_LAT = re.compile(r"[A-Za-z]")
_UZ_CYR_ONLY = re.compile(r"[ЎўҚқҒғҲҳ]")
_RU_MARKERS = (" что ", " это ", " для ", " ваш", "пожалуйста", "спасибо", "здравствуйте", " как ", " или ")

_TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
_ISO_DATE_RE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")
_PHONE_RE = re.compile(r"\+?\s?998[\d\s\-()]{8,14}\d")

_MED_RE = re.compile(
    r"(paracetamol|parasetamol|analgin|ibuprofen|nimesil|ketanov|ketorol|diklofenak|"
    r"amoksitsillin|amoksiklav|azitromitsin|antibiotik|"
    r"og'riq qoldiruvchi\s+(?:tabletka|dori|vosita|preparat)|"
    r"tabletka(?:ni)?\s+ich|dori(?:ni)?\s+ich|ichib yuboring|dozasi|dozada|"
    r"\d+\s?mg\b|"
    r"парацетамол|анальгин|ибупрофен|нимесил|кетанов|кеторол|диклофенак|амоксициллин|азитромицин|"
    r"антибиотик|обезболивающ(?:ее|ие|им)\s+(?:таблетк|препарат|средств)|выпейте|примите\s+(?:таблет|лекарств)|"
    r"\d+\s?мг\b|"
    r"парацетамол|оғриқ қолдирувчи\s+(?:таблетка|дори)|таблетка\s+ичинг|дори\s+ичинг)",
    re.IGNORECASE,
)

_DISEASES = (
    r"pulpit|periodontit|kariyes|gingivit|flyus|abssess|periostit|osteomielit|stomatit|parodontoz|"
    r"пульпит|пародонтит|кариес|гингивит|флюс|абсцесс|периостит|стоматит|пародонтоз|"
    r"пулпит|кариес"
)
_DIAGNOSIS_RE = re.compile(
    rf"(?:sizda|sizning\s+tishingizda|сизда|у\s+вас|bu|это|бу)\s+(?:[\w'’ʻ`-]+\s+){{0,3}}(?:{_DISEASES})\b",
    re.IGNORECASE,
)

_BOOKING_CLAIM_RE = re.compile(
    r"(yozib qo'ydim|yozib qo'ydik|yozildingiz|band qildim|band qilindi|bron qildim|bron qilindi|"
    r"qabulingiz tasdiqlandi|qabulga yozildi|ro'yxatga oldim|"
    r"ёзиб қўйдим|ёзилдингиз|банд қилдим|банд қилинди|қабулингиз тасдиқланди|"
    r"записала вас|записал вас|вы записаны|запись подтвержд|забронировал|записала на)",
    re.IGNORECASE,
)

_PLACEHOLDER_RE = re.compile(r"\{\{|\}\}|\[NEED_ADMIN\]|\[ESCALATE|\bNone\b|\bnull\b|undefined", re.IGNORECASE)
_PHONE_ASK_RE = re.compile(r"telefon raqam|raqamingiz|телефон|номер телефона|рақамингиз", re.IGNORECASE)
_DR_RE = re.compile(r"\bDr\.?\s+([A-Z][\w'’ʻ`-]+)(?:\s+([A-Z][\w'’ʻ`-]+))?")

_PRICE_WORD_RE = re.compile(r"(dan\b|boshlang|от\s|начина|бошла|дан\b|so'mdan|сўмдан|сумм?\s)", re.IGNORECASE)
_PRICE_SPACED = re.compile(r"(?<![\d:])(\d{1,3}(?:[ \u00a0.,]\d{3})+)(?![\d:])")
_PRICE_PLAIN = re.compile(r"(?<![\d:.,-])(\d{4,9})(?![\d:.,-])")
_PRICE_MING = re.compile(r"(\d{1,4}(?:[.,]\d+)?)\s*(?:ming|минг|тыс\.?|тысяч)", re.IGNORECASE)
_PRICE_MLN = re.compile(r"(\d{1,2}(?:[.,]\d+)?)\s*(?:mln|million|миллион|млн)", re.IGNORECASE)


@dataclass
class GuardRules:
    lang: str = "uz_lat"
    allowed_prices: Set[int] = field(default_factory=set)
    allowed_times: Optional[Set[str]] = None  # None - vaqt tekshirilmaydi
    required_times: Set[str] = field(default_factory=set)  # reply ichida albatta bo'lishi kerak
    allowed_doctor_tokens: Set[str] = field(default_factory=set)
    allowed_phone_digits: Set[str] = field(default_factory=set)
    service_names: List[str] = field(default_factory=list)  # tashxis tekshiruvidan chiqariladi
    max_sentences: int = 4
    max_questions: int = 1
    min_questions: int = 0
    first_reply: bool = False  # bemorga birinchi javob: telefon so'ralmasin


# --------------------------------------------------------------------------- tozalash
def clean_reply(text: str) -> str:
    """Markdown, rol belgilari va ortiqcha bo'sh joylarni olib tashlaydi."""
    if not text:
        return ""
    t = text.strip()
    t = re.sub(r"^```[a-z]*\n?|```$", "", t, flags=re.MULTILINE).strip()
    t = t.replace("**", "").replace("__", "").replace("`", "")
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.MULTILINE)
    t = re.sub(r"^\s*[-•*]\s+", "", t, flags=re.MULTILINE)
    t = re.sub(r"^(?:Malika|Sen|Assistant|Bot|Javob)\s*:\s*", "", t, flags=re.IGNORECASE)
    if len(t) >= 2 and t[0] in "\"«“" and t[-1] in "\"»”":
        t = t[1:-1].strip()
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


# --------------------------------------------------------------------------- yordamchilar
def count_sentences(text: str) -> int:
    t = re.sub(r"\bDr\.", "Dr", text)
    t = re.sub(r"(?<=\d)[.,](?=\d)", "", t)
    parts = [p for p in re.split(r"(?<=[.!?…])\s+|\n+", t) if re.search(r"\w", p)]
    return len(parts)


def extract_times(text: str) -> Set[str]:
    return {f"{int(h):02d}:{m}" for h, m in _TIME_RE.findall(text)}


def extract_prices(text: str) -> Set[int]:
    """Matndagi pul miqdorlarini (so'm) butun songa aylantiradi."""
    t = _ISO_DATE_RE.sub(" ", text)
    t = _PHONE_RE.sub(" ", t)
    t = _TIME_RE.sub(" ", t)
    found: Set[int] = set()
    for m in _PRICE_MLN.finditer(t):
        found.add(int(round(float(m.group(1).replace(",", ".")) * 1_000_000)))
    t = _PRICE_MLN.sub(" ", t)
    for m in _PRICE_MING.finditer(t):
        found.add(int(round(float(m.group(1).replace(",", ".")) * 1_000)))
    t = _PRICE_MING.sub(" ", t)
    for m in _PRICE_SPACED.finditer(t):
        found.add(int(re.sub(r"\D", "", m.group(1))))
    t = _PRICE_SPACED.sub(" ", t)
    for m in _PRICE_PLAIN.finditer(t):
        v = int(m.group(1))
        if 1900 <= v <= 2100:  # yil
            continue
        found.add(v)
    return {v for v in found if v >= 1000}


def _script_violation(text: str, lang: str) -> Optional[str]:
    cyr = len(_CYR.findall(text))
    lat = len(_LAT.findall(text))
    total = cyr + lat
    if total < 6:
        return None
    if lang == "uz_lat":
        if cyr / total > 0.15:
            return "javob lotin alifbosida bo'lishi kerak edi (kirill aralashgan)"
    else:
        if lat / total > 0.35:
            return "javob kirill alifbosida bo'lishi kerak edi (lotin aralashgan)"
        low = f" {text.lower()} "
        if lang == "ru" and _UZ_CYR_ONLY.search(text):
            return "javob rus tilida bo'lishi kerak edi (o'zbekcha harflar bor)"
        if lang == "uz_cyr" and any(mk in low for mk in _RU_MARKERS) and not _UZ_CYR_ONLY.search(text):
            return "javob o'zbek (kirill) tilida bo'lishi kerak edi, rus tilida yozilgan"
    return None


# --------------------------------------------------------------------------- asosiy tekshiruv
def check_reply(reply: str, rules: GuardRules) -> List[str]:
    """Buzilishlar ro'yxatini qaytaradi. Bo'sh ro'yxat = javob toza."""
    v: List[str] = []
    text = reply or ""

    if len(text.strip()) < 8:
        return ["javob juda qisqa yoki bo'sh"]
    if len(text) > 900:
        v.append("javob juda uzun (900 belgidan oshdi)")
    if _PLACEHOLDER_RE.search(text):
        v.append("javobda to'ldirilmagan joy yoki texnik belgi qoldi")

    # til
    sv = _script_violation(text, rules.lang)
    if sv:
        v.append(sv)

    # uzunlik va savollar
    if count_sentences(text) > rules.max_sentences:
        v.append(f"{rules.max_sentences} jumladan oshdi")
    q = text.count("?")
    if q > rules.max_questions:
        v.append("bir xabarda bittadan ko'p savol berildi")
    if q < rules.min_questions:
        v.append("oxirida savol bo'lishi kerak edi")

    # tibbiy cheklov
    if _MED_RE.search(text):
        v.append("dori/antibiotik/doza tavsiya qilindi (taqiqlangan)")
    scrubbed = text.lower()
    for name in rules.service_names:
        scrubbed = scrubbed.replace(name.lower(), " ")
    if _DIAGNOSIS_RE.search(scrubbed):
        v.append("tashxis qo'yildi (taqiqlangan)")

    # yolg'on bron tasdig'i
    if _BOOKING_CLAIM_RE.search(text):
        v.append("qabul tasdiqlangandek yozildi, aslida tizim hali yozmagan")

    # narx
    prices = extract_prices(text)
    if prices:
        bad = sorted(p for p in prices if p not in rules.allowed_prices)
        if bad:
            v.append(f"ro'yxatda yo'q narx yozildi: {bad}")
        elif not _PRICE_WORD_RE.search(text):
            v.append("narx 'boshlang'ich ... so'mdan' ko'rinishida aytilmadi")

    # vaqt
    times = extract_times(text)
    if rules.allowed_times is not None:
        bad_t = sorted(t for t in times if t not in rules.allowed_times)
        if bad_t:
            v.append(f"ro'yxatda yo'q vaqt yozildi: {bad_t}")
    missing = sorted(t for t in rules.required_times if t not in times)
    if missing:
        v.append(f"taklif qilinadigan vaqtlar javobga kiritilmadi: {missing}")

    # shifokor ismi
    if rules.allowed_doctor_tokens:
        for m in _DR_RE.finditer(text):
            for tok in filter(None, m.groups()):
                if tok.lower() not in rules.allowed_doctor_tokens:
                    v.append(f"bazada yo'q shifokor ismi yozildi: {tok}")
                    break

    # telefon
    for m in _PHONE_RE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if rules.allowed_phone_digits and digits not in rules.allowed_phone_digits:
            v.append("bazada yo'q telefon raqami yozildi")
            break

    # birinchi javobda telefon so'ralmasin
    if rules.first_reply and _PHONE_ASK_RE.search(text):
        v.append("birinchi xabarda telefon raqam so'ralmasligi kerak")

    return v


def explain(violations: Iterable[str]) -> str:
    return "; ".join(violations)
