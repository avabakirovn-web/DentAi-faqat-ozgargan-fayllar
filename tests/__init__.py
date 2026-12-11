"""Sinovlar umumiy sinov bazasidan foydalanadi (haqiqiy bazaga tegmaydi)."""
import os
import tempfile

os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(prefix="dentai_tests_"), "test.db"))
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "")
os.environ.setdefault("ADMIN_BOT_TOKEN", "")
