"""Qat'iy (AI ishtirok etmaydigan) javob shablonlari: o'zbek lotin, o'zbek kirill, rus.

DIQQAT - ba'zi iboralar eski koddagi aniqlash mexanizmlariga bog'liq:
  * ASK_NAME  tarkibida "ism-sharifingizni" / "имя и фамилию" / "исм-шарифингизни" bo'lishi shart
    (extract_booking_context_from_history shu iboralar bo'yicha "ism so'raldi" deb biladi).
  * Bekor qilish tasdig'i so'ralganda "tasdiqlash uchun", "aniq kela olasizmi" kabi
    BRON tasdig'iga xos iboralarni ISHLATMANG - aks holda eski mantiq "Ha" javobini bron deb tushunadi.
"""
from __future__ import annotations

from typing import Dict, List

LANGS = ("uz_lat", "uz_cyr", "ru")

T: Dict[str, Dict[str, str]] = {
    # ---------------------------------------------------------------- oddiy
    "greeting": {
        "uz_lat": "Assalomu alaykum! {clinic} klinikasiga xush kelibsiz 😊 Sizga qanday yordam bera olaman?",
        "uz_cyr": "Ассалому алайкум! {clinic} клиникасига хуш келибсиз 😊 Сизга қандай ёрдам бера оламан?",
        "ru": "Здравствуйте! Добро пожаловать в клинику {clinic} 😊 Чем могу вам помочь?",
    },
    "thanks": {
        "uz_lat": "Arzimaydi! Yana savollaringiz bo'lsa, bemalol yozing. Sog'lom tabassum tilayman 😊",
        "uz_cyr": "Арзимайди! Яна саволларингиз бўлса, бемалол ёзинг. Соғлом табассум тилайман 😊",
        "ru": "Пожалуйста! Если появятся вопросы, пишите в любое время. Здоровой вам улыбки 😊",
    },
    "other": {
        "uz_lat": "Sizni to'g'ri tushunishim uchun aniqroq yozing, iltimos. Sizni aynan nima bezovta qilyapti yoki qaysi xizmat kerak?",
        "uz_cyr": "Сизни тўғри тушуниш учун аниқроқ ёзинг, илтимос. Сизни айнан нима безовта қиляпти ёки қайси хизмат керак?",
        "ru": "Чтобы я правильно вас поняла, напишите, пожалуйста, подробнее. Что именно вас беспокоит или какая услуга нужна?",
    },
    "need_admin": {
        "uz_lat": "Kechirasiz, bu ma'lumotni administratorimizdan aniqlashtirib, sizga tez orada xabar beraman.",
        "uz_cyr": "Кечирасиз, бу маълумотни администраторимиздан аниқлаштириб, сизга тез орада хабар бераман.",
        "ru": "Извините, я уточню эту информацию у администратора и скоро сообщу вам.",
    },
    # ---------------------------------------------------------------- shoshilinch
    "triage_no_phone": {
        "uz_lat": "Sizni juda yaxshi tushunaman, bunday holat bezovta qiladi. Ma'lumotingizni hoziroq administratorimizga va shifokorga yubordim, ular siz bilan tez orada bog'lanadi. Bog'lanishlari uchun telefon raqamingizni (+998...) yozib yuboring. Ahvolingiz og'irlashsa, darhol 103 ga qo'ng'iroq qiling.",
        "uz_cyr": "Сизни жуда яхши тушунаман, бундай ҳолат безовта қилади. Маълумотингизни ҳозироқ администраторимизга ва шифокорга юбордим, улар сиз билан тез орада боғланади. Боғланишлари учун телефон рақамингизни (+998...) ёзиб юборинг. Аҳволингиз оғирлашса, дарҳол 103 га қўнғироқ қилинг.",
        "ru": "Я вас очень понимаю, такое состояние сильно беспокоит. Я уже передала ваше обращение администратору и врачу, с вами скоро свяжутся. Напишите, пожалуйста, ваш номер телефона (+998...), чтобы мы могли с вами связаться. Если состояние ухудшится, сразу звоните на 103.",
    },
    "triage_phone": {
        "uz_lat": "Sizni juda yaxshi tushunaman, bunday holat bezovta qiladi. Ma'lumotingizni hoziroq administratorimizga va shifokorga yubordim, ular {phone} raqamingizga tez orada qo'ng'iroq qilishadi. Ahvolingiz og'irlashsa, darhol 103 ga qo'ng'iroq qiling.",
        "uz_cyr": "Сизни жуда яхши тушунаман, бундай ҳолат безовта қилади. Маълумотингизни ҳозироқ администраторимизга ва шифокорга юбордим, улар {phone} рақамингизга тез орада қўнғироқ қилишади. Аҳволингиз оғирлашса, дарҳол 103 га қўнғироқ қилинг.",
        "ru": "Я вас очень понимаю, такое состояние сильно беспокоит. Я уже передала ваше обращение администратору и врачу, они скоро позвонят на номер {phone}. Если состояние ухудшится, сразу звоните на 103.",
    },
    "triage_repeat": {
        "uz_lat": "Xabaringiz administratorimizga yetkazilgan, tez orada siz bilan bog'lanishadi. Iltimos, telefoningiz yoningizda bo'lsin. Ahvolingiz og'irlashsa, darhol 103 ga qo'ng'iroq qiling.",
        "uz_cyr": "Хабарингиз администраторимизга етказилган, тез орада сиз билан боғланишади. Илтимос, телефонингиз ёнингизда бўлсин. Аҳволингиз оғирлашса, дарҳол 103 га қўнғироқ қилинг.",
        "ru": "Ваше сообщение уже передано администратору, с вами скоро свяжутся. Пожалуйста, держите телефон рядом. Если состояние ухудшится, сразу звоните на 103.",
    },
    # ---------------------------------------------------------------- operator
    "handoff_no_phone": {
        "uz_lat": "Albatta, xabaringizni administratorimizga yubordim, tez orada siz bilan bog'lanishadi. Bog'lanishlari uchun telefon raqamingizni (+998...) yozib yuboring.",
        "uz_cyr": "Албатта, хабарингизни администраторимизга юбордим, тез орада сиз билан боғланишади. Боғланишлари учун телефон рақамингизни (+998...) ёзиб юборинг.",
        "ru": "Конечно, я передала ваше сообщение администратору, с вами скоро свяжутся. Напишите, пожалуйста, ваш номер телефона (+998...), чтобы мы могли с вами связаться.",
    },
    "handoff_phone": {
        "uz_lat": "Albatta, xabaringizni administratorimizga yubordim. Ular {phone} raqamingiz orqali tez orada siz bilan bog'lanishadi.",
        "uz_cyr": "Албатта, хабарингизни администраторимизга юбордим. Улар {phone} рақамингиз орқали тез орада сиз билан боғланишади.",
        "ru": "Конечно, я передала ваше сообщение администратору. Он скоро свяжется с вами по номеру {phone}.",
    },
    "phone_received": {
        "uz_lat": "Rahmat! Raqamingizni administratorimizga yetkazdim, tez orada siz bilan bog'lanishadi.",
        "uz_cyr": "Раҳмат! Рақамингизни администраторимизга етказдим, тез орада сиз билан боғланишади.",
        "ru": "Спасибо! Я передала ваш номер администратору, с вами скоро свяжутся.",
    },
    # ---------------------------------------------------------------- lokatsiya
    "location": {
        "uz_lat": "📍 Manzilimiz: {address}\nMo'ljal: {landmark}\n🗺 Xarita: {maps}\nKo'rikka qaysi kun va soatga yozib qo'yay?",
        "uz_cyr": "📍 Манзилимиз: {address}\nМўлжал: {landmark}\n🗺 Харита: {maps}\nКўрикка қайси кун ва соатга ёзиб қўяй?",
        "ru": "📍 Наш адрес: {address}\nОриентир: {landmark}\n🗺 Карта: {maps}\nНа какой день и время записать вас на приём?",
    },
    # ---------------------------------------------------------------- qabulni boshqarish
    "no_appointment": {
        "uz_lat": "Sizning faol qabulingiz topilmadi. Yangi qabulga yozib qo'yaymi?",
        "uz_cyr": "Сизнинг фаол қабулингиз топилмади. Янги қабулга ёзиб қўяйми?",
        "ru": "Активной записи на ваше имя не найдено. Записать вас на новый приём?",
    },
    "cancel_ask": {
        "uz_lat": "Qabulingiz: {date}, soat {time} ({doctor}). Uni bekor qilaymi? «Ha» yoki «Yo'q» deb javob bering.",
        "uz_cyr": "Қабулингиз: {date}, соат {time} ({doctor}). Уни бекор қилайми? «Ҳа» ёки «Йўқ» деб жавоб беринг.",
        "ru": "Ваша запись: {date}, {time} ({doctor}). Отменить её? Ответьте «Да» или «Нет».",
    },
    "cancel_done": {
        "uz_lat": "Qabulingiz bekor qilindi. Kerak bo'lsa, istalgan vaqt yozing, yangi vaqt topib beraman.",
        "uz_cyr": "Қабулингиз бекор қилинди. Керак бўлса, исталган вақт ёзинг, янги вақт топиб бераман.",
        "ru": "Ваша запись отменена. Если понадобится, напишите в любое время, подберу новое время.",
    },
    "cancel_abort": {
        "uz_lat": "Yaxshi, qabulingiz o'z kuchida qoladi. Sizni {date}, soat {time} da kutamiz.",
        "uz_cyr": "Яхши, қабулингиз ўз кучида қолади. Сизни {date}, соат {time} да кутамиз.",
        "ru": "Хорошо, ваша запись остаётся в силе. Ждём вас {date} в {time}.",
    },
    "resched_ask": {
        "uz_lat": "Qabulingiz: {date}, soat {time} ({doctor}). Ko'chirish uchun {newdate} kuni {options} bo'sh. Qaysi biri qulay?",
        "uz_cyr": "Қабулингиз: {date}, соат {time} ({doctor}). Кўчириш учун {newdate} куни {options} бўш. Қайси бири қулай?",
        "ru": "Ваша запись: {date}, {time} ({doctor}). Для переноса {newdate} свободно: {options}. Что вам удобно?",
    },
    "resched_done": {
        "uz_lat": "Qabulingiz {date}, soat {time} ga ko'chirildi ({doctor}). Sizni kutamiz!",
        "uz_cyr": "Қабулингиз {date}, соат {time} га кўчирилди ({doctor}). Сизни кутамиз!",
        "ru": "Ваша запись перенесена на {date}, {time} ({doctor}). Ждём вас!",
    },
    # ---------------------------------------------------------------- qabulga yozish
    "ask_need": {
        "uz_lat": "Albatta, sizga qulay vaqtni topib beraman. Avval ayting, sizni nima bezovta qilyapti yoki qaysi xizmat kerak?",
        "uz_cyr": "Албатта, сизга қулай вақтни топиб бераман. Аввал айтинг, сизни нима безовта қиляпти ёки қайси хизмат керак?",
        "ru": "Конечно, подберу вам удобное время. Сначала расскажите, что вас беспокоит или какая услуга нужна?",
    },
    "offer_slots": {
        "uz_lat": "{doctor} ({specialty}) {date} uchun bo'sh vaqtlar: {options}. Qaysi biri sizga qulay?",
        "uz_cyr": "{doctor} ({specialty}) {date} учун бўш вақтлар: {options}. Қайси бири сизга қулай?",
        "ru": "У врача {doctor} ({specialty}) на {date} свободно: {options}. Какое время вам удобно?",
    },
    "slot_taken": {
        "uz_lat": "Afsuski, bu vaqt band yoki mavjud emas. {date} uchun {options} bo'sh. Qaysi biri qulay?",
        "uz_cyr": "Афсуски, бу вақт банд ёки мавжуд эмас. {date} учун {options} бўш. Қайси бири қулай?",
        "ru": "К сожалению, это время занято или недоступно. На {date} свободно: {options}. Что вам удобно?",
    },
    "no_slots": {
        "uz_lat": "Afsuski, yaqin kunlarga bo'sh vaqt topilmadi. Administratorimiz sizga qulay vaqtni topib, tez orada bog'lanadi.",
        "uz_cyr": "Афсуски, яқин кунларга бўш вақт топилмади. Администраторимиз сизга қулай вақтни топиб, тез орада боғланади.",
        "ru": "К сожалению, на ближайшие дни свободного времени не нашлось. Администратор подберёт удобное время и скоро свяжется с вами.",
    },
    "ask_name": {
        "uz_lat": "Qabulga to'g'ri yozish uchun ism-sharifingizni yozib yuboring (masalan: Jasur Aliyev).",
        "uz_cyr": "Қабулга тўғри ёзиш учун исм-шарифингизни ёзиб юборинг (масалан: Жасур Алиев).",
        "ru": "Чтобы правильно записать вас, подскажите, пожалуйста, ваши имя и фамилию (например: Жасур Алиев).",
    },
    "ask_name_retry": {
        "uz_lat": "Iltimos, ism va familiyangizni to'liq yozing (masalan: Jasur Aliyev). Taxallus emas, haqiqiy ism-sharifingizni yozing.",
        "uz_cyr": "Илтимос, исм ва фамилиянгизни тўлиқ ёзинг (масалан: Жасур Алиев). Тахаллус эмас, ҳақиқий исм-шарифингизни ёзинг.",
        "ru": "Пожалуйста, напишите ваши настоящие имя и фамилию полностью (например: Жасур Алиев), а не никнейм.",
    },
    "ask_phone": {
        "uz_lat": "Rahmat, {name}! Endi bog'lanish uchun telefon raqamingizni (+998...) yozib yuboring.",
        "uz_cyr": "Раҳмат, {name}! Энди боғланиш учун телефон рақамингизни (+998...) ёзиб юборинг.",
        "ru": "Спасибо, {name}! Теперь напишите, пожалуйста, ваш номер телефона (+998...) для связи.",
    },
    "ask_phone_retry": {
        "uz_lat": "Raqam to'liq ko'rinmadi. Iltimos, telefon raqamingizni shu ko'rinishda yozing: +998 90 123 45 67.",
        "uz_cyr": "Рақам тўлиқ кўринмади. Илтимос, телефон рақамингизни шу кўринишда ёзинг: +998 90 123 45 67.",
        "ru": "Номер не получилось разобрать. Напишите, пожалуйста, телефон в таком виде: +998 90 123 45 67.",
    },
    "slot_unclear": {
        "uz_lat": "Vaqtni aniq tushunolmadim. Taklif qilingan vaqtlardan birini yozing, masalan: {example}.",
        "uz_cyr": "Вақтни аниқ тушуна олмадим. Таклиф қилинган вақтлардан бирини ёзинг, масалан: {example}.",
        "ru": "Не совсем поняла время. Напишите одно из предложенных, например: {example}.",
    },
    # ---------------------------------------------------------------- zaxira (AI ishlamaganda)
    "info_fallback_service": {
        "uz_lat": "{service} — boshlang'ich narx {price} so'mdan, aniq narx shifokor ko'rigidan so'ng belgilanadi. Sizni aynan nima bezovta qilyapti?",
        "uz_cyr": "{service} — бошланғич нарх {price} сўмдан, аниқ нарх шифокор кўригидан сўнг белгиланади. Сизни айнан нима безовта қиляпти?",
        "ru": "{service} — стоимость от {price} сум, точная цена определяется после осмотра врача. Что именно вас беспокоит?",
    },
    "info_fallback_free": {
        "uz_lat": "{service} — bepul. Xohlasangiz, qulay vaqtga yozib qo'yaman. Sizni aynan nima bezovta qilyapti?",
        "uz_cyr": "{service} — бепул. Хоҳласангиз, қулай вақтга ёзиб қўяман. Сизни айнан нима безовта қиляпти?",
        "ru": "{service} — бесплатно. Если хотите, подберу удобное время. Что именно вас беспокоит?",
    },
    "info_fallback_hours": {
        "uz_lat": "Ish vaqtimiz: {hours}. Sizni aynan nima bezovta qilyapti yoki qaysi xizmat kerak?",
        "uz_cyr": "Иш вақтимиз: {hours}. Сизни айнан нима безовта қиляпти ёки қайси хизмат керак?",
        "ru": "Наш график работы: {hours}. Что вас беспокоит или какая услуга нужна?",
    },
    "objection_fallback": {
        "uz_lat": "Tushunaman, narx muhim masala. Birlamchi ko'rik bepul, materiallarga esa kafolat beriladi. Xohlasangiz, avval bepul ko'rikka yozib qo'yaymi?",
        "uz_cyr": "Тушунаман, нарх муҳим масала. Бирламчи кўрик бепул, материалларга эса кафолат берилади. Хоҳласангиз, аввал бепул кўрикка ёзиб қўяйми?",
        "ru": "Понимаю, цена — важный вопрос. Первичный осмотр бесплатный, а на материалы дают гарантию. Хотите, запишу вас сначала на бесплатный осмотр?",
    },
    "thinking_fallback": {
        "uz_lat": "Albatta, shoshilmang. Xohlasangiz, majburiyatsiz ko'rik uchun vaqtni oldindan band qilib qo'yaman, chunki mashhur vaqtlar tez band bo'ladi. Qulay kunni aytasizmi?",
        "uz_cyr": "Албатта, шошилманг. Хоҳласангиз, мажбуриятсиз кўрик учун вақтни олдиндан банд қилиб қўяман, чунки машҳур вақтлар тез банд бўлади. Қулай кунни айтасизми?",
        "ru": "Конечно, не торопитесь. Если хотите, я заранее забронирую время для осмотра без обязательств, ведь удобные часы быстро заканчиваются. Назовёте удобный день?",
    },
}


