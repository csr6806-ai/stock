"""조건검색 목록조회 TR(ka10171) — WebSocket CNSRLST."""

from __future__ import annotations

from typing import Any

from realtime.dostk_websocket import request_after_login
from utils.session import get_socket_url, get_token


def fn_ka10171() -> dict[str, Any]:
    token = get_token()
    socket_base = get_socket_url()
    if not token or not socket_base:
        raise RuntimeError("로그인이 필요합니다.")

    return request_after_login(
        socket_base,
        token,
        {"trnm": "CNSRLST"},
        expect_trnm="CNSRLST",
    )


def parse_condition_entries(response: dict[str, Any]) -> list[tuple[str, str]]:
    """응답 data를 (일련번호, 조건식명) 목록으로 정규화한다."""
    raw = response.get("data")
    if not raw:
        return []

    entries: list[tuple[str, str]] = []
    for item in raw:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            entries.append((str(item[0]), str(item[1])))
        elif isinstance(item, dict):
            entries.append(
                (str(item.get("seq", "")), str(item.get("name", ""))),
            )
    return entries
