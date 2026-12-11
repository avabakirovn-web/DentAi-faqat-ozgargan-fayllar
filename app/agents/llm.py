"""Gemini chaqiruvlari uchun yagona joy.

Barcha agentlar AI'ga shu modul orqali murojaat qiladi. Shu sababli:
  * modellar ro'yxati va kalit bir joyda boshqariladi;
  * testlarda `set_llm_backend(...)` bilan soxta (mock) AI ulash mumkin.

Muhit o'zgaruvchilari:
  AGENT_MODELS   - vergul bilan ajratilgan modellar (birinchisi asosiy, qolganlari zaxira)
  ROUTER_MODELS  - router uchun modellar (bo'sh bo'lsa AGENT_MODELS ishlatiladi)
"""
from __future__ import annotations

import logging
import os
from typing import Callable, Dict, List, Optional

logger = logging.getLogger("dentai.agents.llm")

DEFAULT_MODELS = ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-3-flash-preview"]

# (system, turns, kwargs) -> Optional[str]
_BACKEND: Optional[Callable[..., Optional[str]]] = None


def set_llm_backend(fn: Optional[Callable[..., Optional[str]]]) -> None:
    """Testlar uchun: haqiqiy Gemini o'rniga soxta funksiya ulash. None - qaytarish."""
    global _BACKEND
    _BACKEND = fn


def _models_from_env(var: str) -> List[str]:
    raw = (os.getenv(var) or "").strip()
    models = [m.strip() for m in raw.split(",") if m.strip()]
    return models or []


def agent_models() -> List[str]:
    return _models_from_env("AGENT_MODELS") or list(DEFAULT_MODELS)


def router_models() -> List[str]:
    return _models_from_env("ROUTER_MODELS") or agent_models()


def normalize_turns(turns: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Gemini talabi: rollar almashib kelishi, birinchisi 'user' bo'lishi kerak."""
    merged: List[Dict[str, str]] = []
    for t in turns:
        role = "model" if t.get("role") == "model" else "user"
        text = (t.get("text") or "").strip()
        if not text:
            continue
        if merged and merged[-1]["role"] == role:
            merged[-1]["text"] = f"{merged[-1]['text']}\n{text}"
        else:
            merged.append({"role": role, "text": text})
    while merged and merged[0]["role"] == "model":
        merged.pop(0)
    return merged


def generate(
    system: str,
    turns: List[Dict[str, str]],
    *,
    temperature: float = 0.2,
    max_output_tokens: int = 700,
    json_mode: bool = False,
    models: Optional[List[str]] = None,
) -> Optional[str]:
    """AI javobini matn ko'rinishida qaytaradi. Hech qaysi model javob bermasa None."""
    turns = normalize_turns(turns)
    if not turns:
        return None
    if _BACKEND is not None:
        try:
            return _BACKEND(
                system, turns, temperature=temperature, json_mode=json_mode, models=models
            )
        except Exception as exc:  # pragma: no cover - test backend xatosi
            logger.warning("LLM backend xatosi: %s", exc)
            return None
    return _gemini(system, turns, temperature, max_output_tokens, json_mode, models or agent_models())


def _gemini(
    system: str,
    turns: List[Dict[str, str]],
    temperature: float,
    max_output_tokens: int,
    json_mode: bool,
    models: List[str],
) -> Optional[str]:
    try:
        from google import genai
        from google.genai import types
    except ImportError:
        logger.warning("google-genai o'rnatilmagan, agentlar zaxira javobga o'tadi")
        return None

    from app.config import config

    api_key = (config.GEMINI_API_KEY or "").strip()
    if not api_key or api_key == "MY_GEMINI_API_KEY":
        logger.warning("GEMINI_API_KEY topilmadi, agentlar zaxira javobga o'tadi")
        return None

    client = genai.Client(api_key=api_key)
    contents = [
        types.Content(role=t["role"], parts=[types.Part.from_text(text=t["text"])]) for t in turns
    ]

    for model in models:
        # 2.5 modellarda "o'ylash" tokenlari javob uchun ajratilgan joyni yeb qo'yishi mumkin.
        attempts = [True, False] if "2.5" in model else [False]
        for use_thinking_off in attempts:
            try:
                cfg_kwargs: Dict[str, object] = dict(
                    system_instruction=system,
                    temperature=temperature,
                    max_output_tokens=max_output_tokens,
                )
                if json_mode:
                    cfg_kwargs["response_mime_type"] = "application/json"
                if use_thinking_off:
                    cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
                response = client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=types.GenerateContentConfig(**cfg_kwargs),
                )
                text = (response.text or "").strip()
                if text:
                    return text
            except Exception as exc:
                logger.warning("Model %s xato berdi (thinking_off=%s): %s", model, use_thinking_off, exc)
    return None
