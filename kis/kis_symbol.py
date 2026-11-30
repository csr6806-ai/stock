"""종목 코드 해석 — KIS 세션만 (키움 로그인 불필요)."""

from __future__ import annotations

from utils.stock_blacklist import normalize_stk_cd
from utils.stock_lookup import find_code_in_index

from kis.kis_session import KisSessionError


def _is_six_digit(raw: str) -> bool:
    s = raw.strip()
    return s.isdigit() and len(normalize_stk_cd(s)) == 6


def resolve_symbol(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        raise KisSessionError("종목 코드 또는 종목명을 입력하세요.")
    if _is_six_digit(text):
        return normalize_stk_cd(text)
    code = find_code_in_index(text)
    if code:
        return normalize_stk_cd(code)
    if _is_six_digit(text.lstrip("A")):
        return normalize_stk_cd(text)
    raise KisSessionError(
        f"종목 '{text}' — 로컬 종목명 캐시에 없습니다. 6자리 코드로 입력하거나 "
        "키움 로그인 후 watch list 등으로 stock_name_index.json 을 갱신하세요."
    )