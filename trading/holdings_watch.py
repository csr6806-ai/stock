"""장 중 보유 종목 변경 감시 (10초 주기)."""

from __future__ import annotations

import threading
import time

from utils.account import get_api_account_number
from telegram.tel_send import send_message
from trading.trade_log import HoldingFill, finalize_day_and_report, record_fill_from_holdings
from utils.formatters import normalize_stk_cd, parse_qty
from utils.kt00004_fields import holdings_rows
from utils.market_hours import is_market_open

POLL_INTERVAL_SEC = 10
_OFF_MARKET_SLEEP_SEC = 30
_MAX_BACKOFF_SEC = 60.0
_MIN_POLL_SEC = 1.0

_stop_event = threading.Event()
_thread: threading.Thread | None = None
_prev: dict[str, tuple[int, str]] | None = None
_was_market_open = False
_session_fingerprint: str | None = None
_consecutive_failures = 0
_state_lock = threading.RLock()
_lifecycle_lock = threading.Lock()


def _current_session_fingerprint() -> str | None:
    from utils import session

    mode = session.get_trading_mode()
    host = session.get_host_url()
    if not mode or not host:
        return None
    try:
        acnt = get_api_account_number()
    except RuntimeError:
        return None
    return f"{mode}|{host}|{acnt}"


def _failure_wait() -> float:
    exp = min(max(_consecutive_failures - 1, 0), 3)
    return min(_MAX_BACKOFF_SEC, POLL_INTERVAL_SEC * (2 ** exp))


def reset_holdings_snapshot(reason: str = "") -> None:
    """login paper↔real 등 세션·계좌 변경 시 가짜 매도 diff 방지."""
    global _prev, _session_fingerprint, _consecutive_failures
    with _state_lock:
        _prev = None
        _consecutive_failures = 0
        _session_fingerprint = _current_session_fingerprint()
    note = "[holdings] 보유 비교 기준 초기화"
    if reason:
        note += f" ({reason})"
    print(note, flush=True)


def _fetch_snapshot() -> dict[str, tuple[int, str]] | None:
    from api.kt00004 import fn_kt00004
    from utils import session

    try:
        host = session.get_host_url()
        if not host or not session.get_token():
            return None
        result = fn_kt00004(host, get_api_account_number())
        if isinstance(result, dict):
            try:
                from utils.account_quotes import save_account_quotes

                save_account_quotes(result)
            except Exception as exc:
                print(f"[holdings] 시세 스냅샷 저장 실패: {exc}", flush=True)
        if not isinstance(result, dict):
            print("[holdings] 조회 실패: 비정상 응답", flush=True)
            return None
        if result.get("return_code") not in (0, "0", None):
            print(
                f"[holdings] 조회 실패: {result.get('return_msg')}",
                flush=True,
            )
            return None

        snapshot: dict[str, tuple[int, str]] = {}
        for item in holdings_rows(result):
            stk_cd = normalize_stk_cd(str(item.get("stk_cd", "")))
            if not stk_cd:
                continue
            qty = parse_qty(item.get("rmnd_qty", "0"))
            if qty <= 0:
                continue
            stk_nm = (item.get("stk_nm") or stk_cd).strip()
            snapshot[stk_cd] = (qty, stk_nm)
        return snapshot
    except Exception as exc:
        print(f"[holdings] 조회 오류: {exc}", flush=True)
        return None


def _detect_fills(
    prev: dict[str, tuple[int, str]],
    curr: dict[str, tuple[int, str]],
) -> list[HoldingFill]:
    fills: list[HoldingFill] = []

    for stk_cd, (qty, name) in curr.items():
        if stk_cd not in prev:
            fills.append(
                HoldingFill(
                    stk_cd=stk_cd,
                    stk_nm=name,
                    side="매수",
                    qty=qty,
                    remaining_qty=qty,
                ),
            )
            continue
        prev_qty, _ = prev[stk_cd]
        if qty > prev_qty:
            fills.append(
                HoldingFill(
                    stk_cd=stk_cd,
                    stk_nm=name,
                    side="매수",
                    qty=qty - prev_qty,
                    remaining_qty=qty,
                ),
            )

    for stk_cd, (prev_qty, name) in prev.items():
        if stk_cd not in curr:
            fills.append(
                HoldingFill(
                    stk_cd=stk_cd,
                    stk_nm=name,
                    side="매도",
                    qty=prev_qty,
                    remaining_qty=0,
                ),
            )
            continue
        curr_qty, curr_name = curr[stk_cd]
        label = curr_name or name
        if curr_qty < prev_qty:
            fills.append(
                HoldingFill(
                    stk_cd=stk_cd,
                    stk_nm=label,
                    side="매도",
                    qty=prev_qty - curr_qty,
                    remaining_qty=curr_qty,
                ),
            )

    return fills


