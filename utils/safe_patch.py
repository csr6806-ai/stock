"""Gemini 제안 패치를 안전하게 적용 (허용 경로·config.py 금지)."""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_ALLOWED = re.compile(r"^(trading|telegram|utils|api|kis|tests)/[a-zA-Z0-9_./\-]+\.py$")
_FORBIDDEN = ("config/config.py", "config/data/", ".env")


def validate_path(rel: str) -> str | None:
    rel = rel.replace("\\", "/").strip().lstrip("/")
    if not rel or any(rel.startswith(p) for p in _FORBIDDEN):
        return None
    if not _ALLOWED.match(rel):
        return None
    return rel


def apply_full_file(rel: str, content: str) -> tuple[bool, str]:
    ok = validate_path(rel)
    if not ok:
        return False, f"경로 거부: {rel}"
    path = _ROOT / ok
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    return True, ok


def apply_search_replace(rel: str, old: str, new: str) -> tuple[bool, str]:
    ok = validate_path(rel)
    if not ok:
        return False, f"경로 거부: {rel}"
    path = _ROOT / ok
    if not path.is_file():
        return False, f"파일 없음: {ok}"
    text = path.read_text(encoding="utf-8")
    if old not in text:
        return False, f"old_string 미일치: {ok}"
    if text.count(old) > 1:
        return False, f"old_string 중복: {ok}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8", newline="\n")
    return True, ok