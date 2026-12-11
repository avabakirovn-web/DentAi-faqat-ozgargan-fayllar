"""Ko'p-agentli miya uchun sinovlar. Internet va haqiqiy Gemini kerak emas.

Ishga tushirish (loyiha ildizidan):
    python -m unittest tests.test_agents -v
"""
import json
import os
import sqlite3
import tempfile
import unittest

_TMP = tempfile.mkdtemp(prefix="dentai_test_")
os.environ.setdefault("DATABASE_PATH", os.path.join(_TMP, "test.db"))
os.environ["USE_AGENTS"] = "1"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["ADMIN_BOT_TOKEN"] = ""

from app.agents import guard, llm  # noqa: E402
from app.agents.guard import GuardRules  # noqa: E402
from app.agents.router import is_urgent  # noqa: E402
from app.agents.slots import chosen_time, pick_options, resolve_slot_choice  # noqa: E402


def _rules(**kw):
    base = dict(lang="uz_lat", allowed_prices={700000, 150000, 400000}, allowed_times={"09:00", "20:00"})
    base.update(kw)
    return GuardRules(**base)


class GuardTests(unittest.TestCase):
    def test_clean_reply_passes(self):
        r = "Albatta aytaman. Plomba 700 000 so'mdan boshlanadi, aniq narxni shifokor aytadi. Sizni nima bezovta qilyapti?"
        self.assertEqual(guard.check_reply(r, _rules()), [])

    def test_invented_price_blocked(self):
        v = guard.check_reply("Plomba 100 000 so'mdan boshlanadi. Qachon kelasiz?", _rules())
        self.assertTrue(any("narx" in x for x in v))

    def test_price_without_boshlangich_blocked(self):
        v = guard.check_reply("Plomba narxi 700 000 so'm. Qachon kelasiz?", _rules())
        self.assertTrue(any("boshlang" in x for x in v))

    def test_invented_time_blocked(self):
        v = guard.check_reply("Ertaga soat 15:00 da kelishingiz mumkin. Qulaymi?", _rules(allowed_times={"10:00"}))
        self.assertTrue(any("vaqt" in x for x in v))

    def test_required_times(self):
        v = guard.check_reply("Ertaga 10:00 bor. Qulaymi?", _rules(allowed_times={"10:00", "14:00"}, required_times={"10:00", "14:00"}))
        self.assertTrue(any("kiritilmadi" in x for x in v))

    def test_medicine_blocked(self):
        v = guard.check_reply("Og'riq uchun ibuprofen iching va antibiotik oling. Qulaymi?", _rules())
        self.assertTrue(any("dori" in x for x in v))

    def test_diagnosis_blocked(self):
        v = guard.check_reply("Sizda pulpit bor, shifokorga keling. Qachon qulay?", _rules())
        self.assertTrue(any("tashxis" in x for x in v))

    def test_service_name_with_pulpit_is_not_diagnosis(self):
        r = _rules(service_names=["Tish kanallarini davolash (Endodontiya / Pulpit)"])
        v = guard.check_reply("Bizda bu bor: Tish kanallarini davolash (Endodontiya / Pulpit) xizmati. Qachon kelasiz?", r)
        self.assertFalse(any("tashxis" in x for x in v))

    def test_fake_booking_claim_blocked(self):
        v = guard.check_reply("Sizni ertaga soat 10:00 ga yozib qo'ydim. Rahmat!", _rules(allowed_times={"10:00"}))
        self.assertTrue(any("tasdiqlangandek" in x for x in v))

    def test_too_many_sentences_and_questions(self):
        v = guard.check_reply("Bir. Ikki. Uch. To'rt. Besh. Qachon? Nima?", _rules())
        self.assertTrue(any("jumla" in x for x in v))
        self.assertTrue(any("savol" in x for x in v))

    def test_wrong_script(self):
        v = guard.check_reply("Ассалому алайкум, сизга қандай ёрдам бера оламан бугун?", _rules(lang="uz_lat"))
        self.assertTrue(any("lotin" in x for x in v))
        v = guard.check_reply("Assalomu alaykum, sizga qanday yordam bera olaman bugun?", _rules(lang="ru"))
        self.assertTrue(any("kirill" in x for x in v))

    def test_russian_reply_with_uzbek_letters(self):
        v = guard.check_reply("Здравствуйте, чем могу помочь? Қабулга ёзилинг.", _rules(lang="ru"))
        self.assertTrue(any("o'zbekcha" in x for x in v))

    def test_invented_doctor_blocked(self):
        r = _rules(allowed_doctor_tokens={"dr", "malika", "karimova"})
        v = guard.check_reply("Sizni Dr. Anvar Qodirov ko'radi. Qachon qulay?", r)
        self.assertTrue(any("shifokor" in x for x in v))
        self.assertEqual(guard.check_reply("Sizni Dr. Malika Karimova ko'radi. Qachon qulay?", r), [])

    def test_invented_phone_blocked(self):
        r = _rules(allowed_phone_digits={"998712004555"})
        v = guard.check_reply("Bizga +998 90 111 22 33 raqamiga qo'ng'iroq qiling. Qulaymi?", r)
        self.assertTrue(any("telefon" in x for x in v))

    def test_first_reply_no_phone_ask(self):
        v = guard.check_reply("Albatta. Telefon raqamingizni yozing. Qulaymi?", _rules(first_reply=True))
        self.assertTrue(any("birinchi" in x for x in v))

    def test_clean_markdown(self):
        self.assertEqual(guard.clean_reply("**Salom** `bemor`"), "Salom bemor")

    def test_extract_prices(self):
        self.assertEqual(guard.extract_prices("3,2 million va 250 ming va 700 000 va 2026-12-06 va 10:00"), {3200000, 250000, 700000})


