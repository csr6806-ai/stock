"""트레일링 스탑 — 보유 종목 실시간 시세(공용 WS) 감시 후 전량 매도.

발동·하락폭은 exit_policy 동적 값 (ATR 조회 실패 시 settings trailing_stop 고정값):
  발동 = 수익률 ≥ max(ATR% × 1.5, 3%) · 하락폭 = clamp(k × ATR%, 2%, 6%), 고점 수익이 클수록 k 축소
  고점 대비 하락폭 이상이 confirm_sec(60초) 이어질 때만 매도 (단일 틱 휩쏘 무시), 09:10 전에는 유예
  발동 후 enforce_breakeven=True 이면 본절선(breakeven_pct) 미만 손실 전환을 차단
  매도 실패 시 감시 포지션을 복구하고 sell_retry_backoff_sec 후 재시도
auto_stop(자동 청산) 감시 종목은 그쪽이 트레일링까지 맡으므로 제외한다.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from utils.account import get_api_account_number
from realtime.dostk_ws_engine import get_engine
from telegram.tel_send import send_message
from utils.formatters import normalize_stk_cd
from utils.market_hours import is_market_open
from utils.settings import format_rate, get_market_hours, get_trailing_stop, get_trailing_stop_settings

stop_event = threading.Event()
_armed = False
_supervisor_thread: threading.Thread | None = None
_state_lock = threading.Lock()
_WAIT_SEC = 30


@dataclass
class _Position:
    stk_cd: str
    stk_nm: str
    qty: int
    avg_prc: float
    high_water: float = 0.0
    trailing_armed: bool = False
    atr_pct: float = 0.0  # 0 = ATR 미확인 (settings 고정값 사용)
    breach_at: float = 0.0
    retry_after: float = 0.0  # 매도 실패 백오프 해제 시각
    in_flight: bool = False  # 매도 주문 진행 중 (성공 확정 전)


_positions: dict[str, _Position] = {}
_sold: set[str] = set()
_codes_cache: list[str] = []
_last_holdings_reload: float = 0.0
_HOLDINGS_RELOAD_SEC = 60.0


def _parse_int(raw) -> int | None:
    try:
        return int(str(raw).replace(",", "").strip())
    except ValueError:
        return None


def _parse_price(raw) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        return abs(float(str(raw).replace(",", "").strip()))
    except ValueError:
        return None


def _reload_holdings() -> None:
    from api.kt00004 import fn_kt00004
    from utils import session

    global _positions, _codes_cache

    host = session.get_host_url()
    if not host:
        _positions = {}
        _codes_cache = []
        return

    try:
        result = fn_kt00004(host, get_api_account_number())
    except Exception as exc:
        print(f"[trst] 보유 조회 오류: {exc}", flush=True)
        return

    if result.get("return_code") not in (0, "0", None):
        print(f"[trst] 보유 조회 실패: {result.get('return_msg')}", flush=True)
        return

    new_positions: dict[str, _Position] = {}
    codes: list[str] = []
    from trading import exit_policy
    from trading.auto_stop import registered_codes
    from utils.stock_blacklist import is_blacklisted

    managed = registered_codes()
    for item in result.get("acnt_evlt_dtl", []) or []:
        stk_cd = normalize_stk_cd(str(item.get("stk_cd", "")))
        if not stk_cd or stk_cd in _sold or is_blacklisted(stk_cd) or stk_cd in managed:
            continue
        qty = _parse_int(item.get("rmnd_qty", "0"))
        if qty is None or qty <= 0:
            continue
        avg = _parse_price(item.get("buy_uv") or item.get("avg_prc"))
        if avg is None or avg <= 0:
            continue
        stk_nm = (item.get("stk_nm") or "").strip()
        prev = _positions.get(stk_cd)
        pos = _Position(
            stk_cd=stk_cd,
            stk_nm=stk_nm,
            qty=qty,
            avg_prc=avg,
            high_water=prev.high_water if prev else avg,
            trailing_armed=prev.trailing_armed if prev else False,
            atr_pct=prev.atr_pct if prev else (exit_policy.load_atr_pct(host, stk_cd) or 0.0),
            breach_at=prev.breach_at if prev else 0.0,
            retry_after=prev.retry_after if prev else 0.0,
            in_flight=prev.in_flight if prev else False,
        )
        new_positions[stk_cd] = pos
        codes.append(stk_cd)

    with _state_lock:
        _positions = new_positions
        _codes_cache = codes


def _get_watch_codes() -> list[str]:
    global _last_holdings_reload
    now = time.monotonic()
    if now - _last_holdings_reload >= _HOLDINGS_RELOAD_SEC:
        _reload_holdings()
        _last_holdings_reload = now
    with _state_lock:
        return list(_codes_cache)


def _profit_pct(avg: float, price: float) -> float:
    if avg <= 0:
        return 0.0
    return (price - avg) / avg * 100.0


def _restore_after_sell_fail(stk_cd: str, backoff_sec: float) -> None:
    """매도 실패 시 감시 포지션 유지·백오프. _sold 에는 넣지 않음."""
    with _state_lock:
        pos = _positions.get(stk_cd)
        if pos is None:
            return
        pos.in_flight = False
        pos.breach_at = 0.0
        pos.retry_after = time.time() + max(0.0, float(backoff_sec))


def _finalize_sold(stk_cd: str) -> None:
    with _state_lock:
        _sold.add(stk_cd)
        _positions.pop(stk_cd, None)
        if stk_cd in _codes_cache:
            _codes_cache.remove(stk_cd)


def _on_quote(stk_cd: str, price: float) -> None:
    from utils.stock_blacklist import is_blacklisted

    if not _armed or stop_event.is_set():
        return
    if is_blacklisted(stk_cd):
        return

    from trading import exit_policy

    tr_cfg = get_trailing_stop_settings()
    fixed_drawdown = float(tr_cfg["drawdown_pct"])
    fixed_min_profit = float(tr_cfg["min_profit_pct"])

    sell_args: tuple | None = None
    with _state_lock:
        pos = _positions.get(stk_cd)
        if pos is None or stk_cd in _sold:
            return
        now = time.time()
        if pos.in_flight:
            return
        if pos.retry_after and now < pos.retry_after:
            return

        profit = _profit_pct(pos.avg_prc, price)
        if not pos.trailing_armed:
            arm_pct = exit_policy.tp1_pct(pos.atr_pct) if pos.atr_pct else fixed_min_profit
            if profit >= arm_pct:
                pos.trailing_armed = True
                pos.high_water = max(pos.high_water, price)
                print(
                    f"[trst] 발동 {pos.stk_nm}({stk_cd}) "
                    f"수익 {profit:.2f}% >= {arm_pct:.2f}%",
                    flush=True,
                )
            return

        pos.high_water = max(pos.high_water, price)
        if pos.high_water <= 0:
            return
        peak = _profit_pct(pos.avg_prc, pos.high_water)
        drawdown_pct = (
            exit_policy.trail_gap_pct(peak, pos.atr_pct) if pos.atr_pct else fixed_drawdown
        )
        floor_cfg = {
            "enforce_breakeven": bool(tr_cfg.get("enforce_breakeven", True)),
        }
        floor_price = exit_policy.effective_trail_floor(
            pos.high_water, pos.avg_prc, pos.atr_pct, drawdown_pct, floor_cfg
        )
        drop_from_high = (pos.high_water - price) / pos.high_water * 100.0
        if exit_policy.in_open_guard() or price > floor_price:
            pos.breach_at = 0.0
            return
        if not pos.breach_at:
            pos.breach_at = now
            return
        if now - pos.breach_at < exit_policy.confirm_sec():
            return

        be_price = float(exit_policy.breakeven(int(round(pos.avg_prc))))
        trail_only = pos.high_water * (1.0 - drawdown_pct / 100.0)
        reason = "breakeven" if (
            bool(tr_cfg.get("enforce_breakeven", True)) and floor_price >= be_price - 1e-9
            and trail_only < be_price - 1e-9
        ) else "trail"

        qty = pos.qty
        stk_nm = pos.stk_nm
        high = pos.high_water
        avg = pos.avg_prc
        profit_at_sell = profit
        pos.in_flight = True
        sell_args = (
            stk_cd,
            stk_nm,
            qty,
            price,
            profit_at_sell,
            high,
            avg,
            drop_from_high,
            drawdown_pct,
            floor_price,
            reason,
            float(tr_cfg.get("sell_retry_backoff_sec", 10)),
        )

    if sell_args is None:
        return
    print(
        f"[trst] 매도 신호 {sell_args[1]}({sell_args[0]}) "
        f"고점 {sell_args[5]:.0f} -> {sell_args[3]:.0f} "
        f"(-{format_rate(sell_args[7])}%) floor={sell_args[9]:.0f} reason={sell_args[10]}",
        flush=True,
    )
    _execute_sell(*sell_args)


def _execute_sell(
    stk_cd: str,
    stk_nm: str,
    qty: int,
    price: float,
    profit: float,
    high: float,
    avg: float,
    drop_from_high: float,
    drawdown_pct: float,
    floor_price: float,
    reason: str,
    backoff_sec: float,
) -> bool:
    from api.kt10001 import fn_kt10001
    from utils import session

    host = session.get_host_url()
    if not host:
        send_message(f"[ERR] 트레일링 매도 실패: {stk_nm}({stk_cd}) — 로그인 필요")
        _restore_after_sell_fail(stk_cd, backoff_sec)
        return False

    try:
        from utils.stock_lookup import is_trading_halted

        if is_trading_halted(stk_cd, host=host):
            send_message(
                f"[trst] {stk_nm}({stk_cd}) 거래정지 — 트레일링 매도 보류 "
                f"(정지 해제 후 감시 재개)"
            )
            _restore_after_sell_fail(stk_cd, backoff_sec)
            return False
    except Exception as exc:
        print(f"[trst] 거래정지 확인 실패: {exc}", flush=True)

    from trading.trade_log import register_order
    from utils.trade_strategy import strategy_scope

    peak_pct = _profit_pct(avg, high)
    exit_pct = _profit_pct(avg, price)
    if reason == "breakeven":
        reason_text = (
            f"본절 하한 보호 발동 (고점 {peak_pct:+.2f}% -> 청산가 기준 {exit_pct:+.2f}%)"
        )
    else:
        reason_text = (
            f"고점 대비 하락 트레일 (고점 {peak_pct:+.2f}% -> "
            f"청산 {exit_pct:+.2f}% · 고점대비 -{drop_from_high:.2f}% / 기준 {drawdown_pct:.2f}%)"
        )

    try:
        with strategy_scope("trst"):
            register_order(
                stk_cd,
                "sell",
                strategy="trst",
                qty=qty,
                stk_nm=stk_nm,
                reason=f"트레일링 스탑: {reason_text}",
            )
            result = fn_kt10001(host, stk_cd, qty)
    except Exception as exc:
        send_message(f"[ERR] 트레일링 매도 실패: {stk_nm}({stk_cd}) — {exc}")
        _restore_after_sell_fail(stk_cd, backoff_sec)
        return False

    if result.get("return_code") not in (0, "0", None):
        send_message(
            f"[ERR] 트레일링 매도 실패: {stk_nm}({stk_cd}) — "
            f"{result.get('return_msg', '알 수 없는 오류')}"
        )
        _restore_after_sell_fail(stk_cd, backoff_sec)
        return False

    try:
        from trading.sell_followup import SellFollowupJob, schedule_sell_followup

        schedule_sell_followup(
            SellFollowupJob(
                host=host,
                stk_cd=stk_cd,
                stk_nm=stk_nm,
                ord_no=str(result.get("ord_no") or ""),
                ord_qty=qty,
                strategy="trst",
            )
        )
    except Exception as exc:
        print(f"[trst] sell_followup 등록 실패: {exc}", flush=True)

    _finalize_sold(stk_cd)
    try:
        from trading.auto_stop import remove_stop

        remove_stop(stk_cd)
    except Exception as exc:
        print(f"[trst] auto_stop.remove_stop 동기화 실패: {exc}", flush=True)

    ord_no = result.get("ord_no", "-")
    send_message(
        "\n".join(
            [
                "====================",
                "[1] 트레일링 스탑 청산 및 보호 결과",
                f"* 종목: {stk_nm} ({stk_cd})",
                f"* 청산 사유: {reason_text}",
                f"* 체결 수량: {qty:,}주 (시장가) / 주문번호: {ord_no}",
                "> 요약: 수익권 종목 손실 전환 차단 및 감시 큐 동기화 완료",
                "====================",
            ]
        )
    )
    from trading.safety_guard import record_trade_result
    from utils.sell_cooldown import record_loss_sell, record_sell

    from utils.trade_costs import net_return_pct

    record_sell(stk_cd)
    is_loss = net_return_pct(avg, price) < 0
    if is_loss:
        record_loss_sell(stk_cd)
    record_trade_result(stk_cd, loss=is_loss)
    print(f"[trst] 매도 접수 {stk_nm}({stk_cd}) {qty}주", flush=True)
    return True


def _should_continue_session() -> bool:
    return _armed and not stop_event.is_set() and is_market_open()


def _run_ws_session() -> None:
    _reload_holdings()
    if not _get_watch_codes():
        print("[trst] 보유 종목 없음 — 시세 구독 대기", flush=True)

    get_engine().start_trailing_quotes(
        stop_event,
        get_codes=_get_watch_codes,
        on_quote=_on_quote,
        should_continue=_should_continue_session,
        log_inbound=True,
    )


def _wait_while_paused() -> None:
    start_str, end_str = get_market_hours()
    print(
        f"[trst] 장 외 시간 — 일시 정지 (mkhr {start_str}~{end_str})",
        flush=True,
    )
    while _armed and not stop_event.is_set() and not is_market_open():
        if stop_event.wait(timeout=_WAIT_SEC):
            break
    if _armed and not stop_event.is_set() and is_market_open():
        print("[trst] 장 시작 — trst 재개", flush=True)


def _supervisor_loop() -> None:
    global _sold
    _sold = set()
    try:
        while _armed and not stop_event.is_set():
            if not is_market_open():
                _wait_while_paused()
                if not _armed or stop_event.is_set():
                    break
                continue

            _run_ws_session()

            if stop_event.is_set() or not _armed:
                break
            if not is_market_open():
                continue
    finally:
        pass


def start_trailing_stop() -> str:
    global _supervisor_thread, _armed

    if _armed:
        return "트레일링 스탑 감시가 이미 실행 중입니다. 중지: stop trst"

    from utils import session

    if not session.get_token() or not session.get_host_url():
        return "로그인이 필요합니다."

    tr_cfg = get_trailing_stop_settings()
    drawdown_pct = tr_cfg["drawdown_pct"]
    min_profit_pct = tr_cfg["min_profit_pct"]
    start_str, end_str = get_market_hours()

    stop_event.clear()
    _armed = True
    _supervisor_thread = threading.Thread(
        target=_supervisor_loop,
        name="trst-supervisor",
        daemon=True,
    )
    _supervisor_thread.start()

    market_note = (
        "장 시간 내 실시간 감시 중"
        if is_market_open()
        else f"장 외 — {start_str}부터 자동 재개"
    )
    be_note = "본절 보호 ON" if tr_cfg.get("enforce_breakeven", True) else "본절 보호 OFF"
    print(
        f"[trst] armed — 하락 {format_rate(drawdown_pct)}% / "
        f"최소 수익 +{format_rate(min_profit_pct)}% · {be_note}, {market_note}",
        flush=True,
    )

    return (
        "트레일링 스탑 감시를 시작했습니다.\n"
        "발동: 수익률 ≥ max(ATR%×1.5, 3%) · 하락폭: 고점 대비 clamp(k×ATR%, 2%, 6%) "
        "(고점 수익 10%↑ k=1.0 · 20%↑ k=0.8, 기본 1.2)\n"
        f"60초 연속 이탈 시에만 전량 시장가 매도 · 09:10 전 유예 · {be_note}\n"
        f"ATR 미확인 종목: 고점 대비 {format_rate(drawdown_pct)}% · 최소 수익 +{format_rate(min_profit_pct)}%\n"
        f"장 시간(mkhr): {start_str}~{end_str} (장외 일시 정지)\n"
        "자동 청산(auto list) 감시 종목은 제외 · WebSocket 0B 시세\n"
        "종료: stop trst"
    )


def stop_trailing_stop() -> str:
    global _supervisor_thread, _armed, _positions, _codes_cache

    if not _armed:
        return "실행 중인 트레일링 스탑 감시가 없습니다."

    _armed = False
    stop_event.set()

    if _supervisor_thread and _supervisor_thread.is_alive():
        _supervisor_thread.join(timeout=15)

    _supervisor_thread = None
    _positions = {}
    _codes_cache = []
    print("[trst] 완전 종료", flush=True)
    return "트레일링 스탑 감시를 중지했습니다."


def is_running() -> bool:
    return _armed
