"""buy·sell 여러 종목 콤마 입력 — 종목별로 나눠 같은 명령을 차례로 실행.

  buy 삼성전자,카카오 10            → buy 삼성전자 10 · buy 카카오 10   (뒤 종목의 인자를 앞 종목이 이어받음)
  buy 삼성전자 10, 카카오 5          → 종목마다 자기 인자
  buy 삼성전자,카카오 max 1,000,000 → 종목마다 100만원 한도 (숫자 사이 천 단위 콤마는 종목 구분이 아님)
  sell 005930,035720               → 종목마다 보유 전량
인자가 없는 종목은 뒤에서 가장 가까운 '인자가 있는 종목'의 인자를 쓰고, 끝까지 없으면 인자 없이 실행한다.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable

ORDER_INTERVAL_SEC = 0.3  # 키움 주문 TR 초당 5회 제한
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?:\D|$))")
_SEPARATOR = re.compile(r"(?<!\d),|,(?!\d{3}(?:[,\s]|$))")


def strip_thousands(text: str) -> str:
    """'1,000,000' → '1000000' (종목코드 사이 콤마 '005930,035720' 는 그대로)."""
    return _THOUSANDS.sub("", text)


def split_orders(rest: str) -> list[str]:
    """명령 뒤 인자 → 종목별 인자 문자열 목록. 종목이 2개 미만이면 빈 목록 (단일 주문으로 처리)."""
    segments = [strip_thousands(s).split() for s in _SEPARATOR.split(rest)]
    segments = [s for s in segments if s]
    if len(segments) < 2:
        return []
    out: list[str] = []
    inherit: list[str] = []
    for tokens in reversed(segments):
        if len(tokens) > 1:
            inherit = tokens[1:]
        out.append(" ".join(tokens if len(tokens) > 1 else tokens + inherit))
    return out[::-1]


def run_orders(verb: str, title: str, orders: list[str], handler: Callable[[str], str]) -> str:
    """종목별 '{verb} {인자}' 를 ORDER_INTERVAL_SEC 간격으로 실행해 결과를 한 메시지로 묶는다."""
    lines = [f"[1] {title} {len(orders)}종목 일괄 처리", ""]
    for idx, args in enumerate(orders, 1):
        if idx > 1:
            time.sleep(ORDER_INTERVAL_SEC)
        try:
            reply = handler(f"{verb} {args}")
        except Exception as exc:
            reply = f"처리 중 오류: {exc}"
        lines.append(f"{idx}. {verb} {args}")
        lines.append("   " + str(reply).strip().replace("\n", "\n   "))
    return "\n".join(lines)
