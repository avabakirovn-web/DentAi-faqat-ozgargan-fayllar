"""Prompt fayllarini (app/agents/prompts/*.md) yuklash va {{o'zgaruvchi}} larni to'ldirish."""
from __future__ import annotations

from pathlib import Path
from typing import Dict

PROMPT_DIR = Path(__file__).resolve().parent / "prompts"

LANG_NAMES = {
    "uz_lat": "o'zbek tili (lotin alifbosi)",
    "uz_cyr": "o'zbek tili (kirill alifbosi: Ўзбек тили)",
    "ru": "rus tili (русский язык)",
}

_CACHE: Dict[str, str] = {}


def load_prompt(name: str) -> str:
    if name not in _CACHE:
        _CACHE[name] = (PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8").strip()
    return _CACHE[name]


def render(name: str, **variables: object) -> str:
    text = load_prompt(name)
    for key, value in variables.items():
        text = text.replace("{{" + key + "}}", str(value))
    return text
