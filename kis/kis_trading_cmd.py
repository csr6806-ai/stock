"""키움 buy/sell 문법 일부를 KIS 주문으로 변환."""

from __future__ import annotations

import re

from kis.kis_symbol import resolve_symbol
from kis.kis_session import KisSessionError
from telegram.commands.kis_cmd import _handle_order


def _resolve_token(token: str) -> str:
    if token.lower() in ("max", "tick", "all") or token.isdigit():
        return token
    return resolve_symbol(token)


def handle_kis_buy(command: str) -> str:
    """buy {종목} {수량} [지정가] — max/tick 키움 전용 옵션은 미지원."""
    rest = command.strip()[3:].strip()
    if not rest:
        return (
            "사용법: kis buy {종목코드|종목명} {수량} [지정가]\n"
            "  예: kis buy 005930 1 · kis buy 삼성전자 1 70000\n"
            "(키움 전용 buy max/tick 은 아직 kis 에서 지원하지 않습니다.)"
        )
    if re.search(r"\b(max|tick)\b", rest, re.I):
        return "kis buy 는 수량·지정가 형식만 지원합니다. (max/tick 은 키움 buy 사용)"
    parts = rest.split()
    if len(parts) < 2:
        return "사용법: kis buy {종목} {수량} [지정가]"
    try:
        pdno = _resolve_token(parts[0])
    except KisSessionError as exc:
        return str(exc)
    if not parts[1].isdigit():
        return "수량은 정수로 입력하세요."
    tokens = [pdno, parts[1], *parts[2:]]
    return _handle_order("buy", tokens)


def handle_kis_sell(command: str) -> str:
    """sell {종목} {수량|all} [지정가]."""
    rest = command.strip()
    if not rest.lower().startswith("sell "):
        return "사용법: kis sell {종목} {수량|all} [지정가]"
    body = rest[5:].strip()
    parts = body.split()
    if len(parts) < 2:
        return "사용법: kis sell {종목} {수량|all} [지정가]"
    try:
        pdno = _resolve_token(parts[0])
    except KisSessionError as exc:
        return str(exc)
    tokens = [pdno, parts[1], *parts[2:]]
    return _handle_order("sell", tokens)