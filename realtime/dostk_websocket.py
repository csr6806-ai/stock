"""국내주식 /api/dostk/websocket — 단일 엔진(dostk_ws_engine) 경유."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

_WS_PATH = "/api/dostk/websocket"
_RECV_TIMEOUT_SEC = 15


def _ws_url(socket_base: str) -> str:
    base = socket_base.rstrip("/")
    return f"{base}{_WS_PATH}"


def request_after_login(
    socket_base: str,
    token: str,
    payload: dict[str, Any],
    *,
    expect_trnm: str,
    match: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    """
    WebSocket LOGIN 후 payload 1회 전송·expect_trnm 응답 수신 (match 가 있으면 조건에 맞는 응답만).
    실제 연결은 dostk_ws_engine 이 공유한다.
    """
    from realtime.dostk_ws_engine import get_engine

    return get_engine().request_after_login(
        socket_base,
        token,
        payload,
        expect_trnm=expect_trnm,
        timeout=_RECV_TIMEOUT_SEC,
        match=match,
    )
