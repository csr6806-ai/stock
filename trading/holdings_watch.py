"""장 중 보유 종목 변경 감시 (10초 주기)."""

from __future__ import annotations

import threading
import time

from utils.account import get_api_account_number
from telegram.tel_send import send_message
from telegram.commands.report import fetch_account_report_text
from trading.trade_log import HoldingFill, finalize_day_and_report, record_fill_from_holdings
from utils.kt00004_fields import holdings_rows
from utils.market_hours import is_market_open

POLL_INTERVAL_SEC = 10
_OFF_MARKET_SLEEP_SEC = 30

_stop_event = threading.Event()
_thread: threading.Thread | None = None
_prev: dict[str, tuple[int, str]] | None = None
_was_market_open = False
_session_fingerprint: str | None = None


def _normalize_stk_cd(raw: str) -> str:
    value = str(raw).strip()
    if len(value) >= 7 and value[0].isalpha():
        return value[1:7]
    if value.isdigit():
        return value.zfill(6)
    return value[-6:] if len(value) > 6 else value


def _parse_qty(raw) -> int:
    try:
        return int(str(raw).replace(",", "").strip())
    except ValueError:
        return 0


def _current_session_fingerprint() -> str | None:
    from utils import session

    mode = session.get_trading_mode()
    host = session.get_host_url()
    if not mode or not host:
        return None
    try:
        acnt = get_api_account_number()
    except RuntimeError:
        acnt = "?"
    return f"{mode}|{host}|{acnt}"


def reset_holdings_snapshot(reason: str = "") -> None:
    """login paper↔real 등 세션·계좌 변경 시 가짜 매도 diff 방지."""
    global _prev, _session_fingerprint
    _prev = None
    _session_fingerprint = _current_session_fingerprint()
    note = "[holdings] 보유 비교 기준 초기화"
    if reason:
        note += f" ({reason})"
    print(note, flush=True)


def _fetch_snapshot() -> dict[str, tuple[int, str]] | None:
    from api.kt00004 import fn_kt00004
    from utils import session

    host = session.get_host_url()
    if not host or not session.get_token():
        return None

    try:
        result = fn_kt00004(host, get_api_account_number())
    except Exception as exc:
        print(f"[holdings] 조회 오류: {exc}", flush=True)
        return None

    if result.get("return_code") not in (0, "0", None):
        print(
            f"[holdings] 조회 실패: {result.get('return_msg')}",
            flush=True,
        )
        return None

    snapshot: dict[str, tuple[int, str]] = {}
    for item in holdings_rows(result):
        stk_cd = _normalize_stk_cd(str(item.get("stk_cd", "")))
        if not stk_cd:
            continue
        qty = _parse_qty(item.get("rmnd_qty", "0"))
        if qty <= 0:
            continue
        stk_nm = (item.get("stk_nm") or stk_cd).strip()
        snapshot[stk_cd] = (qty, stk_nm)

    return snapshot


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
    for line in lines:
        print(line, flush=True)
    text = "\n".join(lines)
    if len(text) > 3500:
        text = text[:3500] + "\n...(생략)"
    try:
        send_message(text)
    except Exception as exc:
        print(f"[holdings] 텔레그램 전송 실패: {exc}", flush=True)


def _notify_balance_after_fill() -> None:
    report = fetch_account_report_text()
    if not report:
        return
    try:
        send_message(report)
    except Exception as exc:
        print(f"[holdings] 체결 후 잔고 텔레그램 전송 실패: {exc}", flush=True)


def _on_market_closed() -> None:
    report = finalize_day_and_report()
    if not report:
        return
    try:
        send_message(report)
    except Exception as exc:
        print(f"[holdings] 장마감 텔레그램 전송 실패: {exc}", flush=True)


def _loop() -> None:
    global _prev, _was_market_open, _session_fingerprint
    _prev = None
    _session_fingerprint = None
    _was_market_open = False
    print("[holdings] 보유 변경 감시 시작 (장 중 10초 주기)", flush=True)

    while not _stop_event.is_set():
        open_now = is_market_open()
        if _was_market_open and not open_now:
            _on_market_closed()
            _prev = None
        _was_market_open = open_now

        if not open_now:
            if _stop_event.wait(timeout=_OFF_MARKET_SLEEP_SEC):
                break
            continue

        snap = _fetch_snapshot()
        if snap is not None:
            fp = _current_session_fingerprint()
            if fp != _session_fingerprint:
                _session_fingerprint = fp
                _prev = None
                print(
                    "[holdings] 로그인·계좌 변경 — 이전 잔고와 비교하지 않고 "
                    "새 기준만 잡습니다.",
                    flush=True,
                )
            if _prev is not None:
                fills = _detect_fills(_prev, snap)
                if fills:
                    for fill in fills:
                        try:
                            record_fill_from_holdings(fill)
                        except Exception as exc:
                            print(f"[trade_log] 기록 실패: {exc}", flush=True)
                    _notify(_diff_messages(fills))
                    _notify_balance_after_fill()
            _prev = dict(snap)

        if _stop_event.wait(timeout=POLL_INTERVAL_SEC):
            break

    print("[holdings] 보유 변경 감시 종료", flush=True)


def start_holdings_watch() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop_event.clear()
    _thread = threading.Thread(
        target=_loop,
        name="holdings-watch",
        daemon=True,
    )
    _thread.start()


def stop_holdings_watch() -> None:
    _stop_event.set()
