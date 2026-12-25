import threading
from datetime import datetime

import requests

from utils.account import get_api_account_number
from telegram.tel_send import send_message
from utils.ma import is_dead_cross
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
    send_message(f"[ddcrs] 토큰/인증 오류로 재로그인 시도\n{result}")
    print(f"[ddcrs] 재로그인: {result}")


def _fetch_holdings(host: str) -> list[dict]:
    from api.kt00004 import fn_kt00004

    result = fn_kt00004(host, get_api_account_number())
    if result.get("return_code") not in (0, "0", None):
        raise RuntimeError(result.get("return_msg", "보유 종목 조회 실패"))
    return result.get("acnt_evlt_dtl", []) or []


def _execute_sell(host: str, stk_cd: str, qty: int, *, reason: str) -> str:
    from api.kt10001 import fn_kt10001
    from trading.trade_log import register_order
    from utils.trade_strategy import strategy_scope

    try:
        with strategy_scope("ddcrs"):
            register_order(stk_cd, "sell", strategy="ddcrs", qty=qty, reason=reason)
            result = fn_kt10001(host, stk_cd, qty)
    except requests.RequestException as exc:
        return f"매도 주문 중 오류가 발생했습니다: {exc}"

    if result.get("return_code") not in (0, "0", None):
        return f"매도 주문 실패: {result.get('return_msg', '알 수 없는 오류')}"

    from utils.sell_cooldown import record_sell

    record_sell(stk_cd)
    order_no = result.get("ord_no") or "-"
    return f"매도 주문 접수 완료: {qty}주 (주문번호 {order_no})"


def _execute_sell_all(host: str, stk_cd: str, qty: int) -> str:
    return _execute_sell(host, stk_cd, qty, reason="데드크로스 (MA 단기선이 장기선 하향 돌파)")


def preempt_sell_qty(qty: int, ratio: float | None = None) -> int:
    """선제 분할 매도 수량. ratio∈(0,1], 최소 1주(보유 있을 때)."""
    from utils.settings import get_realtime_timing

    if qty <= 0:
        return 0
    r = float(get_realtime_timing().get("dead_cross_preempt_ratio", 0.33) if ratio is None else ratio)
    r = max(0.0, min(1.0, r))
    if r <= 0:
        return 0
    n = max(1, int(qty * r))
    return min(n, qty)


def should_preempt_partial(stk_cd: str) -> bool:
    """데드크로스 + jggs 수급 약화 동시 → 선제 분할 매도."""
    from trading.jggs_stream import is_supply_weak

    return is_supply_weak(stk_cd)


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

    token_error_seen = False

    try:
        holdings = _fetch_holdings(host)
    except (RuntimeError, requests.RequestException) as exc:
        msg = str(exc)
        print(f"[ddcrs] 보유 종목 조회 실패: {msg}")
        if _looks_like_token_error(msg):
            _try_relogin()
        return

    if not holdings:
        return

    from utils.stock_blacklist import is_blacklisted

    for item in holdings:
        if stop_event.is_set():
            break

        stk_cd = str(item.get("stk_cd", "")).strip()
        if not stk_cd or stk_cd in _triggered_stocks or is_blacklisted(stk_cd):
            continue

        try:
            qty = int(str(item.get("rmnd_qty", "0")).replace(",", ""))
        except ValueError:
            continue
        if qty <= 0:
            continue

        stk_nm = (item.get("stk_nm") or "").strip()
        label = f"{stk_nm}({stk_cd})" if stk_nm else stk_cd

        try:
            closes = fetch_minute_closes(host, stk_cd, min_bars)
        except (RuntimeError, requests.RequestException) as exc:
            msg = str(exc)
            print(f"[ddcrs] {label} 분봉 조회 실패: {msg}")
            if _looks_like_token_error(msg):
                token_error_seen = True
            continue

        if not is_dead_cross(closes, short_period, long_period):
            continue

        if should_preempt_partial(stk_cd):
            from trading.mtf_filter import note_preempt_sell
            from utils.settings import get_realtime_timing

            ratio = float(get_realtime_timing().get("dead_cross_preempt_ratio", 0.33))
            sell_qty = preempt_sell_qty(qty, ratio)
            notice = (
                f"[ddcrs 선제 분할] {label}\n"
                f"데드크로스 + jggs 수급 약화\n"
                f"단기 MA {short_period} / 장기 MA {long_period}\n"
                f"보유 {qty}주 중 {sell_qty}주 ({ratio:.0%}) 선제 매도"
            )
            print(notice)
            send_message(notice)
            sell_result = _execute_sell(
                host,
                stk_cd,
                sell_qty,
                reason=f"데드크로스+수급약화 선제 {ratio:.0%} 분할",
            )
            note_preempt_sell()
            from trading.jggs_stream import clear_supply_weak

            clear_supply_weak(stk_cd)
        else:
            notice = (
                f"[ddcrs 데드크로스] {label}\n"
                f"단기 MA {short_period} / 장기 MA {long_period}\n"
                f"보유 {qty}주 전량 매도"
            )
            print(notice)
            send_message(notice)
            sell_result = _execute_sell_all(host, stk_cd, qty)

        send_message(sell_result)
        print(f"[ddcrs] 매도 결과 ({label}): {sell_result}")

        _triggered_stocks.add(stk_cd)

    if token_error_seen:
        _try_relogin()


def _run_monitor() -> None:
    global _running
    print("[ddcrs] 데드크로스 모니터링 시작")
    try:
        while not stop_event.is_set():
            try:
                _monitor_once()
            except Exception as exc:
                print(f"[ddcrs] 모니터링 루프 오류: {exc}")
                send_message(f"[ddcrs] 모니터링 오류: {exc}")

            if stop_event.wait(timeout=POLL_INTERVAL_SEC):
                break
    finally:
        _running = False
        print("[ddcrs] 데드크로스 모니터링 종료")


def start_dead_cross_monitor() -> str:
    global _running, _monitor_thread, _triggered_stocks

    if _running:
        return "데드크로스 모니터링이 이미 실행 중입니다."

    from utils import session

    if not session.is_logged_in():
        return "로그인 후 start ddcrs 명령을 사용해 주세요."

    short_period, long_period = get_gdcrs_interval()
    start_str, end_str = get_market_hours()

    _triggered_stocks.clear()
    stop_event.clear()
    _running = True
    _monitor_thread = threading.Thread(target=_run_monitor, daemon=True)
    _monitor_thread.start()

    market_note = (
        "장 시간 내 보유 종목 분봉 감시 및 데드크로스 시 전량 매도"
        if is_trading_session()
        else "장 외 시간 — 장 시작 후 자동 감시"
    )
    return (
        "데드크로스 모니터링을 시작했습니다.\n"
        "대상: 계좌 보유 종목\n"
        f"MA: 단기 {short_period} / 장기 {long_period} (1분봉, gdcrs intv 설정)\n"
        f"장 시간: {start_str} ~ {end_str}\n"
        f"{market_note}\n"
        f"감시 주기: {POLL_INTERVAL_SEC}초"
    )


def stop_dead_cross_monitor() -> str:
    global _running

    if not _running:
        return "실행 중인 데드크로스 모니터링이 없습니다."

    stop_event.set()
    return "데드크로스 모니터링을 중지했습니다."


def is_running() -> bool:
    return _running
