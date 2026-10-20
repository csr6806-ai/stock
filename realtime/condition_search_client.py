"""
ka10173 조건검색 실시간 — dostk_ws_engine 단일 WebSocket 경유.

LOGIN → CNSRLST → CNSRREQ → REAL 수신은 모두 공유 엔진에서 처리한다.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from realtime.dostk_ws_engine import get_engine

SnapshotHandler = Callable[[str, list[str]], None]
CodeHandler = Callable[[str, str, str], None]


def _default_handler(cond_seq: str, stk_cd: str, event: str) -> None:
    print(f"[jggs] 조건식 {cond_seq} | {stk_cd} ({event})", flush=True)


async def run_condition_search(
    socket_base: str,
    token: str,
    cond_seqs: list[str],
    stop_event: threading.Event,
    *,
    on_code: CodeHandler | None = None,
    on_snapshot: SnapshotHandler | None = None,
    should_continue: Callable[[], bool] | None = None,
    stex_tp: str | None = None,
    log_send: bool = False,
) -> None:
    """asyncio 예제 호환 — 내부적으로 동기 엔진을 블로킹 호출."""
    if log_send:
        print("[jggs] log_send 는 엔진 모드에서 무시됩니다.", flush=True)
    _ = socket_base, token
    run_condition_search_in_thread(
        "",
        "",
        cond_seqs,
        stop_event,
        on_code=on_code,
        on_snapshot=on_snapshot,
        should_continue=should_continue,
        stex_tp=stex_tp,
    )


def run_condition_search_in_thread(
    socket_base: str,
    token: str,
    cond_seqs: list[str],
    stop_event: threading.Event,
    **kwargs: Any,
) -> None:
    """jggs test / start jggs — 공유 WebSocket 엔진에서 조건검색 구독."""
    _ = socket_base, token
    handler = kwargs.get("on_code") or _default_handler
    try:
        get_engine().start_condition_search(
            cond_seqs,
            stop_event,
            on_code=handler,
            on_snapshot=kwargs.get("on_snapshot"),
            should_continue=kwargs.get("should_continue"),
            stex_tp=kwargs.get("stex_tp"),
        )
    except RuntimeError as exc:
        print(f"[jggs] {exc}", flush=True)
    except Exception as exc:
        print(f"[jggs] 스트림 오류: {exc}", flush=True)
