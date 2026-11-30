"""조건검색 실시간 해제(ka10174) — CNSRCLR. 일반 조회 전 구독 스냅샷 초기화용."""

from __future__ import annotations

from typing import Any

from api.condition_catalog import normalize_cond_seq
from realtime.dostk_websocket import request_after_login
from utils.session import get_socket_url, get_token


def fn_ka10174_clear(cond_seq: str) -> dict[str, Any]:
    token = get_token()
    socket_base = get_socket_url()
    if not token or not socket_base:
        raise RuntimeError("로그인이 필요합니다.")

    seq = normalize_cond_seq(cond_seq)
    return request_after_login(
        socket_base,
        token,
        {"trnm": "CNSRCLR", "seq": seq},
        expect_trnm="CNSRCLR",
        match=lambda resp: str(resp.get("seq", seq)).strip() == seq,
    )