def _diff_messages(fills: list[HoldingFill]) -> list[str]:
    lines: list[str] = []
    for fill in fills:
        if fill.side == "매수":
            if fill.remaining_qty == fill.qty:
                lines.append(
                    f"[holdings] 매수 · {fill.stk_nm}({fill.stk_cd}) "
                    f"보유 {fill.qty}주 (신규)",
                )
            else:
                lines.append(
                    f"[holdings] 매수 · {fill.stk_nm}({fill.stk_cd}) "
                    f"+{fill.qty}주 (잔고 {fill.remaining_qty}주)",
                )
        else:
            if fill.remaining_qty == 0:
                lines.append(
                    f"[holdings] 매도 · {fill.stk_nm}({fill.stk_cd}) "
                    f"전량 {fill.qty}주",
                )
            else:
                lines.append(
                    f"[holdings] 매도 · {fill.stk_nm}({fill.stk_cd}) "
                    f"-{fill.qty}주 (잔고 {fill.remaining_qty}주)",
                )
    return lines


def _notify(lines: list[str]) -> None:
    """체결 줄은 콘솔에만 남긴다. 텔레그램에는 보내지 않는다."""
    for line in lines:
        print(line, flush=True)


def _on_market_closed() -> None:
    try:
        report = finalize_day_and_report()
    except Exception as exc:
        print(f"[holdings] 장마감 리포트 실패: {exc}", flush=True)
        return
    if not report:
        return
    try:
        send_message(report)
    except Exception as exc:
        print(f"[holdings] 장마감 텔레그램 전송 실패: {exc}", flush=True)


def _mark_fetch_failure() -> float:
    global _consecutive_failures
    with _state_lock:
        _consecutive_failures += 1
        return _failure_wait()


def _tick() -> float:
    """감시 1주기 → 다음 대기 초."""
    global _prev, _was_market_open, _session_fingerprint, _consecutive_failures
    started = time.monotonic()
    open_now = is_market_open()
    with _state_lock:
        was_open = _was_market_open
    if was_open and not open_now:
        _on_market_closed()
        with _state_lock:
            _prev = None
            _was_market_open = False
    else:
        with _state_lock:
            _was_market_open = open_now

    if not open_now:
        return _OFF_MARKET_SLEEP_SEC

    fp_before = _current_session_fingerprint()
    if fp_before is None:
        return _mark_fetch_failure()

    with _state_lock:
        if fp_before != _session_fingerprint:
            _session_fingerprint = fp_before
            _prev = None
            print(
                "[holdings] 로그인·계좌 변경 — 이전 잔고와 비교하지 않고 "
                "새 기준만 잡습니다.",
                flush=True,
            )

    snap = _fetch_snapshot()
    fp_after = _current_session_fingerprint()
    if snap is None:
        return _mark_fetch_failure()
    if fp_after is not None and fp_after != fp_before:
        print("[holdings] 조회 중 세션 변경 — 이번 스냅샷은 버립니다.", flush=True)
        elapsed = time.monotonic() - started
        return max(_MIN_POLL_SEC, POLL_INTERVAL_SEC - elapsed)

    fills: list[HoldingFill] = []
    with _state_lock:
        _consecutive_failures = 0
        prev = _prev
        if prev is not None:
            fills = _detect_fills(prev, snap)
        _prev = dict(snap)
    if fills:
        for fill in fills:
            try:
                record_fill_from_holdings(fill)
            except Exception as exc:
                print(f"[trade_log] 기록 실패: {exc}", flush=True)
        _notify(_diff_messages(fills))
    elapsed = time.monotonic() - started
    return max(_MIN_POLL_SEC, POLL_INTERVAL_SEC - elapsed)


def _loop() -> None:
    global _prev, _was_market_open, _session_fingerprint, _consecutive_failures
    with _state_lock:
        _prev = None
        _session_fingerprint = None
        _was_market_open = False
        _consecutive_failures = 0
    print("[holdings] 보유 변경 감시 시작 (장 중 10초 주기)", flush=True)

    while not _stop_event.is_set():
        try:
            wait = _tick()
        except Exception as exc:
            print(f"[holdings] 감시 중 오류 (계속): {exc!r}", flush=True)
            wait = POLL_INTERVAL_SEC
        if _stop_event.wait(timeout=wait):
            break

    print("[holdings] 보유 변경 감시 종료", flush=True)


def start_holdings_watch() -> None:
    global _thread
    with _lifecycle_lock:
        if _thread is not None and _thread.is_alive():
            return
        _stop_event.clear()
        _thread = threading.Thread(
            target=_loop,
            name="holdings-watch",
            daemon=True,
        )
        _thread.start()


def stop_holdings_watch(timeout: float = 3.0) -> None:
    _stop_event.set()
    with _lifecycle_lock:
        thread = _thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=timeout)