def t(key: str, lang: str, **kwargs) -> str:
    table = T[key]
    template = table.get(lang) or table["uz_lat"]
    return template.format(**kwargs) if kwargs else template


# ------------------------------------------------------------------ sana va vaqt
_REL = {
    "today": {"uz_lat": "bugun", "uz_cyr": "бугун", "ru": "сегодня"},
    "tomorrow": {"uz_lat": "ertaga", "uz_cyr": "эртага", "ru": "завтра"},
}
_OR = {"uz_lat": "yoki", "uz_cyr": "ёки", "ru": "или"}


def date_label(iso: str, today_iso: str, tomorrow_iso: str, lang: str) -> str:
    """'ertaga (2026-12-06)' ko'rinishi. ISO sana saqlanadi: eski kod uni suhbatdan o'qiydi."""
    if iso == today_iso:
        return f"{_REL['today'][lang]} ({iso})"
    if iso == tomorrow_iso:
        return f"{_REL['tomorrow'][lang]} ({iso})"
    return iso


def join_options(options: List[str], lang: str) -> str:
    options = [str(o) for o in options if o]
    if not options:
        return ""
    if len(options) == 1:
        return options[0]
    return ", ".join(options[:-1]) + f" {_OR.get(lang, 'yoki')} " + options[-1]
