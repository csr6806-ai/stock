import threading

from utils.account import get_api_account_number
from telegram.tel_send import send_message

stop_event = threading.Event()
_running = False
_sold_stocks: set[str] = set()
_monitor_thread: threading.Thread | None = None

POLL_INTERVAL_SEC = 30


def _parse_rate(value) -> float:
    """수익률 값을 float로 안전하게 변환합니다. 기호(%, 쉼표, 공백) 제거"""
    if value is None or value == "":
        return 0.0
    try:
        # 문자열 내 불필요한 기호(%)나 공백, 쉼표 제거 후 float 변환
        cleaned = str(value).replace(",", "").replace("%", "").strip()
        return float(cleaned)
    except ValueError:
        print(f"[stls] 수익률 파싱 오류: '{value}' -> 0.0으로 처리")
        return 0.0


def _is_market_open() -> bool:
    from utils.market_hours import is_market_open

    return is_market_open()


def _exit_reason(
    prft_rt: float,
    tpr: float,
    slr: float,
) -> tuple[str | None, float | None]:
    """익절·손절 판정 (동일 수익률·kt00004 pl_rt 기준)."""
    if prft_rt >= tpr:
        return "익절", tpr
    if prft_rt <= slr:
        return "손절", slr
    return None, None


def _notify_stls(text: str) -> None:
    print(text, flush=True)
    try:
        send_message(text)
    except Exception as exc:
        print(f"[stls] 텔레그램 전송 실패: {exc}", flush=True)


def _check_and_execute() -> None:
    from api.kt00004 import fn_kt00004
    from api.kt10001 import fn_kt10001
    from utils import session
    from utils.settings import format_rate, get_stop_loss_rate, get_take_profit_rate

    host = session.get_host_url()
    if not host or not session.is_logged_in():
        return

    if not _is_market_open():
        return

    tpr = get_take_profit_rate()
    slr = get_stop_loss_rate()

    try:
        result = fn_kt00004(host, get_api_account_number())
    except Exception as exc:
        print(f"[stls] 계좌 조회 오류: {exc}")
        return

    if result.get("return_code") not in (0, "0", None):
        print(f"[stls] 계좌 조회 실패: {result.get('return_msg')}")
        return

    from utils.kt00004_fields import holding_pl_rt, holdings_rows
    from utils.stock_blacklist import is_blacklisted, normalize_stk_cd

    from trading.auto_stop import registered_codes

    holdings = holdings_rows(result)
    if not holdings:
        print("[stls] 보유 종목 목록이 비어 있습니다 (kt00004 필드 확인)", flush=True)
    managed = registered_codes()

    for item in holdings:
        stk_cd = str(item.get("stk_cd", "") or "").strip()
        stk_nm = (item.get("stk_nm") or "").strip()
        code_key = normalize_stk_cd(stk_cd)
        if not stk_cd or not code_key:
            continue
        if code_key in _sold_stocks or is_blacklisted(stk_cd):
            continue
        if code_key in managed:
            continue

        try:
            qty = int(str(item.get("rmnd_qty", "0")).replace(",", "").lstrip("+-") or "0")
        except ValueError:
            continue
        if qty <= 0:
            continue

        pl_raw = holding_pl_rt(item)
        prft_rt = _parse_rate(pl_raw)
        if not pl_raw:
            print(
                f"[stls] {stk_nm}({stk_cd}) 손익률 필드 없음 — 스킵",
                flush=True,
            )
            continue
        # 디버그용 출력: 손절/익절 판별 로직 추적
        print(
            f"[stls debug] 종목: {stk_nm}({stk_cd}) | 현재수익률: {prft_rt}% "
            f"| 익절기준: +{tpr}% | 손절기준: {slr}%",
            flush=True,
        )

        reason, threshold = _exit_reason(prft_rt, tpr, slr)
        if not reason:
            continue

        from trading.trade_log import register_order
        from utils.trade_strategy import strategy_scope

        strat = f"stls_{reason}"
        order_cd = code_key
        try:
            with strategy_scope(strat):
                register_order(
                    order_cd, "sell", strategy=strat, qty=qty, stk_nm=stk_nm,
                    reason=f"스탑로스 {reason}: 수익률 {prft_rt:+.2f}% (익절 +{tpr}% / 손절 {slr}%)",
                )
                sell_result = fn_kt10001(host, order_cd, qty)
        except Exception as exc:
            _notify_stls(f"[ERR] 스탑로스 {reason} 매도 실패: {stk_nm}({order_cd}) — {exc}")
            continue

        if sell_result.get("return_code") not in (0, "0", None):
            _notify_stls(
                f"[ERR] 스탑로스 {reason} 매도 실패: {stk_nm}({order_cd}) — "
                f"{sell_result.get('return_msg', '알 수 없는 오류')}"
            )
            continue

        from trading.safety_guard import record_trade_result
        from utils.sell_cooldown import record_loss_sell, record_sell

        record_sell(order_cd)
        if prft_rt < 0:
            record_loss_sell(order_cd)
        record_trade_result(order_cd, loss=prft_rt < 0)
        _sold_stocks.add(code_key)
        ord_no = sell_result.get("ord_no", "-")
        threshold_text = f"+{format_rate(threshold)}" if reason == "익절" else format_rate(threshold)
        _notify_stls(
            "\n".join([
                "====================",
                f"[1] 스탑로스 {reason} (Stop Loss)",
                "====================",
                f"* 종목: {stk_nm} ({order_cd})",
                f"* 수익률: {format_rate(prft_rt)}% / 기준: {threshold_text}%",
                f"* 매도 수량: {qty:,}주 (주문번호 {ord_no})",
            ])
        )


def _run_monitor() -> None:
    global _running
    print("[stls] 스탑로스 모니터링 시작")
    try:
        while not stop_event.is_set():
            try:
                _check_and_execute()
            except Exception as exc:
                print(f"[stls] 감시 중 오류 (계속): {exc}", flush=True)
            if stop_event.wait(timeout=POLL_INTERVAL_SEC):
                break
    finally:
        _running = False
        print("[stls] 스탑로스 모니터링 종료")


def start_stoploss() -> str:
    global _running, _monitor_thread, _sold_stocks

    if _running:
        return "스탑로스 모니터링이 이미 실행 중입니다."

    from utils import session

    if not session.is_logged_in():
        return "로그인 후 start stls 명령을 사용해 주세요."

    _sold_stocks.clear()
    stop_event.clear()
    _running = True
    _monitor_thread = threading.Thread(target=_run_monitor, daemon=True)
    _monitor_thread.start()

    from utils.settings import format_rate, get_market_hours, get_stop_loss_rate, get_take_profit_rate

    start, end = get_market_hours()
    tpr = get_take_profit_rate()
    slr = get_stop_loss_rate()
    return (
        "스탑로스 모니터링을 시작했습니다.\n"
        f"장 시간: {start} ~ {end}\n"
        f"익절: +{format_rate(tpr)}% / 손절: {format_rate(slr)}%\n"
        f"감시 주기: {POLL_INTERVAL_SEC}초\n"
        "자동 청산(auto list) 감시 종목은 ATR 손절·익절·트레일링이 맡으므로 제외 (하한선 백업 역할)"
    )


def stop_stoploss() -> str:
    global _running

    if not _running:
        return "실행 중인 스탑로스 모니터링이 없습니다."

    stop_event.set()
    return "스탑로스 모니터링을 중지했습니다."


def is_running() -> bool:
    return _running