class RouterRuleTests(unittest.TestCase):
    def test_urgent_cases(self):
        for msg in [
            "Tishim juda qattiq og'riyapti, chidab bo'lmayapti",
            "yuzim shishib ketdi",
            "tish olgandan keyin qon to'xtamayapti",
            "isitmam 39 bo'ldi",
            "ночью очень сильно болит зуб, невыносимо",
            "щека опухла",
            "Тишим қаттиқ оғрияпти",
        ]:
            self.assertTrue(is_urgent(msg), msg)

    def test_not_urgent_cases(self):
        for msg in [
            "tishim og'riyapti",
            "tish yuvganda qon ketadi",
            "Plomba narxi qancha?",
            "зуб немного болит",
        ]:
            self.assertFalse(is_urgent(msg), msg)


class ServiceMatchTests(unittest.TestCase):
    def test_generic_words_do_not_match_a_random_service(self):
        from app.agents.data import find_services
        from app.database import get_db_connection
        from app.seed_data import seed_data

        seed_data()
        conn = get_db_connection()
        services = [dict(r) for r in conn.execute("SELECT * FROM services")]
        conn.close()
        self.assertEqual(find_services("Tishim ozgina og'riyapti, qanday dori ichsam bo'ladi?", services), [])
        names = [x["category"] for x in find_services("Implant narxi qancha?", services)]
        self.assertEqual(names, ["Implantatsiya", "Implantatsiya"])
        self.assertTrue(find_services("plomba kerak", services))


