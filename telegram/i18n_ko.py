"""텔레그램 출력용 한글 표기 사전.

명령어 키워드와 내부 코드는 바꾸지 않고, 사용자에게 보이는 배지·국면·상태만 변환한다.
"""

from __future__ import annotations

import re

BADGE_KO: dict[str, str] = {
    "ERR": "오류",
    "BLOCK": "차단",
    "ADD": "추가매수",
    "WATCH": "관찰",
    "SKIP": "건너뜀",
    "HOLD": "유지",
    "BUY": "매수",
    "SELL": "매도",
    "OK": "완료",
    "FAIL": "실패",
    "GAP": "갭대기",
    "NEWS": "뉴스",
    "WARN": "주의",
    "RISK": "위험",
}

REGIME_KO: dict[str, str] = {
    "panic": "패닉장",
    "bear": "약세장",
    "bull": "상승장",
    "neutral": "중립장",
}

TERM_KO: dict[str, str] = {
    "Auto Buy": "자동매수",
    "Auto Sell": "자동매도",
    "auto review": "자동 점검",
    "auto purge": "자동 정리",
    "PRUNE": "정리 후보",
    "Sell on News": "재료 소멸 매도",
    "soft-exit": "완화 청산",
    "freshness": "시세 최신성",
    "confirm_sec": "유지 확인 시간(초)",
    "TTL": "유효시간",
    "TP1": "1차 익절",
    "TP2": "2차 익절",
    "R:R": "손익비(R:R)",
    "ATR": "변동성(ATR)",
}

_OUTBOUND_BADGES = ("ERR", "BLOCK", "ADD", "WATCH", "SKIP", "HOLD", "BUY", "SELL")
_BADGE_RE = re.compile(r"\[(" + "|".join(_OUTBOUND_BADGES) + r")\]")
_REGIME_RE = re.compile(r"\b(Panic|Bear|Bull)\b")
_OUTBOUND_TERMS = (
    ("Auto Buy", "자동매수"),
    ("Auto Sell", "자동매도"),
    ("PRUNE", "정리 후보"),
    ("Sell on News", "재료 소멸 매도"),
)


def badge(code: str, *, fallback: str | None = None) -> str:
    raw = str(code or "").strip()
    key = raw.strip("[]").upper()
    label = BADGE_KO.get(key)
    if label:
        return f"[{label}]"
    if fallback is not None:
        return fallback
    return raw or "[기타]"


def regime(code: str, *, fallback: str | None = None) -> str:
    raw = str(code or "").strip()
    label = REGIME_KO.get(raw.lower())
    if label:
        return label
    if fallback is not None:
        return fallback
    return raw or "확인 불가"


def term(code: str, *, fallback: str | None = None) -> str:
    raw = str(code or "").strip()
    if raw in TERM_KO:
        return TERM_KO[raw]
    if fallback is not None:
        return fallback
    return raw


def localize_message(text: str) -> str:
    """발신 직전 사용자 문구의 영문 배지·국면·고정 용어를 한글로 바꾼다."""
    if not text:
        return text
    out = _BADGE_RE.sub(lambda m: f"[{BADGE_KO[m.group(1)]}]", text)
    out = _REGIME_RE.sub(lambda m: REGIME_KO[m.group(1).lower()], out)
    for src, dst in _OUTBOUND_TERMS:
        out = out.replace(src, dst)
    return out
