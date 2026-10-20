"""텔레그램 HTML 서식 헬퍼.

Design Language: 이모지 금지. 굵게(<b>)·밑줄(<u>)·접기(fold)만 사용.
레벨/가감은 텍스트 기호([OK]/[WARN]/[RISK], +/0/-)로 표시.
모든 헬퍼는 원문을 HTML 이스케이프하므로 반환값끼리만 이어 붙인다.
"""

from __future__ import annotations

import html
import re

POSITIVE_MIN = 60
NEUTRAL_MIN = 45


def esc(text: object) -> str:
    return html.escape(str(text), quote=False)


def bold(text: object) -> str:
    return f"<b>{esc(text)}</b>"


def under(text: object) -> str:
    return f"<b><u>{esc(text)}</u></b>"


def italic(text: object) -> str:
    return f"<i>{esc(text)}</i>"


def pre(lines: list[str]) -> str:
    """고정폭 표 (모바일 줄바꿈을 피하려면 한 줄 40자 안팎)."""
    return f"<pre>{esc(chr(10).join(lines))}</pre>"


def fold(lines: list[str]) -> str:
    """눌러서 펼치는 접기 인용 (pre 를 안에 넣을 수 없음)."""
    return f"<blockquote expandable>{esc(chr(10).join(lines))}</blockquote>"


def quote(lines: list[str]) -> str:
    return f"<blockquote>{esc(chr(10).join(lines))}</blockquote>"


def level_icon(total: int, positive: int = POSITIVE_MIN, neutral: int = NEUTRAL_MIN) -> str:
    """점수 구간 라벨 (이모지 없음)."""
    if total >= positive:
        return "[OK]"
    if total >= neutral:
        return "[WATCH]"
    return "[RISK]"


def point_icon(points: int) -> str:
    """가감점 부호 (이모지 없음)."""
    if points > 0:
        return "[+]"
    if points < 0:
        return "[-]"
    return "[0]"


def stars(score: int, full: int = 5) -> str:
    return "*" * score + "-" * (full - score)


def to_plain(text: str) -> str:
    """HTML 서식 → 터미널·로그용 일반 텍스트."""
    return html.unescape(re.sub(r"<[^>]+>", "", text))