class SlotTests(unittest.TestCase):
    HIST = [
        {"sender": "user", "message": "Plomba kerak"},
        {"sender": "assistant", "message": "Ertaga (2026-12-08) 09:00, 14:30 yoki 18:30 bo'sh. Qaysi biri qulay?"},
    ]

    def test_ordinals(self):
        self.assertEqual(resolve_slot_choice(self.HIST, "ikkinchisi"), "14:30")
        self.assertEqual(resolve_slot_choice(self.HIST, "birinchisi"), "09:00")
        self.assertEqual(resolve_slot_choice(self.HIST, "oxirgisi"), "18:30")
        self.assertEqual(resolve_slot_choice(self.HIST, "ertalab"), "09:00")
        self.assertEqual(resolve_slot_choice(self.HIST, "2"), "14:30")
        self.assertIsNone(resolve_slot_choice(self.HIST, "narxi qancha"))
        self.assertIsNone(resolve_slot_choice(self.HIST, "15:00"))

    def test_chosen_time_resets_on_new_offer(self):
        hist = self.HIST + [
            {"sender": "user", "message": "14:30"},
            {"sender": "assistant", "message": "Afsuski band. Ertaga 10:00 yoki 16:00 bo'sh. Qaysi biri qulay?"},
        ]
        self.assertIsNone(chosen_time(hist, "yo'q"))
        self.assertEqual(chosen_time(hist, "16:00"), "16:00")

    def test_pick_options(self):
        self.assertEqual(pick_options(["09:00", "10:00", "11:00", "12:00", "13:00"]), ["09:00", "11:00", "13:00"])
        self.assertEqual(pick_options(["09:00", "10:00"]), ["09:00", "10:00"])


# ====================================================================== to'liq oqim sinovlari
def _first_price(system):
    """Faktlar blokidagi birinchi pulli xizmat narxini ('350 000') qaytaradi."""
    import re
    m = re.search(r"\|\s*(\d{1,3}(?: \d{3})+) so'mdan boshlanadi", system)
    return m.group(1) if m else "0"


def fake_llm(system, turns, **kw):
    """Soxta Gemini: router, booking va info agentlari uchun qoidaga mos javoblar beradi."""
    if system.startswith("Sen stomatologiya klinikasi botining xabar tasniflovchisisan"):
        return json.dumps({"intent": "info"})
    if "TAKLIF QILINADIGAN VAQTLAR:" in system:
        line = [ln for ln in system.splitlines() if ln.startswith("TAKLIF QILINADIGAN VAQTLAR:")][0]
        times = [x.strip() for x in line.split(":", 1)[1].split(",")] if False else line.split("VAQTLAR:")[1].strip().split(", ")
        return f"Tushunaman. {', '.join(times)} bo'sh. Qaysi vaqt sizga qulay?"
    price = _first_price(system)
    return f"Albatta aytaman. Kariyesni davolash va plomba {price} so'mdan boshlanadi, aniq narxni shifokor ko'rgandan keyin aytadi. Sizni aynan nima bezovta qilyapti?"


class FlowBase(unittest.TestCase):
    __test__ = False  # to'g'ridan-to'g'ri ishlamaydi, faqat umumiy yordamchilar

    @classmethod
    def setUpClass(cls):
        from app import ai_agent

        cls.ai = ai_agent
        llm.set_llm_backend(fake_llm)

    @classmethod
    def tearDownClass(cls):
        llm.set_llm_backend(None)

    def real_price(self, word):
        row = self.db().execute(
            "SELECT starting_price_uzs FROM services WHERE LOWER(name_uz) LIKE ?", (f"%{word}%",)
        ).fetchone()
        return f"{int(row[0]):,}".replace(",", " ")

    def say(self, sid, text, channel="telegram"):
        return self.ai.process_patient_message(session_id=sid, user_message=text, channel=channel)

    def db(self):
        conn = sqlite3.connect(os.environ["DATABASE_PATH"])
        conn.row_factory = sqlite3.Row
        return conn


