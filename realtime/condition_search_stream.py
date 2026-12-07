"""ka10171(CNSRLST) → ka10173(CNSRREQ) 조건검색 실시간 WebSocket 수신."""

from __future__ import annotations

import json
import threading
from typing import Any, Callable

from websocket import WebSocketApp

from realtime.dostk_websocket import _ws_url

CodeHandler = Callable[[str, str, str], None]

_DEFAULT_SEARCH_TYPE = "1"


def _is_ok_return_code(code: Any) -> bool:
    if code is None:
        return False
    return str(code) in ("0", "0.0")


def extract_code_from_cnsr_row(row: Any) -> str | None:
    """CNSRREQ 조회 행 — jmcode(ka10173 예) 또는 9001(ka10172 형식) 모두 처리."""
    if isinstance(row, dict):
        for key in ("jmcode", "9001", "stk_cd"):
            val = row.get(key)
            if val:
                return str(val).strip()
        return None
    if isinstance(row, (list, tuple)) and row:
        return str(row[0]).strip()
    return None


def normalize_stk_cd(raw: str) -> str:
    """jmcode(A005930) 또는 6자리 종목코드를 6자리 코드로 정규화."""
    value = str(raw).strip()
    if len(value) >= 7 and value[0].isalpha():
        return value[1:7]
    if len(value) > 6:
        return value[-6:]
    return value


def _default_print_handler(cond_seq: str, stk_cd: str, event: str) -> None:
    print(f"[jggs] 조건식 {cond_seq} | {stk_cd} ({event})", flush=True)


def _cnsrreq_payload(seq: str) -> dict[str, str]:
    from utils.settings import get_jggs_stex_tp

    return {
        "trnm": "CNSRREQ",
        "seq": str(seq),
        "search_type": _DEFAULT_SEARCH_TYPE,
        "stex_tp": get_jggs_stex_tp(),
    }


class ConditionSearchStream:
    """jggs 배정 조건식 번호 목록에 대해 실시간 조건검색을 구독한다."""

    def __init__(
        self,
        socket_base: str,
        token: str,
        cond_seqs: list[str],
        stop_event: threading.Event,
        on_code: CodeHandler | None = None,
    ) -> None:
        self._url = _ws_url(socket_base)
        self._token = token
        self._cond_seqs = [str(s) for s in cond_seqs]
        self._stop_event = stop_event
        self._on_code = on_code or _default_print_handler
        self._ws: WebSocketApp | None = None
        self._login_ok = False
        self._cnsrlst_done = False
        from realtime.signal_debounce import refresh_from_settings

        self._debouncer = refresh_from_settings()

    def _should_stop(self) -> bool:
        return self._stop_event.is_set()

    def _emit(self, cond_seq: str, stk_cd: str, event: str, *, is_snapshot: bool = False) -> None:
        code = normalize_stk_cd(stk_cd)
        if not code:
            return
        # 이탈은 항상 통과(상태 정리용). 편입·조회·실시간은 디바운스.
        if event not in ("이탈",) and not self._debouncer.allow(
            code, event=event, key=str(cond_seq), is_snapshot=is_snapshot
        ):
            return
        self._on_code(cond_seq, code, event)

    def _handle_cnsrreq_snapshot(self, data: dict[str, Any]) -> None:
        cond_seq = str(data.get("seq", "")).strip()
        rows = data.get("data") or []
        count = 0
        for row in rows:
            raw = extract_code_from_cnsr_row(row)
            if not raw:
                continue
            self._emit(cond_seq, raw, "조회", is_snapshot=True)
            count += 1
        print(f"[jggs] 조건식 {cond_seq} 조회 {count}건", flush=True)
        if count == 0 and rows:
            print(
                f"[jggs] data는 {len(rows)}행이나 종목코드를 파싱하지 못했습니다. "
                f"첫 행 키: {list(rows[0].keys()) if isinstance(rows[0], dict) else type(rows[0])}",
                flush=True,
            )
        elif count == 0:
            from utils.settings import get_jggs_stex_tp

            stex = get_jggs_stex_tp()
            print(
                f"[jggs] 조건식 {cond_seq} 조회 0건 — cond 로 조건식 번호 확인, "
                f"영웅문 거래소(KRX/통합)와 settings jggs_stex_tp({stex}) 일치 여부 확인",
                flush=True,
            )

    def _handle_real(self, data: dict[str, Any]) -> None:
        for row in data.get("data") or []:
            if not isinstance(row, dict):
                continue
            values = row.get("values") or {}
            cond_seq = str(values.get("841", ""))
            stk_raw = values.get("9001") or row.get("item") or ""
            action = str(values.get("843", "")).upper()
            event = "실시간"
            if action == "I":
                event = "편입"
            elif action == "D":
                event = "이탈"
            if stk_raw:
                self._emit(cond_seq, str(stk_raw), event)

    def _on_message(self, _ws: WebSocketApp, message: str) -> None:
        if self._should_stop():
            _ws.close()
            return

        data = json.loads(message)
        trnm = data.get("trnm")

        if trnm == "PING":
            _ws.send(message)
            return

        if trnm == "LOGIN":
            if not _is_ok_return_code(data.get("return_code")):
                msg = data.get("return_msg") or "WebSocket 로그인 실패"
                print(f"[jggs] {msg}", flush=True)
                _ws.close()
                return
            self._login_ok = True
            _ws.send(json.dumps({"trnm": "CNSRLST"}))
            return

        if trnm == "CNSRLST":
            if not _is_ok_return_code(data.get("return_code")):
                msg = data.get("return_msg") or "조건검색 목록 조회 실패"
                print(f"[jggs] {msg}", flush=True)
                _ws.close()
                return
            self._cnsrlst_done = True
            for seq in self._cond_seqs:
                if self._should_stop():
                    break
                _ws.send(json.dumps(_cnsrreq_payload(seq)))
            print(
                f"[jggs] CNSRREQ 등록 완료 (조건식: {', '.join(self._cond_seqs)})",
                flush=True,
            )
            return

        if trnm == "CNSRREQ":
            if not _is_ok_return_code(data.get("return_code")):
                seq = data.get("seq", "?")
                msg = data.get("return_msg") or "조건검색 요청 실패"
                print(f"[jggs] 조건식 {seq}: {msg}", flush=True)
                return
            self._handle_cnsrreq_snapshot(data)
            return

        if trnm == "REAL":
            self._handle_real(data)
            return

    def _on_open(self, ws: WebSocketApp) -> None:
        self._debouncer.mark_reconnect()
        ws.send(json.dumps({"trnm": "LOGIN", "token": self._token}))

    def _on_error(self, _ws: WebSocketApp, error: Exception) -> None:
        if not self._should_stop():
            print(f"[jggs] WebSocket 오류: {error}", flush=True)

    def _on_close(self, _ws: WebSocketApp, _status: int | None, _msg: str | None) -> None:
        if not self._should_stop():
            print("[jggs] WebSocket 연결이 종료되었습니다.", flush=True)

    def run(self) -> None:
        self._ws = WebSocketApp(
            self._url,
            on_open=self._on_open,
            on_message=self._on_message,
            on_error=self._on_error,
            on_close=self._on_close,
        )
        self._ws.run_forever()

    def close(self) -> None:
        if self._ws:
            self._ws.close()
