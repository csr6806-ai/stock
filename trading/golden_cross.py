import threading
from datetime import datetime

import requests

from telegram.tel_send import send_message
from utils.gdcrs_watchlist import list_items
from utils.ma import is_golden_cross
from utils.market_hours import is_trading_session
from utils.settings import get_gdcrs_interval, get_market_hours

stop_event = threading.Event()
_running = False
_monitor_thread: threading.Thread | None = None
_triggered_stocks: set[str] = set()
_last_trading_date: str | None = None

POLL_INTERVAL_SEC = 60
_TOKEN_ERROR_KEYWORDS = ("token", "토큰", "인증", "authorization", "expired", "만료")


def _reset_daily_state_if_needed() -> None:
    global _last_trading_date, _triggered_stocks
    today = datetime.now().strftime("%Y-%m-%d")
    if _last_trading_date != today:
        _last_trading_date = today
        _triggered_stocks.clear()


def _looks_like_token_error(message: str) -> bool:
    lower = message.lower()
    return any(keyword in lower for keyword in _TOKEN_ERROR_KEYWORDS)


def _try_relogin() -> None:
    from telegram.commands.login import handle_login
    from utils import session

    mode = session.get_trading_mode() or "paper"
    result = handle_login(mode)
    send_message(f"[gdcrs] 토큰/인증 오류로 재로그인 시도\n{result}")
    print(f"[gdcrs] 재로그인: {result}")


def _execute_buy_max(stk_cd: str, amount: int) -> str:
    from telegram.commands.buy import handle_buy
    from utils.trade_strategy import strategy_scope

    with strategy_scope("gdcrs"):
        return handle_buy(f"buy {stk_cd} max {amount}")


def _monitor_once() -> None:
    from api.ka10080 import fetch_minute_closes
    from utils import session

    if not is_trading_session():
        return

    _reset_daily_state_if_needed()

    host = session.get_host_url()
    if not host or not session.is_logged_in():
        return

    short_period, long_period = get_gdcrs_interval()
    min_bars = long_period + 2
    items = list_items()
    if not items:
        return

    token_error_seen = False

    from utils.holdings import auto_trade_buy_block_reason, fetch_held_codes
    from utils.stock_blacklist import is_blacklisted

    held_codes = fetch_held_codes(host)

    for item in items:
        if stop_event.is_set():
            break

        stk_cd = str(item.get("stk_cd", "")).strip()
        if not stk_cd or stk_cd in _triggered_stocks or is_blacklisted(stk_cd):
            continue

        try:
            amount = int(item.get("amount", 0))
        except (TypeError, ValueError):
            continue
        if amount <= 0:
            continue

        stk_nm = (item.get("stk_nm") or "").strip()
        label = f"{stk_nm}({stk_cd})" if stk_nm else stk_cd

        try:
            closes = fetch_minute_closes(host, stk_cd, min_bars)
        except (RuntimeError, requests.RequestException) as exc:
            msg = str(exc)
            print(f"[gdcrs] {label} 분봉 조회 실패: {msg}")
            if _looks_like_token_error(msg):
                token_error_seen = True
            continue

        if not is_golden_cross(closes, short_period, long_period):
            continue

        from realtime.signal_debounce import get_debouncer

        if not get_debouncer().allow(stk_cd, event="golden_cross", key="gdcrs"):
            print(f"[gdcrs] 디바운싱 skip: {label}", flush=True)
            continue

        # MTF: 분봉 골든크로스라도 일봉 역배열이면 보류
        try:
            from trading.mtf_filter import check_entry_timing
            from trading.stock_recommender import load_daily_frame

            daily = load_daily_frame(host, stk_cd)
            timing = check_entry_timing(daily)
            if not timing.ok:
                print(f"[gdcrs] MTF/페이스 보류 {label}: {timing.reason}", flush=True)
                continue
        except Exception as exc:
            print(f"[gdcrs] MTF 검사 실패(통과 허용) {label}: {exc}", flush=True)

        block = auto_trade_buy_block_reason(stk_cd, held_codes)
        if block:
            print(f"[gdcrs] {block}", flush=True)
            continue

        notice = f"[gdcrs 골든크로스] {label}\n단기 MA {short_period} / 장기 MA {long_period}"
        print(notice)
        send_message(notice)

        buy_result = _execute_buy_max(stk_cd, amount)
        send_message(buy_result)
        print(f"[gdcrs] 매수 결과 ({label}): {buy_result.splitlines()[0]}")

        _triggered_stocks.add(stk_cd)

    if token_error_seen:
        _try_relogin()


def _run_monitor() -> None:
    global _running
    print("[gdcrs] 골든크로스 모니터링 시작")
    try:
        while not stop_event.is_set():
            try:
                _monitor_once()
            except Exception as exc:
                print(f"[gdcrs] 모니터링 루프 오류: {exc}")
                send_message(f"[gdcrs] 모니터링 오류: {exc}")

            if stop_event.wait(timeout=POLL_INTERVAL_SEC):
                break
    finally:
        _running = False
        print("[gdcrs] 골든크로스 모니터링 종료")


def start_golden_cross_monitor() -> str:
    global _running, _monitor_thread, _triggered_stocks

    if _running:
        return "골든크로스 모니터링이 이미 실행 중입니다."

    from utils import session

    if not session.is_logged_in():
        return "로그인 후 start gdcrs 명령을 사용해 주세요."

    items = list_items()
    if not items:
        return "골든크로스 감시 종목이 없습니다. gdcrs add 로 종목을 등록해 주세요."

    short_period, long_period = get_gdcrs_interval()
    start_str, end_str = get_market_hours()

    _triggered_stocks.clear()
    stop_event.clear()
    _running = True
    _monitor_thread = threading.Thread(target=_run_monitor, daemon=True)
    _monitor_thread.start()

    market_note = "장 시간 내 분봉 감시 및 자동 매수" if is_trading_session() else "장 외 시간 — 장 시작 후 자동 감시"
    return (
        "골든크로스 모니터링을 시작했습니다.\n"
        f"감시 종목: {len(items)}개\n"
        f"MA: 단기 {short_period} / 장기 {long_period} (1분봉 기준)\n"
        f"장 시간: {start_str} ~ {end_str}\n"
        f"{market_note}\n"
        f"감시 주기: {POLL_INTERVAL_SEC}초"
    )


def stop_golden_cross_monitor() -> str:
    global _running

    if not _running:
        return "실행 중인 골든크로스 모니터링이 없습니다."

    stop_event.set()
    return "골든크로스 모니터링을 중지했습니다."


def is_running() -> bool:
    return _running