class FlowTests(FlowBase):
    __test__ = True

    def test_urgent_goes_to_triage_and_escalates(self):
        r = self.say("t_urgent", "Tishim juda qattiq og'riyapti, chidab bo'lmayapti")
        self.assertEqual(r["mode"], "agent:triage")
        self.assertIn("103", r["reply"])
        self.assertTrue(any(t["name"] == "escalate_to_human_admin" for t in r["tool_calls"]))
        n = self.db().execute("SELECT COUNT(*) FROM escalations WHERE session_id='t_urgent'").fetchone()[0]
        self.assertEqual(n, 1)
        # takroriy xabar adminni qayta bezovta qilmaydi
        r2 = self.say("t_urgent", "juda qattiq og'riyapti, yordam bering")
        self.assertEqual(r2["mode"], "agent:triage")
        n2 = self.db().execute("SELECT COUNT(*) FROM escalations WHERE session_id='t_urgent'").fetchone()[0]
        self.assertEqual(n2, 1)

    def test_location_keeps_tool_call_for_telegram_pin(self):
        r = self.say("t_loc", "Manzilingiz qayerda?")
        self.assertEqual(r["mode"], "agent:location")
        self.assertTrue(any(t["name"] == "send_clinic_location" for t in r["tool_calls"]))
        self.assertIn("Manzilimiz", r["reply"])

    def test_greeting_russian(self):
        r = self.say("t_ru", "Здравствуйте")
        self.assertEqual(r["mode"], "agent:greeting")
        self.assertEqual(r["language"], "ru")

    def test_info_uses_llm_and_price_is_real(self):
        r = self.say("t_info", "Plomba qancha turadi?")
        self.assertEqual(r["mode"], "agent:info")
        self.assertIn(self.real_price("plomba"), r["reply"])

    def test_hallucinated_price_falls_back_to_template(self):
        def bad_llm(system, turns, **kw):
            if system.startswith("Sen stomatologiya"):
                return json.dumps({"intent": "info"})
            return "Plomba atigi 100 000 so'mdan boshlanadi. Qachon kelasiz?"

        llm.set_llm_backend(bad_llm)
        try:
            r = self.say("t_halluc", "Plomba qancha turadi?")
        finally:
            llm.set_llm_backend(fake_llm)
        self.assertNotIn("100 000", r["reply"])
        self.assertIn(self.real_price("plomba"), r["reply"])  # zaxira shablon bazadagi haqiqiy narxni aytadi

    def test_llm_down_uses_templates(self):
        llm.set_llm_backend(lambda *a, **k: None)
        try:
            r = self.say("t_down", "Implant narxi qancha?")
        finally:
            llm.set_llm_backend(fake_llm)
        self.assertEqual(r["mode"], "agent:info")
        self.assertIn(self.real_price("implant"), r["reply"])

    def test_full_booking_then_cancel_and_double_booking_protection(self):
        sid = "t_book_1"
        self.say(sid, "Salom")
        r = self.say(sid, "Plomba qo'ydirmoqchiman, qancha turadi?")
        self.assertEqual(r["mode"], "agent:info")

        r = self.say(sid, "Ertaga ko'rikka yozilmoqchiman")
        self.assertEqual(r["mode"], "agent:booking")
        self.assertIn("bo'sh", r["reply"])
        offered = [x for x in r["reply"].replace(",", " ").replace(".", " ").split() if ":" in x]
        self.assertGreaterEqual(len(offered), 2)

        r = self.say(sid, "ikkinchisi")  # -> aniq vaqtga aylanadi
        chosen = offered[1]
        self.assertEqual(r["mode"], "agent:booking")
        self.assertIn("ism-sharifingizni", r["reply"])

        r = self.say(sid, "Aziz Karimov")
        self.assertIn("telefon", r["reply"].lower())

        r = self.say(sid, "+998 90 123 45 67")
        self.assertIn("kela olasizmi", r["reply"])
        self.assertEqual(self.db().execute("SELECT COUNT(*) FROM appointments WHERE user_id=?", (sid,)).fetchone()[0], 0)

        r = self.say(sid, "Ha")  # haqiqiy bron faqat tasdiqdan keyin
        row = self.db().execute("SELECT * FROM appointments WHERE user_id=?", (sid,)).fetchone()
        self.assertIsNotNone(row, r["reply"])
        self.assertEqual(row["appointment_time"], chosen)
        self.assertEqual(row["status"], "booked")
        doctor, date = row["doctor_name"], row["appointment_date"]

        # 2-bemor xuddi shu vaqtni tanlasa: bron qilinmaydi, boshqa vaqt taklif qilinadi
        sid2 = "t_book_2"
        self.say(sid2, "Plomba kerak")
        self.say(sid2, f"{date} {chosen} ga yozilmoqchiman")
        n = self.db().execute(
            "SELECT COUNT(*) FROM appointments WHERE doctor_name=? AND appointment_date=? AND appointment_time=? AND status!='cancelled'",
            (doctor, date, chosen),
        ).fetchone()[0]
        self.assertEqual(n, 1, "bir vaqtga ikki bron bo'lib qoldi")

        # bekor qilish: tasdiq so'raydi, "Ha" dan keyingina bekor qiladi, yangi bron yaratmaydi
        r = self.say(sid, "Qabulimni bekor qilmoqchiman")
        self.assertEqual(r["mode"], "agent:manage")
        self.assertEqual(self.db().execute("SELECT status FROM appointments WHERE user_id=?", (sid,)).fetchone()[0], "booked")
        r = self.say(sid, "Ha")
        self.assertEqual(r["mode"], "agent:manage")
        rows = self.db().execute("SELECT status FROM appointments WHERE user_id=?", (sid,)).fetchall()
        self.assertEqual([x[0] for x in rows], ["cancelled"], "'Ha' yangi bron yaratib yubordi yoki bekor qilmadi")


