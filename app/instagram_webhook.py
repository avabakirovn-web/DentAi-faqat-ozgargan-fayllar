"""
DentAI Enterprise V3 — Instagram Direct & Make.com Webhook Pipeline (`app/instagram_webhook.py`)
Fixes the Instagram webhook loop by:
1. Extracting the ACTUAL incoming `user_message` from Meta Graph (`messaging_event.get('message', {}).get('text', '')`)
   or Make.com / ManyChat webhook payloads.
2. Verifying `user_message` is non-empty (and not an echo) before invoking the AI agent.
3. Passing the dynamic `user_message` directly to `ai_agent.process_message(user_id, user_message, channel="instagram")`
   with full per-user conversation history persisted in SQLite (`chat_messages`).
4. Returning the contextual AI response (e.g. clinic location + Google Maps link when asked
   "Sizlarni klinikalaringiz qayerda joylashgan?") and optionally dispatching via Instagram Graph API.
"""
import asyncio
import json
import os
import urllib.request
from typing import Any, Dict, List, Optional

try:
    from fastapi import APIRouter, HTTPException, Query, Request
    from fastapi.responses import PlainTextResponse
except ImportError:
    class APIRouter:  # type: ignore
        def __init__(self, **_kwargs):
            pass

        def get(self, *_args, **_kwargs):
            def decorator(fn):
                return fn
            return decorator

        def post(self, *_args, **_kwargs):
            def decorator(fn):
                return fn
            return decorator

    class HTTPException(Exception):  # type: ignore
        def __init__(self, status_code: int = 400, detail: str = ""):
            self.status_code = status_code
            self.detail = detail

    def Query(default: Any = None, **_kwargs) -> Any:  # type: ignore
        return default

    class Request:  # type: ignore
        async def json(self) -> Dict[str, Any]:
            return {}

    class PlainTextResponse:  # type: ignore
        def __init__(self, content: str = "", status_code: int = 200):
            self.content = content
            self.status_code = status_code

from app.config import config, logger
from app import ai_agent
from app.database import get_recent_chat_history

instagram_router = APIRouter(tags=["instagram_webhook"])


def _send_instagram_graph_reply(recipient_id: str, text: str) -> bool:
    """Sends the AI reply back to Instagram Direct via Meta Graph API if PAGE_ACCESS_TOKEN / INSTAGRAM_ACCESS_TOKEN is set."""
    access_token = (
        os.getenv("INSTAGRAM_ACCESS_TOKEN")
        or os.getenv("PAGE_ACCESS_TOKEN")
        or os.getenv("META_PAGE_ACCESS_TOKEN")
        or ""
    ).strip()
    clean_recipient = str(recipient_id or "").replace("ig_", "").strip()
    if not access_token or not clean_recipient or not text:
        return False

    # Token URL'da emas, Authorization sarlavhasida yuboriladi (URL'lar loglarga tushib qoladi)
    url = "https://graph.facebook.com/v21.0/me/messages"
    body = {
        "recipient": {"id": clean_recipient},
        "message": {"text": text},
    }
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {access_token}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status == 200
    except Exception as e:
        logger.error(f"[Instagram Graph API Send Error] recipient={clean_recipient}: {e}")
        return False


def extract_instagram_events(payload: Dict[str, Any]) -> List[Dict[str, str]]:
    """
    Extracts `(user_id, user_message)` pairs from:
    1) Standard Meta Instagram/Messenger webhook payloads (`entry -> messaging -> message.text`)
    2) Meta `changes` value payloads (`entry -> changes -> value -> messages`)
    3) Direct Make.com / ManyChat / custom POST JSON payloads (`sender_id`/`user_id` + `message`/`text`)
    Never returns empty or hardcoded messages.
    """
    events: List[Dict[str, str]] = []
    if not isinstance(payload, dict):
        return events

    # 1. Standard Meta Graph API `entry -> messaging`
    for entry in payload.get("entry", []) or []:
        if not isinstance(entry, dict):
            continue
        for messaging_event in entry.get("messaging", []) or []:
            if not isinstance(messaging_event, dict):
                continue
            message_obj = messaging_event.get("message") or {}
            if not isinstance(message_obj, dict) or message_obj.get("is_echo"):
                continue
            user_message = (message_obj.get("text") or "").strip()
            sender_id = str((messaging_event.get("sender") or {}).get("id") or "").strip()
            if sender_id and user_message:
                events.append({"user_id": sender_id, "user_message": user_message})

        # 2. Meta `entry -> changes` structure
        for change in entry.get("changes", []) or []:
            if not isinstance(change, dict):
                continue
            val = change.get("value") or {}
            if not isinstance(val, dict):
                continue
            if isinstance(val.get("message"), dict) and not val["message"].get("is_echo"):
                u_msg = (val["message"].get("text") or "").strip()
                s_id = str((val.get("sender") or {}).get("id") or "").strip()
                if s_id and u_msg:
                    events.append({"user_id": s_id, "user_message": u_msg})
            for msg_item in val.get("messages", []) or []:
                if not isinstance(msg_item, dict) or msg_item.get("is_echo"):
                    continue
                u_msg = (
                    (msg_item.get("text") or {}).get("body")
                    if isinstance(msg_item.get("text"), dict)
                    else (msg_item.get("text") or "")
                ).strip()
                s_id = str(msg_item.get("from") or (val.get("sender") or {}).get("id") or "").strip()
                if s_id and u_msg:
                    events.append({"user_id": s_id, "user_message": u_msg})

    # 3. Direct Make.com / ManyChat / Custom JSON webhook payload
    if not events:
        raw_msg = payload.get("message")
        if isinstance(raw_msg, dict):
            direct_text = (raw_msg.get("text") or "").strip()
        else:
            direct_text = str(
                raw_msg
                or payload.get("text")
                or payload.get("user_message")
                or payload.get("query")
                or ""
            ).strip()
        direct_sender = str(
            payload.get("sender_id")
            or payload.get("user_id")
            or payload.get("ig_user_id")
            or payload.get("chat_id")
            or (payload.get("sender") or {}).get("id")
            or "ig_guest"
        ).strip()
        if direct_text:
            events.append({"user_id": direct_sender, "user_message": direct_text})

    return events


