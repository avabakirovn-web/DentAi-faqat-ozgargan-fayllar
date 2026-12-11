"""Xavfsizlik sinovlari. Ishga tushirish: python -m unittest tests.test_security -v"""
import hashlib
import hmac
import os
import tempfile
import time
import unittest

_TMP = tempfile.mkdtemp(prefix="dentai_sec_")
os.environ.setdefault("DATABASE_PATH", os.path.join(_TMP, "sec.db"))
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["ADMIN_BOT_TOKEN"] = ""
os.environ.pop("ADMIN_PASSWORD", None)

from app import security  # noqa: E402


class PasswordTests(unittest.TestCase):
    def test_hash_roundtrip(self):
        h = security.hash_password("Sirli-Parol-1")
        self.assertTrue(h.startswith("pbkdf2$"))
        self.assertTrue(security.verify_password(h, "Sirli-Parol-1"))
        self.assertFalse(security.verify_password(h, "boshqa"))

    def test_legacy_plaintext_and_empty(self):
        self.assertTrue(security.verify_password("eski-parol", "eski-parol"))
        self.assertFalse(security.verify_password("", ""))
        self.assertFalse(security.verify_password("x", ""))

    def test_env_password_disabled_when_unset(self):
        os.environ.pop("ADMIN_PASSWORD", None)
        self.assertFalse(security.password_matches_env("dentai2026"))
        self.assertFalse(security.password_matches_env(""))
        os.environ["ADMIN_PASSWORD"] = "Haqiqiy-Parol-9"
        try:
            self.assertTrue(security.password_matches_env("Haqiqiy-Parol-9"))
            self.assertFalse(security.password_matches_env("dentai2026"))
        finally:
            os.environ.pop("ADMIN_PASSWORD", None)


class TokenTests(unittest.TestCase):
    def test_valid_token(self):
        tok = security.create_admin_token("ORZU01")
        self.assertEqual(security.verify_admin_token(tok)["sub"], "ORZU01")

    def test_tampered_and_garbage(self):
        tok = security.create_admin_token("ORZU01")
        body, sig = tok.split(".")
        self.assertIsNone(security.verify_admin_token(body + "." + sig[:-2] + "xx"))
        self.assertIsNone(security.verify_admin_token("dentai_b2b_session_active"))  # eski "token"
        self.assertIsNone(security.verify_admin_token(""))
        self.assertIsNone(security.verify_admin_token(None))

    def test_expired(self):
        tok = security.create_admin_token("ORZU01", ttl=-5)
        self.assertIsNone(security.verify_admin_token(tok))

    def test_secret_change_invalidates(self):
        tok = security.create_admin_token("ORZU01")
        os.environ["ADMIN_TOKEN_SECRET"] = "boshqa-sir"
        try:
            self.assertIsNone(security.verify_admin_token(tok))
        finally:
            os.environ.pop("ADMIN_TOKEN_SECRET", None)


class SessionAndWebhookTests(unittest.TestCase):
    def test_public_sessions(self):
        self.assertTrue(security.is_public_session("web_demo_main"))
        self.assertTrue(security.is_public_session("malika_live_agent"))
        self.assertFalse(security.is_public_session("123456789"))  # Telegram ID
        self.assertFalse(security.is_public_session("ig_17841400000"))  # Instagram

    def test_meta_signature(self):
        os.environ["META_APP_SECRET"] = "app-secret"
        try:
            body = b'{"entry": []}'
            good = "sha256=" + hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
            self.assertTrue(security.verify_meta_signature(body, good))
            self.assertFalse(security.verify_meta_signature(body + b" ", good))
            self.assertFalse(security.verify_meta_signature(body, None))
            self.assertFalse(security.verify_meta_signature(body, "sha256=00"))
        finally:
            os.environ.pop("META_APP_SECRET", None)

    def test_webhook_secret(self):
        os.environ.pop("WEBHOOK_SECRET", None)
        self.assertFalse(security.verify_webhook_secret("x"))
        self.assertFalse(security.webhook_auth_configured())
        os.environ["WEBHOOK_SECRET"] = "make-sir"
        try:
            self.assertTrue(security.webhook_auth_configured())
            self.assertTrue(security.verify_webhook_secret("make-sir"))
            self.assertFalse(security.verify_webhook_secret("noto'g'ri"))
            self.assertFalse(security.verify_webhook_secret(None))
        finally:
            os.environ.pop("WEBHOOK_SECRET", None)


class AdminLoginTests(unittest.TestCase):
    def setUp(self):
        from app.seed_data import seed_data

        seed_data()

    def login(self, code, pw):
        from app.database import authenticate_admin_login

        return authenticate_admin_login("tg_1", code, pw, "Xo'jayin")

    def test_old_default_password_is_dead(self):
        os.environ.pop("ADMIN_PASSWORD", None)
        self.assertIsNone(self.login("ORZU01", "dentai2026"))

    def test_env_password_works_and_is_stored_hashed(self):
        os.environ["ADMIN_PASSWORD"] = "Haqiqiy-Parol-9"
        try:
            self.assertIsNone(self.login("ORZU01", "dentai2026"))
            res = self.login("ORZU01", "Haqiqiy-Parol-9")
            self.assertTrue(res and res["authenticated"])
            import sqlite3

            c = sqlite3.connect(os.environ["DATABASE_PATH"])
            stored = [r[0] for r in c.execute("SELECT password_hash FROM admins")]
            self.assertTrue(any(h.startswith("pbkdf2$") for h in stored))
            self.assertNotIn("Haqiqiy-Parol-9", stored)
        finally:
            os.environ.pop("ADMIN_PASSWORD", None)

    def test_wrong_code_or_password(self):
        os.environ["ADMIN_PASSWORD"] = "Haqiqiy-Parol-9"
        try:
            self.assertIsNone(self.login("ORZU01", "xato"))
            self.assertIsNone(self.login("YOQ_KOD", "Haqiqiy-Parol-9"))
        finally:
            os.environ.pop("ADMIN_PASSWORD", None)

    def test_legacy_db_with_default_password_gets_neutralised(self):
        import sqlite3

        c = sqlite3.connect(os.environ["DATABASE_PATH"])
        c.execute("UPDATE admins SET password_hash = 'dentai2026'")
        c.commit()
        c.close()
        from app.database import init_db

        init_db()  # migratsiya ochiq standart parolni o'chiradi
        os.environ.pop("ADMIN_PASSWORD", None)
        self.assertIsNone(self.login("ORZU01", "dentai2026"))


if __name__ == "__main__":
    unittest.main()