class RegressionTests(FlowBase):
    __test__ = True

    """Qo'lda sinov paytida topilgan haqiqiy xatolar - qaytib kelmasligi uchun."""

    def appts(self, sid):
        return self.db().execute("SELECT * FROM appointments WHERE user_id=? ORDER BY id", (sid,)).fetchall()

    def test_patient_surname_same_as_doctor_does_not_switch_doctor(self):
        sid = "t_surname"
        self.say(sid, "Implant kerak, ertaga yozilmoqchiman")
        st = self.db().execute("SELECT booking_state_json FROM users WHERE user_id=?", (sid,)).fetchone()[0]
        self.assertIn("Sardor", st)  # implant -> xirurg
        self.say(sid, "birinchisi")
        self.say(sid, "Jasur Aliyev")  # "Aliyev" - Dr. Timur Aliyev bilan bir xil familiya
        st = self.db().execute("SELECT booking_state_json FROM users WHERE user_id=?", (sid,)).fetchone()[0]
        self.assertIn("Sardor", st)
        self.assertNotIn("Timur", st)

    def test_long_conversation_keeps_doctor_and_books_confirmed_slot(self):
        sid = "t_long"
        self.say(sid, "Salom")
        self.say(sid, "Implant narxi qancha?")
        self.say(sid, "Qimmat ekan")
        self.say(sid, "Muddatli to'lov bormi?")
        self.say(sid, "Ko'rikka yozilmoqchiman")
        st = self.db().execute("SELECT booking_state_json FROM users WHERE user_id=?", (sid,)).fetchone()[0]
        self.assertIn("Sardor", st)
        self.say(sid, "oxirgisi")
        self.say(sid, "Jasur Aliyev")
        self.say(sid, "+998 91 777 88 99")  # bu paytda "implant" so'zi oxirgi 10 xabardan chiqib ketgan
        r = self.say(sid, "Ha")
        rows = self.appts(sid)
        self.assertEqual(len(rows), 1, r["reply"])
        self.assertEqual(rows[0]["doctor_name"], "Dr. Sardor Rahimov")
        self.assertIn(rows[0]["appointment_time"], ("09:30", "14:00", "18:00"))  # Sardorning jadvalidagi vaqt

    def test_tool_rejects_time_outside_doctor_schedule(self):
        from app.tools import book_appointment

        res = book_appointment(
            patient_name="Aziz Karimov", patient_phone="+998901112233", service_name="Ko'rik",
            doctor_name="Dr. Sardor Rahimov", appointment_date="2030-01-15", appointment_time="12:30",
            complaint="test", urgency="normal", channel="telegram", user_id="t_tool",
        )
        self.assertFalse(res.get("booked"))
        self.assertEqual(res.get("status"), "invalid_slot")

    def test_failed_booking_does_not_send_success_receipt(self):
        # kutilayotgan tasdiq noto'g'ri vaqtni ko'rsatsa ham, "muvaffaqiyatli" cheki chiqmasligi kerak
        from app.database import save_pending_booking_confirmation

        sid = "t_noreceipt"
        self.say(sid, "Plomba kerak, ertaga yozilmoqchiman")
        self.say(sid, "birinchisi")
        self.say(sid, "Aziz Karimov")
        self.say(sid, "+998 90 123 45 67")
        pend = dict(__import__("app.database", fromlist=["x"]).get_pending_booking_confirmation(sid))
        pend["appointment_time"] = "12:30"  # shifokorda bunday vaqt yo'q
        save_pending_booking_confirmation(sid, pend)
        r = self.say(sid, "Ha")
        self.assertNotIn("muvaffaqiyatli", r["reply"])
        self.assertEqual(len(self.appts(sid)), 0)

    def test_cannot_cancel_other_patients_appointment_by_phone(self):
        a, b = "t_owner", "t_intruder"
        self.say(a, "Plomba kerak, ertaga yozilmoqchiman")
        self.say(a, "birinchisi")
        self.say(a, "Aziz Karimov")
        self.say(a, "+998 90 555 66 77")
        self.say(a, "Ha")
        self.assertEqual(len(self.appts(a)), 1)
        self.say(b, "Salom")
        self.say(b, "Mening raqamim +998 90 555 66 77, qabulimni bekor qilmoqchiman")
        r = self.say(b, "Ha")
        self.assertEqual(self.appts(a)[0]["status"], "booked")

    def test_reschedule_picks_the_right_option(self):
        sid = "t_resched"
        self.say(sid, "Plomba kerak, ertaga yozilmoqchiman")
        self.say(sid, "birinchisi")
        self.say(sid, "Aziz Karimov")
        self.say(sid, "+998 90 888 77 66")
        self.say(sid, "Ha")
        r = self.say(sid, "Boshqa vaqtga ko'chirmoqchiman")
        self.assertEqual(r["mode"], "agent:manage")
        import re

        part = r["reply"].split("Ko'chirish uchun")[1]
        options = re.findall(r"\b\d{2}:\d{2}\b", part)
        self.assertGreaterEqual(len(options), 2)
        self.say(sid, "ikkinchisi")
        self.assertEqual(self.appts(sid)[0]["appointment_time"], options[1])

    def test_decline_offers_next_day(self):
        sid = "t_decline"
        r1 = self.say(sid, "Plomba kerak, ertaga yozilmoqchiman")
        r2 = self.say(sid, "yo'q, boshqa kun")
        self.assertEqual(r2["mode"], "agent:booking")
        self.assertIn("bo'sh", r2["reply"])
        self.assertNotEqual(r1["reply"], r2["reply"])

    def test_nickname_as_name_is_rejected_politely(self):
        sid = "t_nick"
        self.say(sid, "Plomba kerak, ertaga yozilmoqchiman")
        self.say(sid, "birinchisi")
        r = self.say(sid, "@storm_99")
        self.assertEqual(r["mode"], "agent:booking")
        self.assertIn("ism", r["reply"].lower())
        self.assertEqual(len(self.appts(sid)), 0)


if __name__ == "__main__":
    unittest.main()
