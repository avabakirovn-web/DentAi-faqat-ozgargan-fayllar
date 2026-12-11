import json
from datetime import datetime, timedelta
from app.database import get_db_connection, init_db


_SEEDED_DBS: set = set()


def seed_data(force: bool = False):
    from app.config import config as _cfg

    # Har bir bemor xabarida load_clinic_knowledge_base() shu funksiyani chaqiradi: baza allaqachon
    # tayyor bo'lsa, init_db() va tekshiruvlarni qayta bajarmaymiz.
    if not force and _cfg.DATABASE_PATH in _SEEDED_DBS:
        return
    init_db()
    conn = get_db_connection()
    cur = conn.cursor()

    if force:
        cur.executescript(
            """
            DELETE FROM clinics;
            DELETE FROM users;
            DELETE FROM doctors;
            DELETE FROM services;
            DELETE FROM appointments;
            DELETE FROM chat_messages;
            DELETE FROM leads;
            DELETE FROM escalations;
            DELETE FROM webhook_logs;
            """
        )
        conn.commit()

    cur.execute("SELECT COUNT(*) as cnt FROM clinics")
    if cur.fetchone()["cnt"] > 0:
        conn.close()
        _SEEDED_DBS.add(_cfg.DATABASE_PATH)
        return

    today = datetime.utcnow().strftime("%Y-%m-%d")
    tomorrow = (datetime.utcnow() + timedelta(days=1)).strftime("%Y-%m-%d")
    now_iso = datetime.utcnow().isoformat()
    two_hours_ago = (datetime.utcnow() - timedelta(hours=2, minutes=15)).isoformat()

    cur.execute(
        """
        INSERT INTO clinics (id, code, name, address, landmark, working_hours, phone, installment_info, warranty_info, telegram_bot_username)
        VALUES (1, 'ORZU01', ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "Orzu Stom Clinic",
            "Toshkent sh., Yunusobod tumani, Amir Temur shoh ko'chasi, 108-uy",
            "Bodomzor metro bekati va Minor masjidi yaqinida (Avtoturargoh mavjud)",
            "Dushanba - Shanba: 09:00 dan 20:00 gacha (Yakshanba: 10:00 - 16:00)",
            "+998 71 200 45 55",
            "Implantatsiya va Breket xizmatlari uchun 3 oydan 12 oygacha foizsiz (0%) bo'lib to'lash (rassrochka) mavjud. Boshlang'ich ko'rik va 3D rentgen — BEPUL.",
            "Germaniya, Yaponiya va Janubiy Koreya materiallariga 3 yildan umrbodgacha rasmiy sertifikatli kafolat beriladi.",
            "@dentai_1bot",
        ),
    )

    cur.execute(
        """
        INSERT OR IGNORE INTO admins (id, clinic_id, clinic_code, telegram_id, password_hash, role, full_name, created_at)
        VALUES ('adm_orzu_1', 1, 'ORZU01', 'owner_default', '', 'OWNER', 'Xo''jayin (Orzu Stom Clinic)', ?)
        """,
        (now_iso,),
    )

    # Seed initial registered users
    users = [
        ("tg_901234567", "Azizbek Toshmatov", "@azizbek_t", "+998 90 123 45 67", "uz_lat", "telegram", now_iso, now_iso),
        ("tg_935551122", "Dilnoza Qodirova", "@dilnoza_q", "+998 93 555 11 22", "uz_lat", "telegram", now_iso, now_iso),
        ("tg_977008899", "Шахло Рустамова", "@shaxlo_r", "+998 97 700 88 99", "ru", "telegram", now_iso, now_iso),
        ("tg_ghost_101", "Javohir Sobirov", "@javohir_s", "+998 90 998 77 66", "uz_lat", "telegram", two_hours_ago, two_hours_ago),
        ("tg_ghost_102", "Мадина Каримова", "@madina_k", "+998 94 610 22 33", "ru", "telegram", two_hours_ago, two_hours_ago),
    ]
    cur.executemany(
        """
        INSERT INTO users (user_id, full_name, username, phone, language, channel, registered_at, last_active_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        users,
    )

    doctors = [
        (
            "Dr. Sardor Rahimov",
            "Bosh vrach, Xirurg-Implantolog",
            "Главный врач, Хирург-имплантолог",
            12,
            "Dushanba - Shanba",
            json.dumps(["09:30", "11:00", "14:00", "16:00", "18:00"]),
        ),
        (
            "Dr. Malika Karimova",
            "Terapevt-Endodontist (Kariyes va kanal davolash)",
            "Терапевт-эндодонтист (Лечение кариеса и каналов)",
            8,
            "Har kuni",
            json.dumps(["09:00", "10:00", "11:30", "14:30", "16:30", "18:30"]),
        ),
        (
            "Dr. Timur Aliyev",
            "Ortodont (Breket va Elayner mutaxassisi)",
            "Ортодонт (Брекеты и элайнеры)",
            9,
            "Seshanba, Payshanba, Shanba",
            json.dumps(["10:00", "12:00", "15:00", "17:00"]),
        ),
        (
            "Dr. Nilufar Rustamova",
            "Stomatolog-Gigiyenist va Bolalar stomatologi",
            "Стоматолог-гигиенист и детский стоматолог",
            6,
            "Dushanba - Shanba",
            json.dumps(["09:30", "11:00", "13:30", "15:30", "17:30"]),
        ),
        (
            "Dr. Jamshid Nurmatov",
            "Ortoped-Stomatolog (Vinir, Zirkoniy koronka va Estetika)",
            "Стоматолог-ортопед (Виниры, циркониевые коронки)",
            10,
            "Dushanba - Shanba",
            json.dumps(["10:00", "11:30", "14:00", "16:30"]),
        ),
    ]
    cur.executemany(
        """
        INSERT INTO doctors (clinic_id, name, specialty_uz, specialty_ru, experience_years, work_days, available_slots)
        VALUES (1, ?, ?, ?, ?, ?, ?)
        """,
        doctors,
    )

    services = [
        (
            "Konsultatsiya",
            "Birlamchi ko'rik va 3D Rentgen diagnostika",
            "Первичный осмотр и 3D рентген-диагностика",
            0,
            20,
            "Rasmiy davolash rejasi",
            "Bosh vrach yoki mutaxassis ko'rigi, raqamli rentgen va aniq davolash smetasi bepul tuzib beriladi.",
        ),
        (
            "Terapiya",
            "Kariyesni davolash va Yaponiya svetovoy plomba (Estelite)",
            "Лечение кариеса и японская световая пломба (Estelite)",
            350000,
            45,
            "3 yil rasmiy kafolat",
            "Og'riqsiz kompyuterli anesteziya va Yaponiya fotopolimer plombasi.",
        ),
        (
            "Terapiya",
            "Tish kanallarini mikroskop ostida davolash (Endodontiya / Pulpit)",
            "Лечение корневых каналов под микроскопом (Пульпит)",
            650000,
            60,
            "5 yil kafolat",
            "O'tkir tish og'rig'ini birinchi qabuldayoq og'riqsiz bartaraf etish.",
        ),
        (
            "Implantatsiya",
            "Janubiy Koreya tish implanti (Osstem / Dentium)",
            "Южнокорейский зубной имплант (Osstem / Dentium)",
            3200000,
            60,
            "Umrbod zavod kafolati",
            "99.2% bitish ko'rsatkichi, 6 oygacha 0% bo'lib to'lash imkoniyati.",
        ),
        (
            "Implantatsiya",
            "Shveysariya Premium tish implanti (Straumann)",
            "Швейцарский премиум имплант (Straumann)",
            6800000,
            60,
            "Umrbod xalqaro pasport kafolati",
            "Tezkor bitish (4 hafta), qandli diabet va murakkab holatlarda ham xavfsiz.",
        ),
        (
            "Ortodontiya",
            "Metall va Keramik Breket tizimi (1 jag' uchun)",
            "Металлические и керамические брекет-системы (за 1 челюсть)",
            4500000,
            60,
            "Natijagacha kafolat",
            "Amerika Damon tizimi, 12 oygacha foizsiz bo'lib to'lash.",
        ),
        (
            "Estetika",
            "Zirkoniy koronka va E-Max Vinirlar (1 tish)",
            "Циркониевая коронка и виниры E-Max (за 1 зуб)",
            1800000,
            50,
            "10 yil kafolat",
            "Tabiiy tish rangidan farq qilmaydigan Germaniya zirkoniy qoplamalari.",
        ),
        (
            "Gigiyena",
            "Professional tish tozalash (AirFlow + Ultratovush + Polirovka)",
            "Профессиональная чистка зубов (AirFlow + Ультразвук)",
            400000,
            40,
            "6 oyda 1 marta tavsiya etiladi",
            "Tish toshlari, kofe va choy dog'larini emalga zarar bermasdan tozalash.",
        ),
        (
            "Jarrohlik",
            "Tish oldirish va aql tishi jarrohligi",
            "Удаление зуба и зуба мудрости",
            150000,
            30,
            "Steril jarrohlik kafolati",
            "Og'riqsiz anesteziya ostida oddiy va murakkab aql tishlarini ehtiyotkorlik bilan olish.",
        ),
    ]
    cur.executemany(
        """
        INSERT INTO services (clinic_id, category, name_uz, name_ru, starting_price_uzs, duration_min, warranty, description_uz)
        VALUES (1, ?, ?, ?, ?, ?, ?, ?)
        """,
        services,
    )

    appointments = [
        (
            1,
            "tg_901234567",
            "Azizbek Toshmatov",
            "+998 90 123 45 67",
            "Tish kanallarini mikroskop ostida davolash (Endodontiya / Pulpit)",
            "Kechasi pastki tish qattiq lo'qillab og'rigan (O'tkir pulpit)",
            "Dr. Malika Karimova",
            today,
            "10:00",
            "booked",
            "urgent",
            "telegram",
            "Bemor kechasi tishi qattiq og'riganini aytdi (O'tkir og'riq triaji).",
            now_iso,
        ),
        (
            1,
            "tg_935551122",
            "Dilnoza Qodirova",
            "+998 93 555 11 22",
            "Janubiy Koreya tish implanti (Osstem / Dentium)",
            "Pastki jag' 6-tish o'rniga implant qo'yish va 3D rentgen",
            "Dr. Sardor Rahimov",
            today,
            "14:00",
            "booked",
            "normal",
            "telegram",
            "3D rentgen va implantatsiya bo'yicha bepul konsultatsiya.",
            now_iso,
        ),
        (
            1,
            "tg_977008899",
            "Шахло Рустамова",
            "+998 97 700 88 99",
            "Профессиональная чистка зубов (AirFlow + Ультразвук)",
            "Чистка зубного камня и налёта AirFlow",
            "Dr. Nilufar Rustamova",
            tomorrow,
            "11:00",
            "booked",
            "normal",
            "telegram",
            "Записалась через AI-ассистента на чистку AirFlow.",
            now_iso,
        ),
    ]
    cur.executemany(
        """
        INSERT INTO appointments (clinic_id, user_id, patient_name, patient_phone, service_name, complaint, doctor_name, appointment_date, appointment_time, status, urgency, channel, notes, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        appointments,
    )

    leads = [
        (
            "tg_ghost_101",
            "Javohir Sobirov",
            "+998 90 998 77 66",
            "uz_lat",
            "Janubiy Koreya tish implanti (Osstem / Dentium)",
            1,
            0,
            0,
            "Implant narxi qancha ekan? O'ylab ko'raman...",
            two_hours_ago,
        ),
        (
            "tg_ghost_102",
            "Мадина Каримова",
            "+998 94 610 22 33",
            "ru",
            "Металлические и керамические брекет-системы",
            1,
            0,
            0,
            "Сколько стоят брекеты? Спасибо, я посоветуюсь с мужем.",
            two_hours_ago,
        ),
    ]
    cur.executemany(
        """
        INSERT INTO leads (session_id, patient_name, patient_phone, language, interested_service, asked_price, has_booked, followup_sent, last_message, last_active_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        leads,
    )

    conn.commit()
    conn.close()


if __name__ == "__main__":
    seed_data()
    print("Orzu Stom Clinic seed data initialized successfully.")
