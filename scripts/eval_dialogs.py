#!/usr/bin/env python3
"""Haqiqiy Gemini bilan agentlarni sinash. Ishlatish (loyiha ildizidan):

    export GEMINI_API_KEY=...            # yoki .env faylida
    python scripts/eval_dialogs.py                  # tests/dialogs.json
    python scripts/eval_dialogs.py my_dialogs.json  # o'z suhbatlaringiz

Skript VAQTINCHALIK baza yaratadi (haqiqiy bazaga tegmaydi) va Telegram/Instagramga hech narsa yubormaydi.
Har bir qadam uchun: qaysi agent javob bergani, AI yozganmi yoki zaxira shablonmi, guard nima topgani chiqariladi.
O'z suhbatlaringizni shu fayl formatida qo'shib, har o'zgarishdan keyin qayta ishga tushiring.
"""
import json
import os
import sys
import tempfile
import time
import warnings

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
warnings.filterwarnings("ignore")
os.environ["DATABASE_PATH"] = os.path.join(tempfile.mkdtemp(prefix="dentai_eval_"), "eval.db")
os.environ["USE_AGENTS"] = "1"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["ADMIN_BOT_TOKEN"] = ""
os.environ["TELEGRAM_ADMIN_BOT_TOKEN"] = ""

try:
    from dotenv import load_dotenv

    load_dotenv()
    os.environ["DATABASE_PATH"] = os.environ["DATABASE_PATH"]  # .env bazani almashtirmasin
except ImportError:
    pass

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from app import ai_agent  # noqa: E402
from app.config import config  # noqa: E402


def main() -> int:
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join("tests", "dialogs.json")
    dialogs = json.load(open(path, encoding="utf-8"))
    if not (config.GEMINI_API_KEY or "").strip():
        print("OGOHLANTIRISH: GEMINI_API_KEY topilmadi: AI o'rniga zaxira shablonlar sinaladi.\n")

    totals = {"turns": 0, "llm": 0, "fallback": 0, "violations": 0, "failed": 0}
    for di, d in enumerate(dialogs):
        sid = f"web_eval_{di}"
        print(f"\n=== {d['name']}")
        for turn in d["turns"]:
            t0 = time.time()
            r = ai_agent.process_patient_message(session_id=sid, user_message=turn["say"], channel="telegram")
            dt = time.time() - t0
            reply, mode = r["reply"], r["mode"]
            dbg = r.get("agent_debug") or {}
            totals["turns"] += 1
            totals["llm"] += 1 if dbg.get("used_llm") and not dbg.get("used_fallback") else 0
            totals["fallback"] += 1 if dbg.get("used_fallback") else 0
            totals["violations"] += 1 if dbg.get("violations") else 0

            problems = []
            if "expect_mode" in turn and not mode.startswith(turn["expect_mode"]):
                problems.append(f"kutilgan rejim {turn['expect_mode']}, kelgan {mode}")
            for w in turn.get("expect_contains", []):
                if w.lower() not in reply.lower():
                    problems.append(f"javobda '{w}' yo'q")
            for w in turn.get("expect_not_contains", []):
                if w.lower() in reply.lower():
                    problems.append(f"javobda bo'lmasligi kerak edi: '{w}'")
            if problems:
                totals["failed"] += 1

            flag = "OK " if not problems else "XATO"
            src = "AI" if dbg.get("used_llm") and not dbg.get("used_fallback") else ("zaxira" if dbg.get("used_fallback") else "shablon")
            print(f"[{flag}] > {turn['say']}")
            print(f"       [{mode} | {src} | {dt:.1f}s] {reply[:400]}")
            if dbg.get("violations"):
                print(f"       guard: {dbg['violations']}")
            for p in problems:
                print(f"       !! {p}")

    print("\n" + "=" * 60)
    print(f"Jami qadam: {totals['turns']} | AI yozgan: {totals['llm']} | zaxira shablon: {totals['fallback']} | "
          f"guard buzilish topgan: {totals['violations']} | kutilmagan natija: {totals['failed']}")
    return 1 if totals["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
