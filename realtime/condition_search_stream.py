"""ka10171(CNSRLST) → ka10173(CNSRREQ) 조건검색 실시간 WebSocket 수신."""

from __future__ import annotations

import json
import random
import threading
import time
from datetime import datetime
from typing import Any, Callable

from websocket import WebSocketApp

from realtime.dostk_websocket import _ws_url

CodeHandler = Callable[[str, str, str], None]

_DEFAULT_SEARCH_TYPE = "1"
_STREAM_DEFAULTS = {
    "reconnect_enabled": True,
    "reconnect_base_sec": 1.0,
    "reconnect_max_sec": 30.0,
    "reconnect_jitter_ratio": 0.2,
    "reconnect_max_attempts": 0,
    "reconnect_reset_after_sec": 60.0,
    "ping_interval_sec": 25,
    "ping_timeout_sec": 10,
    "log_throttle_sec": 30.0,
}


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


def _finite_float(raw, default: float, *, minimum: float | None = None) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if value != value:
        return default
    if minimum is not None and value < minimum:
        return default
    return value


def _load_stream_cfg(cfg: dict | None) -> dict:
    raw = dict(_STREAM_DEFAULTS)
    if cfg is None:
        try:
            from utils.settings import _merged_block

            loaded = _merged_block("condition_stream")
            if isinstance(loaded, dict):
                raw.update(loaded)
        except Exception:
            pass
    elif isinstance(cfg, dict):
        raw.update(cfg)
    out = {
        "reconnect_enabled": bool(raw.get("reconnect_enabled", True)),
        "reconnect_base_sec": _finite_float(raw.get("reconnect_base_sec", 1.0), 1.0, minimum=0.0),
        "reconnect_max_sec": _finite_float(raw.get("reconnect_max_sec", 30.0), 30.0, minimum=0.2),
        "reconnect_jitter_ratio": _finite_float(raw.get("reconnect_jitter_ratio", 0.2), 0.2, minimum=0.0),
        "reconnect_reset_after_sec": _finite_float(raw.get("reconnect_reset_after_sec", 60.0), 60.0, minimum=0.0),
        "log_throttle_sec": _finite_float(raw.get("log_throttle_sec", 30.0), 30.0, minimum=0.0),
    }
    try:
        attempts = int(raw.get("reconnect_max_attempts", 0))
    except (TypeError, ValueError):
        attempts = 0
    out["reconnect_max_attempts"] = max(0, attempts)
    try:
        ping_timeout = int(raw.get("ping_timeout_sec", 10))
    except (TypeError, ValueError):
        ping_timeout = 10
    try:
        ping_interval = int(raw.get("ping_interval_sec", 25))
    except (TypeError, ValueError):
        ping_interval = 25
    ping_timeout = max(1, ping_timeout)
    if ping_interval <= ping_timeout:
        ping_interval = max(15, ping_timeout + 5)
    out["ping_timeout_sec"] = ping_timeout
    out["ping_interval_sec"] = ping_interval
    if out["reconnect_base_sec"] <= 0:
        out["reconnect_base_sec"] = 1.0
    return out


