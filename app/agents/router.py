"""Router: bemor xabarini to'g'ri agentga yo'naltiradi.

Tartib (birinchi mos kelgani tanlanadi):
  1. urgent     - kuchli og'riq, shish, to'xtamayotgan qon, isitma, nafas qiyinligi  -> TriageAgent
  2. human      - operator/administrator so'radi, norozi                             -> HandoffAgent
  3. manage     - qabulni bekor qilish / ko'chirish                                  -> ManageAgent
  4. location   - manzil / lokatsiya                                                 -> LocationAgent
  5. objection  - "qimmat", "o'ylab ko'raman"                                        -> ObjectionAgent
  6. booking    - qabulga yozilish va suhbat davomi (vaqt, ism, telefon)             -> BookingAgent
  7. info       - narx, xizmat, shifokor, ish vaqti, umumiy savollar                 -> InfoAgent
  8. greeting / thanks                                                               -> oddiy javob
Xavfsizlik bilan bog'liq qoidalar (1-2) har doim birinchi turadi.
Kalit so'zlar topilmasa, qisqa AI chaqiruvi bilan tasniflanadi; AI ishlamasa - info.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, Optional

from app.agents import llm
from app.agents.context import AgentContext
from app.agents.data import detect_need
from app.agents.prompt_loader import render
from app.agents.slots import is_slot_offer, message_time

logger = logging.getLogger("dentai.agents.router")

INTENTS = {
    "urgent", "human", "manage", "location", "objection",
    "booking", "info", "greeting", "thanks", "other", "phone_followup",
}


@dataclass
class Route:
    intent: str
    source: str  # "rule" | "llm" | "default"
    reason: str = ""


def norm(text: str) -> str:
    t = (text or "").lower().replace("ё", "е")
    t = re.sub(r"[ʻʼ’‘`´′]", "'", t)
    return re.sub(r"\s+", " ", t).strip()


def _rx(pattern: str) -> "re.Pattern[str]":
    return re.compile(pattern, re.IGNORECASE)


# ----------------------------------------------------------------------------- shoshilinch
_PAIN = _rx(r"(og'?r(?:iq|iy|ib|ish)\w*|оғри\w*|огри\w*|болит|болят|боль\w*|ноет|ноют)")
_INTENSE = _rx(
    r"(qattiq|kuchli|juda|chidab|chidol|chidam|toqat|dahshat|uxlay ?olmay|uxlolmay|jonim|o'?lay ?deb|"
    r"сильн\w*|невыносим\w*|очень|не могу терпеть|ужасн\w*|не сплю|"
    r"қаттиқ|кучли|жуда|чидаб|чидол)"
)
_SWELL = _rx(
    r"(shish(?:ib|di|gan|moqda|yapti|ish)\w*|yuzim shish|oqma\b|опух\w*|отек\w*|распух\w*|припух\w*|"
    r"шиш(?:иб|ди|ган)\w*)"
)
_BLEED = _rx(
    r"(qon\s+(?:ket(?:yapti|moqda|di|ib)|oq(?:yapti|moqda)|to'?xtamay\w*)|qon ketish\w*|"
    r"qonab\s+(?:turibdi|yotibdi|ketyapti)|кровь\s+(?:не\s+останавл\w*|идет|течет|льется)|кровотечен\w*|кровит|"
    r"қон\s+(?:кет\w*|оқ\w*|тўхтамай\w*))"
)
_BLEED_NEVER_STOPS = _rx(r"(to'?xtamay|не останавл|тўхтамай)")
_BLEED_MILD = _rx(r"(yuvganda|tozalaganda|chayganda|tish yuvish|щетк\w*|чистк\w*|при чистке|ювганда|тозалаганда)")
_FEVER = _rx(r"(isitma\w*|harorat\w*|temperatur\w*|температур\w*|лихорад\w*|\bжар\b|иситма\w*|ҳарорат\w*)")
_BREATH = _rx(
    r"(nafas\s*(?:ol\w*|qiyin\w*|siqil\w*)|bo'?g'?il\w*|задыха\w*|трудно дышать|не могу дышать|"
    r"нафас\s*(?:ол\w*|қийин\w*)|allergik)"
)

# ----------------------------------------------------------------------------- boshqa niyatlar
_HUMAN = _rx(
    r"(operator|administrator|\badmin\b|menejer|rahbar|egasi bilan|odam bilan|jonli odam|inson bilan|"
    r"haqiqiy odam|bosh vrach bilan|оператор|администратор|менеджер|живой человек|с человеком|"
    r"руководител\w*|директор\w*|pulimni qaytar\w*|pulni qaytar\w*|norozi\w*|возврат|верните деньги|недоволен|обман|"
    r"жалоб[ауы] на)"
)
_CANCEL = _rx(
    r"(bekor\s*qil\w*|bekor\s*bo'?l\w*|kela\s?olmayman|kelolmayman|bora\s?olmayman|borolmayman|"
    r"бекор\s*қил\w*|отмен\w*|не смогу прийти|не приду|не получится прийти)"
)
_RESCHED = _rx(
    r"(ko'?chir\w*|boshqa\s+(?:kun|vaqt|soat)\w*|vaqtni\s+o'?zgartir\w*|o'?zgartirmoqchi|кўчир\w*|"
    r"бошқа\s+(?:кун|вақт|соат)\w*|перенес\w*|другое\s+время|другой\s+день|изменить\s+время|сдвинуть)"
)
_ESC_PHONE_ASKED = _rx(r"(bog'lanishlari uchun telefon|боғланишлари учун телефон|чтобы мы могли с вами связаться)")
_CANCEL_ASKED = _rx(r"(uni bekor qilaymi|отменить её|уни бекор қилайми)")
_RESCHED_ASKED = _rx(r"(ko'chirish uchun|для переноса|кўчириш учун)")
_LOCATION = _rx(
    r"(manzil\w*|qayerda\w*|qaerda\w*|joylashgan\w*|lokatsiya\w*|lokasiya\w*|location|xarita\w*|mo'?ljal\w*|"
    r"yo'?l ko'?rsat\w*|qanday bor\w*|адрес\w*|где (?:вы )?(?:находит\w*|расположен\w*)|где вас|локаци\w*|"
    r"как добраться|как вас найти|қаерда\w*|жойлашган\w*|манзил\w*|харита\w*|мўлжал\w*)"
)
_OBJECTION = _rx(
    r"(qimmat\w*|arzonroq|arzon\s+emas|chegirma\w*|skidka|дорого|слишком дорого|дороговато|дешевле|скидк\w*|"
    r"подумаю|подумать|позже напишу|потом напишу|попозже|o'?ylab\s+ko'?r\w*|keyinroq|keyin\s+yozaman|"
    r"maslahatlashaman|ўйлаб\s+кўр\w*|кейинроқ|қиммат\w*)"
)
_BOOK_WORDS = _rx(
    r"(yozil\w*|yozing|yozib\s+qo'?y\w*|qabulga\w*|navbat\w*|bron\w*|bormoqchi\w*|kelmoqchi\w*|ko'?rikka|"
    r"konsultatsiyaga|uchrashuv|vaqt\s+(?:oling|ol\b|bering|olmoqchi)|записаться|запишите|запиши|записать|"
    r"хочу\s+(?:на\s+прием|прийти)|на\s+прием|запись|ёзил\w*|ёзинг|қабулга\w*|навбат\w*|келмоқчи\w*|бормоқчи\w*)"
)
_INFO = _rx(
    r"(narx\w*|qancha\w*|necha\s*(?:pul|so'?m)|puli\b|to'?lov\w*|muddatli|rassrochka|kafolat\w*|ish\s+vaqt\w*|"
    r"ishlaysiz\w*|soat\s+nechada|shifokor\w*|doktor\w*|vrach\w*|stomatolog\w*|xizmat\w*|davolash|plomba\w*|"
    r"implant\w*|breket\w*|tozalash\w*|oqartir\w*|tish\s+oldir\w*|kanal\w*|koronka\w*|vinir\w*|protez\w*|"
    r"цена\w*|стоимост\w*|сколько|стоит|прайс|рассрочк\w*|гаранти\w*|график\w*|режим работы|врач\w*|услуг\w*|"
    r"лечени\w*|пломб\w*|имплант\w*|брекет\w*|чистк\w*|отбелив\w*|удален\w*|нарх\w*|қанча\w*|кафолат\w*|"
    r"хизмат\w*|шифокор\w*)"
)
_GREETING = _rx(
    r"^\W*(assalomu\s+alaykum|assalom\w*|salom\w*|hayrli\s+\w+|здравствуй\w*|привет\w*|добрый\s+\w+|"
    r"ассалому\s+алайкум|салом\w*|хайрли\s+\w+|hello|hi)\W*$"
)
_THANKS = _rx(r"(rahmat\w*|raxmat\w*|tashakkur\w*|спасибо|благодар\w*|рахмат\w*|ташаккур\w*)")
_DATE_WORD = _rx(r"(bugun|ertaga|ertanga|indin|\b20\d{2}-\d{2}-\d{2}\b|сегодня|завтра|послезавтра|бугун|эртага|"
                 r"dushanba|seshanba|chorshanba|payshanba|juma\b|shanba|yakshanba|понедельник|вторник|среду|"
                 r"четверг|пятниц\w*|суббот\w*|воскресень\w*)")
_PHONE = _rx(r"(\+?998[\s\-()]?\d{2}|\b\d{2}[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}\b)")
_NO_WORD = _rx(r"^\W*(yo'?q|yoq|нет|йўқ|не надо|kerak emas)\W*$")
_DECLINE_FLOW = _rx(r"(\byo'?q\b|\bнет\b|\bйўқ\b|boshqa\s+(?:kun|vaqt)|другой\s+(?:день|время)|бошқа\s+(?:кун|вақт)|kerak emas)")
_ASKED_DETAILS = _rx(
    r"(ism-sharifingizni|имя и фамилию|исм-шарифингизни|telefon raqamingizni|номер телефона|телефон рақамингизни)"
)
_BOOKING_Q = _rx(
    r"(qulay|yozib qo'?y|ism-sharif|telefon raqam|qaysi (?:kun|vaqt|soat)|kela olasizmi|bo'sh vaqt|"
    r"удобн|записать вас|имя и фамилию|номер телефона|какой день|какое время|"
    r"қулай|ёзиб қўй|исм-шариф|телефон рақам|қайси (?:кун|вақт|соат)|bezovta qilyapti|беспокоит|безовта қиляпти)"
)


def is_urgent(text: str) -> bool:
    t = norm(text)
    if _BREATH.search(t) or _FEVER.search(t) or _SWELL.search(t):
        return True
    if _BLEED.search(t):
        # tish yuvganda qon ketishi - shoshilinch emas; lekin "to'xtamayapti" bo'lsa - shoshilinch
        return not (_BLEED_MILD.search(t) and not _BLEED_NEVER_STOPS.search(t))
    return bool(_PAIN.search(t) and _INTENSE.search(t))


def _looks_like_answer(ctx: AgentContext, t: str) -> bool:
    """Xabar bot savoliga javobga o'xshaydimi: vaqt, sana, telefon, ha/yo'q, qisqa ism."""
    from app.ai_agent import is_explicit_confirmation  # kech import: aylanma importni oldini oladi

    if message_time(ctx.user_message) or _DATE_WORD.search(t) or _PHONE.search(ctx.user_message):
        return True
    if is_explicit_confirmation(ctx.user_message) or _NO_WORD.match(t):
        return True
    words = t.split()
    if 1 <= len(words) <= 4 and "?" not in t and re.fullmatch(r"[a-zа-яёўқғҳ'\-,. ]+", t):
        return True
    return False


def route(ctx: AgentContext, has_active_appointment: bool) -> Route:
    t = norm(ctx.user_message)
    last_bot = norm(ctx.last_assistant_message)

    if is_urgent(t):
        return Route("urgent", "rule", "shoshilinch belgi")
    if _HUMAN.search(t):
        return Route("human", "rule", "operator/norozilik")
    if _ESC_PHONE_ASKED.search(last_bot) and _PHONE.search(ctx.user_message):
        return Route("phone_followup", "rule", "eskalatsiyadan keyin telefon yuborildi")

    # qabulni boshqarish: bot oldin bekor/ko'chirish haqida so'ragan bo'lsa - davom ettiramiz
    if _CANCEL_ASKED.search(last_bot) or _RESCHED_ASKED.search(last_bot):
        return Route("manage", "rule", "manage davomi")
    negotiating_slots = is_slot_offer(ctx.last_assistant_message)
    if (_CANCEL.search(t) or (_RESCHED.search(t) and not negotiating_slots)) and has_active_appointment:
        return Route("manage", "rule", "bekor qilish/ko'chirish")

    if _LOCATION.search(t):
        return Route("location", "rule", "manzil so'raldi")
    if _OBJECTION.search(t):
        return Route("objection", "rule", "e'tiroz")
    if _BOOK_WORDS.search(t):
        return Route("booking", "rule", "qabulga yozilish")

    answer_like = _looks_like_answer(ctx, t)
    in_flow = bool(_BOOKING_Q.search(last_bot))

    # Bot ism yoki telefon so'ragan bo'lsa, har qanday javob (hatto noto'g'ri ism/taxallus) qabulga yozish davomi
    if _ASKED_DETAILS.search(last_bot) and not _INFO.search(t):
        return Route("booking", "rule", "ism/telefon so'ralgan")
    # Bot vaqt taklif qilganda "yo'q", "boshqa kun" deyilsa - boshqa vaqt taklif qilinadi
    if in_flow and _DECLINE_FLOW.search(t) and not _INFO.search(t):
        return Route("booking", "rule", "taklif rad etildi")

    if _INFO.search(t) and not answer_like:
        return Route("info", "rule", "ma'lumot savoli")
    if _GREETING.match(t) and len(t.split()) <= 4:
        return Route("greeting", "rule", "salom")
    if _THANKS.search(t) and len(t.split()) <= 6 and not (message_time(t) or _DATE_WORD.search(t)):
        return Route("thanks", "rule", "rahmat")
    if in_flow and (answer_like or detect_need([ctx.user_message])) and not _INFO.search(t):
        return Route("booking", "rule", "suhbat davomi")
    if answer_like and (message_time(ctx.user_message) or _DATE_WORD.search(t)):
        return Route("booking", "rule", "sana/vaqt aytildi")

    # shikoyat/xizmat aytildi, lekin savol emas -> info (voronkaning 2-3 bosqichi)
    if detect_need([ctx.user_message]):
        return Route("info", "rule", "ehtiyoj aytildi")

    llm_intent = _classify_with_llm(ctx)
    if llm_intent:
        return Route(llm_intent, "llm")
    return Route("info", "default", "noaniq")


def _classify_with_llm(ctx: AgentContext) -> Optional[str]:
    if len(ctx.user_message.strip()) < 2:
        return "other"
    system = render("router", last_bot=ctx.last_assistant_message[:300] or "(yo'q)")
    raw = llm.generate(
        system,
        [{"role": "user", "text": ctx.user_message}],
        temperature=0.0,
        max_output_tokens=60,
        json_mode=True,
        models=llm.router_models(),
    )
    if not raw:
        return None
    try:
        data: Dict[str, Any] = json.loads(re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.MULTILINE).strip())
        intent = str(data.get("intent") or "").strip().lower()
    except Exception:
        logger.warning("Router AI javobi JSON emas: %r", raw[:100])
        return None
    # "manage" (bekor qilish/ko'chirish) faqat faol qabul bor bo'lganda kalit so'z qoidasi orqali tanlanadi.
    # "urgent"/"human" ni AI topsa ham qabul qilamiz: xavfsizlik uchun ortiqcha ehtiyot afzal.
    if intent in INTENTS and intent != "manage":
        return intent
    return None
