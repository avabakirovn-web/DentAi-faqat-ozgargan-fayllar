"""Xavfsizlik yordamchilari: parol xeshlash, imzolangan admin tokeni, webhook imzosini tekshirish.

Muhit o'zgaruvchilari (Render > Environment):
  ADMIN_PASSWORD      - klinika egasi paroli (o'rnatilmasa, admin paneliga kirish YOPIQ turadi)
  ADMIN_TOKEN_SECRET  - token imzosi uchun uzun tasodifiy qator (o'rnatilmasa, har qayta ishga tushganda yangilanadi)
  META_APP_SECRET     - Instagram/Meta ilovasi "App Secret" (webhook imzosini tekshirish uchun)
  WEBHOOK_SECRET      - Make.com / ManyChat so'rovlarida `X-Webhook-Secret` sarlavhasi bilan yuboriladigan umumiy sir
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from typing import Any, Dict, Optional

logger = logging.getLogger("dentai.security")

TOKEN_TTL_SECONDS = 12 * 3600
_PROCESS_SECRET = secrets.token_hex(32)  # ADMIN_TOKEN_SECRET berilmasa: har ishga tushishda yangi
_PUBLIC_SESSION_PREFIXES = ("web_", "demo_")
_PUBLIC_SESSION_IDS = {"malika_live_agent"}


# ------------------------------------------------------------------ parol
def admin_password() -> str:
    return (os.getenv("ADMIN_PASSWORD") or "").strip()


def hash_password(password: str, iterations: int = 200_000) -> str:
    salt = secrets.token_hex(8)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations).hex()
    return f"pbkdf2${iterations}${salt}${digest}"


def verify_password(stored: str, supplied: str) -> bool:
    """Xeshlangan (pbkdf2$...) yoki eski ochiq matnli parolni doimiy vaqtda solishtiradi."""
    if not stored or not supplied:
        return False
    if stored.startswith("pbkdf2$"):
        try:
            _, iters, salt, digest = stored.split("$", 3)
            calc = hashlib.pbkdf2_hmac("sha256", supplied.encode(), salt.encode(), int(iters)).hex()
            return hmac.compare_digest(calc, digest)
        except Exception:
            return False
    return hmac.compare_digest(stored.encode(), supplied.encode())


def password_matches_env(supplied: str) -> bool:
    expected = admin_password()
    return bool(expected) and hmac.compare_digest(expected.encode(), (supplied or "").encode())


# ------------------------------------------------------------------ admin tokeni
def _secret() -> bytes:
    return ((os.getenv("ADMIN_TOKEN_SECRET") or "").strip() or _PROCESS_SECRET).encode()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def create_admin_token(subject: str, ttl: int = TOKEN_TTL_SECONDS) -> str:
    body = _b64(json.dumps({"sub": subject, "exp": int(time.time()) + ttl}).encode())
    sig = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_admin_token(token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not token or "." not in token:
        return None
    body, sig = token.split(".", 1)
    expected = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        data = json.loads(_unb64(body))
    except Exception:
        return None
    if int(data.get("exp", 0)) < time.time():
        return None
    return data


# ------------------------------------------------------------------ ommaviy sessiyalar
def is_public_session(session_id: str) -> bool:
    """Veb-demo chat uchun ochiq sessiyalar. Telegram/Instagram ID'lari (raqamlar) admin tokenisiz yopiq:
    aks holda kimdir boshqa bemor nomidan yozishi yoki uning yozishmasini o'qishi mumkin bo'lardi."""
    sid = (session_id or "").strip()
    return sid in _PUBLIC_SESSION_IDS or sid.startswith(_PUBLIC_SESSION_PREFIXES)


# ------------------------------------------------------------------ webhook
def verify_meta_signature(raw_body: bytes, signature_header: Optional[str]) -> bool:
    """Meta (Instagram) `X-Hub-Signature-256: sha256=...` imzosini META_APP_SECRET bilan tekshiradi."""
    secret = (os.getenv("META_APP_SECRET") or "").strip()
    if not secret or not signature_header or not signature_header.startswith("sha256="):
        return False
    calc = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(calc, signature_header.split("=", 1)[1])


def verify_webhook_secret(provided: Optional[str]) -> bool:
    expected = (os.getenv("WEBHOOK_SECRET") or "").strip()
    return bool(expected) and hmac.compare_digest(expected.encode(), (provided or "").encode())


def webhook_auth_configured() -> bool:
    return bool((os.getenv("META_APP_SECRET") or "").strip() or (os.getenv("WEBHOOK_SECRET") or "").strip())