class ConditionSearchStream:
    """jggs 배정 조건식 번호 목록에 대해 실시간 조건검색을 구독한다."""

    def __init__(
        self,
        socket_base: str,
        token: str,
        cond_seqs: list[str],
        stop_event: threading.Event,
        on_code: CodeHandler | None = None,
        *,
        token_provider: Callable[[], str] | None = None,
        cfg: dict | None = None,
    ) -> None:
        self._url = _ws_url(socket_base)
        self._token = token
        self._cond_seqs = [str(s) for s in cond_seqs]
        self._stop_event = stop_event
        self._on_code = on_code or _default_print_handler
        self._token_provider = token_provider
        self._cfg = _load_stream_cfg(cfg)
        self._lock = threading.RLock()
        self._ws: WebSocketApp | None = None
        self._login_ok = False
        self._cnsrlst_done = False
        self._connected = False
        self._connected_at = 0.0
        self._login_failed = False
        self._reconnect_count = 0
        self._consecutive_failures = 0
        self._msg_count = 0
        self._emit_count = 0
        self._leave_pass_count = 0
        self._debounce_drop_count = 0
        self._invalid_json_count = 0
        self._handler_error_count = 0
        self._send_error_count = 0
        self._last_event_ts = ""
        self._last_log_at: dict[str, float] = {}
        self._rng = random.Random()
        from realtime.signal_debounce import refresh_from_settings

        self._debouncer = refresh_from_settings()

    def _should_stop(self) -> bool:
        return self._stop_event.is_set()

    def _log(self, key: str, message: str) -> None:
        now = time.monotonic()
        gap = float(self._cfg.get("log_throttle_sec", 30.0))
        with self._lock:
            prev = self._last_log_at.get(key, 0.0)
            if gap > 0 and now - prev < gap and prev > 0:
                return
            self._last_log_at[key] = now
        print(message, flush=True)

    def _safe_send(self, ws, payload: str | dict) -> bool:
        text = payload if isinstance(payload, str) else json.dumps(payload)
        with self._lock:
            target = ws if ws is not None else self._ws
        if target is None:
            return False
        try:
            target.send(text)
            return True
        except Exception:
            with self._lock:
                self._send_error_count += 1
            return False

    def _safe_close(self, ws) -> None:
        if ws is None:
            return
        try:
            ws.close()
        except Exception:
            pass

    def _emit(self, cond_seq: str, stk_cd: str, event: str, *, is_snapshot: bool = False) -> None:
        code = normalize_stk_cd(stk_cd)
        if not code:
            return
        # 이탈은 항상 통과(상태 정리용). 편입·조회·실시간은 디바운스.
        if event in ("이탈",):
            with self._lock:
                self._leave_pass_count += 1
        elif not self._debouncer.allow(code, event=event, key=str(cond_seq), is_snapshot=is_snapshot):
            with self._lock:
                self._debounce_drop_count += 1
            return
        try:
            self._on_code(str(cond_seq), code, event)
        except Exception as exc:
            with self._lock:
                self._handler_error_count += 1
            self._log("handler", f"[jggs] 조건검색 콜백 오류: {exc}")
            return
        with self._lock:
            self._emit_count += 1
            self._last_event_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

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
            self._safe_close(_ws)
            return
        if not isinstance(message, (str, bytes)):
            with self._lock:
                self._invalid_json_count += 1
            return
        try:
            data = json.loads(message)
        except (json.JSONDecodeError, TypeError, ValueError):
            with self._lock:
                self._invalid_json_count += 1
            return
        if not isinstance(data, dict):
            with self._lock:
                self._invalid_json_count += 1
            return
        with self._lock:
            self._msg_count += 1
        trnm = data.get("trnm")

        if trnm == "PING":
            self._safe_send(_ws, message if isinstance(message, str) else message.decode("utf-8", "replace"))
            return

        if trnm == "LOGIN":
            if not _is_ok_return_code(data.get("return_code")):
                msg = data.get("return_msg") or "WebSocket 로그인 실패"
                print(f"[jggs] {msg}", flush=True)
                with self._lock:
                    self._login_failed = True
                self._safe_close(_ws)
                return
            with self._lock:
                self._login_ok = True
                self._login_failed = False
            self._safe_send(_ws, {"trnm": "CNSRLST"})
            return

        if trnm == "CNSRLST":
            if not _is_ok_return_code(data.get("return_code")):
                msg = data.get("return_msg") or "조건검색 목록 조회 실패"
                print(f"[jggs] {msg}", flush=True)
                self._safe_close(_ws)
                return
            with self._lock:
                self._cnsrlst_done = True
            for seq in self._cond_seqs:
                if self._should_stop():
                    break
                self._safe_send(_ws, _cnsrreq_payload(seq))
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
        with self._lock:
            self._ws = ws
            self._login_ok = False
            self._cnsrlst_done = False
            self._connected = True
            self._connected_at = time.monotonic()
            token = self._token
        self._debouncer.mark_reconnect()
        self._safe_send(ws, {"trnm": "LOGIN", "token": token})

    def _on_error(self, _ws: WebSocketApp, error: Exception) -> None:
        if not self._should_stop():
            self._log("ws_error", f"[jggs] WebSocket 오류: {error}")

    def _on_close(self, _ws: WebSocketApp, _status: int | None, _msg: str | None) -> None:
        with self._lock:
            self._connected = False
        if not self._should_stop():
            print("[jggs] WebSocket 연결이 종료되었습니다.", flush=True)

    def _refresh_token(self) -> None:
        provider = self._token_provider
        if not callable(provider):
            return
        try:
            new_tok = provider()
        except Exception as exc:
            self._log("token", f"[jggs] 토큰 갱신 실패, 기존 토큰 유지: {exc}")
            return
        if isinstance(new_tok, str) and new_tok.strip():
            with self._lock:
                self._token = new_tok.strip()
            return
        self._log("token", "[jggs] 토큰 갱신 결과가 비어 기존 토큰을 유지합니다.")

    def _backoff_delay(self, attempt: int) -> float:
        base = float(self._cfg["reconnect_base_sec"])
        cap = float(self._cfg["reconnect_max_sec"])
        jitter_ratio = float(self._cfg["reconnect_jitter_ratio"])
        raw = min(cap, base * (2 ** min(max(attempt, 1) - 1, 10)))
        jitter = raw * jitter_ratio * self._rng.uniform(-1.0, 1.0)
        return max(0.2, min(cap, raw + jitter))

    def _run_once(self) -> None:
        ws = WebSocketApp(
            self._url,
            on_open=self._on_open,
            on_message=self._on_message,
            on_error=self._on_error,
            on_close=self._on_close,
        )
        with self._lock:
            self._ws = ws
        ws.run_forever(
            ping_interval=int(self._cfg["ping_interval_sec"]),
            ping_timeout=int(self._cfg["ping_timeout_sec"]),
        )

    def run(self) -> None:
        if not self._cfg.get("reconnect_enabled", True):
            self._run_once()
            return
        attempts_started = 0
        while not self._should_stop():
            if attempts_started >= 1 or self._login_failed:
                self._refresh_token()
            started = time.monotonic()
            try:
                self._run_once()
            except Exception as exc:
                self._log("run", f"[jggs] WebSocket 실행 오류: {exc}")
            attempts_started += 1
            if self._should_stop():
                break
            held = time.monotonic() - started
            with self._lock:
                if self._connected_at and (time.monotonic() - self._connected_at) >= float(
                    self._cfg["reconnect_reset_after_sec"]
                ):
                    self._consecutive_failures = 0
                elif held >= float(self._cfg["reconnect_reset_after_sec"]):
                    self._consecutive_failures = 0
                self._consecutive_failures += 1
                self._reconnect_count += 1
                failures = self._consecutive_failures
            max_attempts = int(self._cfg["reconnect_max_attempts"])
            if max_attempts > 0 and failures >= max_attempts:
                print(f"[jggs] 조건검색 재연결 한도 {max_attempts}회 도달 — 수신 중단", flush=True)
                break
            delay = self._backoff_delay(failures)
            if self._stop_event.wait(delay):
                break

    def close(self) -> None:
        with self._lock:
            ws = self._ws
            self._ws = None
            self._connected = False
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    def health_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "connected": bool(self._connected),
                "reconnect_count": int(self._reconnect_count),
                "consecutive_failures": int(self._consecutive_failures),
                "msg_count": int(self._msg_count),
                "emit_count": int(self._emit_count),
                "leave_pass_count": int(self._leave_pass_count),
                "debounce_drop_count": int(self._debounce_drop_count),
                "invalid_json_count": int(self._invalid_json_count),
                "handler_error_count": int(self._handler_error_count),
                "send_error_count": int(self._send_error_count),
                "last_event_ts": str(self._last_event_ts or ""),
            }

    def format_health_report(self) -> str:
        snap = self.health_snapshot()
        state = "OK" if snap["connected"] else "DOWN"
        last = snap["last_event_ts"] or "-"
        summary = (
            "조건검색 실시간 스트림 정상 수신 중"
            if snap["connected"]
            else "조건검색 실시간 스트림 연결 끊김"
        )
        return "\n".join(
            [
                "[1] 실시간 조건검색 스트림 상태",
                "====================",
                (
                    f"* 연결 상태: {state} (재연결 누적 {snap['reconnect_count']}회"
                    f" / 연속 실패 {snap['consecutive_failures']}회)"
                ),
                (
                    f"* 처리 지표: 수신 {snap['msg_count']:,}건 / 전달 {snap['emit_count']:,}건"
                    f" / 이탈통과 {snap['leave_pass_count']:,}건 / 디바운스 드롭 {snap['debounce_drop_count']:,}건"
                ),
                (
                    f"* 오류 격리: 불량 JSON {snap['invalid_json_count']:,}건"
                    f" / 콜백 오류 {snap['handler_error_count']:,}건 / 전송 오류 {snap['send_error_count']:,}건"
                ),
                f"* 마지막 이벤트: {last}",
                f"> 요약: {summary}",
            ]
        )