@instagram_router.get("/webhook")
@instagram_router.get("/webhook/instagram")
@instagram_router.get("/instagram-webhook")
@instagram_router.get("/api/instagram/webhook")
async def verify_instagram_webhook(
    hub_mode: Optional[str] = Query(default=None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(default=None, alias="hub.verify_token"),
    hub_challenge: Optional[str] = Query(default=None, alias="hub.challenge"),
):
    """Verifies Meta (Instagram / Facebook) webhook subscription."""
    verify_token = os.getenv("VERIFY_TOKEN") or config.VERIFY_TOKEN
    if hub_mode == "subscribe" and hub_verify_token and verify_token and hub_verify_token == verify_token:
        return PlainTextResponse(content=str(hub_challenge or ""), status_code=200)
    raise HTTPException(status_code=403, detail="Verification failed")


@instagram_router.post("/webhook")
@instagram_router.post("/webhook/instagram")
@instagram_router.post("/instagram-webhook")
@instagram_router.post("/api/instagram/webhook")
async def handle_instagram_webhook(request: Request):
    """
    Processes incoming Instagram Direct messages:
    - Extracts actual `user_message` from webhook payload (`messaging_event.get('message', {}).get('text', '')`).
    - Skips empty or echo events (never fires a hardcoded greeting on empty/non-text webhook pings).
    - Passes `user_id` and `user_message` to `ai_agent.process_message(user_id, user_message, channel="instagram")`.
    - Appends user message and assistant reply to per-user conversation history in SQLite.
    """
    raw_body = await request.body()

    # Himoya: Meta imzosi (X-Hub-Signature-256) YOKI Make/ManyChat uchun umumiy sir (X-Webhook-Secret).
    # Ikkalasi ham sozlanmagan bo'lsa, eski xatti-harakat saqlanadi (lekin ogohlantirish yoziladi).
    from app import security

    if security.webhook_auth_configured():
        secret_value = request.headers.get("X-Webhook-Secret") or request.query_params.get("secret")
        if not (
            security.verify_meta_signature(raw_body, request.headers.get("X-Hub-Signature-256"))
            or security.verify_webhook_secret(secret_value)
        ):
            raise HTTPException(status_code=403, detail="Invalid webhook signature")
    else:
        logger.warning(
            "WEBHOOK HIMOYASIZ: META_APP_SECRET yoki WEBHOOK_SECRET o'rnatilmagan, har kim soxta xabar yubora oladi"
        )

    try:
        payload = json.loads(raw_body or b"{}")
    except Exception:
        return {"status": "IGNORED_INVALID_JSON"}

    events = extract_instagram_events(payload)
    if not events:
        return {"status": "IGNORED_NO_TEXT_MESSAGE"}

    responses: List[Dict[str, Any]] = []
    for ev in events:
        raw_uid = ev["user_id"]
        user_message = ev["user_message"].strip()
        if not user_message:
            continue

        session_id = raw_uid if raw_uid.startswith("ig_") else f"ig_{raw_uid}"
        history_rows = await asyncio.to_thread(get_recent_chat_history, session_id, 10)
        prior_history = [
            {
                "role": "user" if r.get("sender") == "user" else "model",
                "text": r.get("message") or "",
            }
            for r in history_rows
            if r.get("message")
        ]

        result = await asyncio.to_thread(
            ai_agent.process_message,
            session_id,
            user_message,
            channel="instagram",
            prior_gemini_history=prior_history,
        )
        reply_text = (result.get("reply") or "").strip()
        if reply_text:
            await asyncio.to_thread(_send_instagram_graph_reply, raw_uid, reply_text)

        responses.append(
            {
                "user_id": session_id,
                "user_message": user_message,
                "reply": reply_text,
                "tool_calls": result.get("tool_calls") or [],
            }
        )

    latest = responses[-1] if responses else {}
    return {
        "status": "EVENT_RECEIVED",
        "reply": latest.get("reply", ""),
        "user_id": latest.get("user_id", ""),
        "user_message": latest.get("user_message", ""),
        "results": responses,
    }
