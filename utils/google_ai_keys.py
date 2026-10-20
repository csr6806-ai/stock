"""Google Gemini API 키 — config에 등록된 키 중 무작위 선택."""

from __future__ import annotations

import random

from config import config as _cfg

_KEY_ATTRS = ("google_ai_api_key", "google_ai_api_key_2")


def configured_google_ai_api_keys() -> list[str]:
    seen: set[str] = set()
    keys: list[str] = []
    for attr in _KEY_ATTRS:
        raw = getattr(_cfg, attr, "") or ""
        key = str(raw).strip()
        if not key or key in seen:
            continue
        seen.add(key)
        keys.append(key)
    return keys


def pick_google_ai_api_key() -> str | None:
    keys = configured_google_ai_api_keys()
    if not keys:
        return None
    return random.choice(keys)
