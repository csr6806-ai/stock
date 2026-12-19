"""Drive 고도화 프롬프트 — 적용 여부 판정·날짜순 대기열."""

from __future__ import annotations

import re
from pathlib import Path

from utils.dev_prompt_registry import find_matches

_ROOT = Path(__file__).resolve().parent.parent
_DATE_RE = re.compile(r"^(\d{8})(?:_(\d{4}))?")
_TEST_RE = re.compile(r"tests/(test_[A-Za-z0-9_]+\.py)")
_BG_RE = re.compile(
    r"(?:\*\*)?선정\s*배경(?:\*\*)?\s*[:：]\s*(.+?)(?=\n\s*[-*]?\s*(?:\*\*)?기대|\n\s*[-*]?\s*(?:\*\*)?핵심|\n```|\Z)",
    re.S,
)
_EF_RE = re.compile(
    r"(?:\*\*)?기대\s*개선\s*효과(?:\*\*)?\s*[:：]\s*(.+?)(?=\n\s*[-*]?\s*(?:\*\*)?핵심|\n```|\Z)",
    re.S,
)

# 사용자가 삭제·비적용을 요청한 잔여 파일
SKIP_FILENAMES = frozenset(
    {
        "20261216_1006_apple_shop_supabase_vercel_dashboard.md",
    }
)

_PROMPT_MIMES = frozenset(
    {
        "text/markdown",
        "text/plain",
        "application/vnd.google-apps.document",
    }
)


def sort_key(name: str) -> tuple:
    m = _DATE_RE.match(name)
    if m:
        return (m.group(1), m.group(2) or "0000", name)
    return ("99999999", "9999", name)


def is_prompt_file(item: dict) -> bool:
    name = str(item.get("name") or "")
    mime = str(item.get("mimeType") or "")
    if name.startswith(".") or name.endswith(".gitkeep"):
        return False
    if mime and mime not in _PROMPT_MIMES and not name.lower().endswith(".md"):
        return False
    return name.lower().endswith(".md") or mime == "application/vnd.google-apps.document"


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).strip(" -*\n")


def extract_summary(text: str) -> tuple[str, str]:
    bg = _BG_RE.search(text or "")
    ef = _EF_RE.search(text or "")
    return _clean(bg.group(1) if bg else ""), _clean(ef.group(1) if ef else "")


def mentioned_tests(text: str) -> list[str]:
    seen: list[str] = []
    for match in _TEST_RE.findall(text or ""):
        rel = f"tests/{match}"
        if rel not in seen:
            seen.append(rel)
    return seen


def classify(name: str, text: str, *, root: Path | None = None) -> dict:
    """applied / pending / skipped 와 이유."""
    base = Path(name).name
    if not base.lower().endswith(".md"):
        base = f"{base}.md" if "." not in base else base
    root = root or _ROOT
    if base in SKIP_FILENAMES or name in SKIP_FILENAMES:
        return {"status": "skipped", "reason": "사용자가 적용 제외한 파일", "background": "", "effect": ""}
    background, effect = extract_summary(text)
    if not background or not effect:
        return {
            "status": "skipped",
            "reason": "선정 배경·기대 개선 효과 없음",
            "background": background,
            "effect": effect,
        }
    if find_matches(background, effect):
        return {"status": "applied", "reason": "레지스트리에 이미 있음", "background": background, "effect": effect}
    tests = mentioned_tests(text)
    existing = [rel for rel in tests if (root / rel).is_file()]
    if existing:
        return {
            "status": "applied",
            "reason": f"관련 테스트 있음 ({existing[0]})",
            "background": background,
            "effect": effect,
        }
    return {"status": "pending", "reason": "미적용", "background": background, "effect": effect}


def pending_sorted(rows: list[dict]) -> list[dict]:
    pending = [r for r in rows if r.get("status") == "pending"]
    return sorted(pending, key=lambda r: sort_key(str(r.get("name") or "")))
