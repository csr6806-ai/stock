"""시장가/최유리 매도 미체결 감시 → 취소 후 체결 우선 재주문.

매수 buy_followup 과 달리 매도는 '청산'이 목적이라 추격 상한보다 체결을 우선한다.
정규장에서 시장가(trde_tp=3)가 VI·얇은 호가·거래소 편중으로 남는 경우를 겨냥한다.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from telegram.tel_send import send_message
from utils.settings import get_sell_followup_settings

_tracked_lock = threading.Lock()
_tracked_ord: set[str] = set()


@dataclass
class SellFollowupJob:
    host: str
    stk_cd: str
    stk_nm: str = ""
    ord_no: str = ""
    ord_qty: int = 0
    strategy: str = "auto_sell"


def _parse_int(raw: object) -> int:
    try:
        return abs(int(float(str(raw or "0").replace(",", ""))))
    except (TypeError, ValueError):
        return 0


def _norm_ord(raw: str) -> str:
    return str(raw or "").strip().lstrip("0") or "0"


def _norm_stk(raw: str) -> str:
    return str(raw or "").strip().upper()


def _notify(text: str) -> None:
    print(f"[sell_followup] {text}", flush=True)
    try:
        send_message(f"[sell_followup] {text}")
    except Exception as exc:
        print(f"[sell_followup] TG 실패: {exc}", flush=True)


def _fetch_oso(host: str) -> list[dict]:
    from api.ka10075 import fn_ka10075

    try:
        result = fn_ka10075(host, trde_tp="1")  # 매도만
    except Exception as exc:
        print(f"[sell_followup] 미체결 조회 실패: {exc}", flush=True)
        return []
    if result.get("return_code") not in (0, "0", None):
        return []
    return [r for r in (result.get("oso") or []) if isinstance(r, dict)]


def _find_row(rows: list[dict], ord_no: str, stk_cd: str) -> dict | None:
    target_no, target_stk = _norm_ord(ord_no), _norm_stk(stk_cd)
    for row in rows:
        if _norm_ord(str(row.get("ord_no", ""))) != target_no:
            continue
        if _norm_stk(str(row.get("stk_cd", ""))) != target_stk:
            continue
        return row
    return None


def _is_sell_side(row: dict) -> bool:
    name = str(row.get("io_tp_nm") or row.get("trde_tp") or "")
    return "매도" in name or "sell" in name.lower()


def _cancel(host: str, ord_no: str, stk_cd: str, row: dict | None) -> bool:
    from api.kt10000 import fn_kt10000_cancel_order

    dmst = "KRX"
    if row:
        stex = str(row.get("stex_tp") or "1")
        dmst = {"1": "KRX", "2": "NXT", "3": "SOR"}.get(stex, "KRX")
        # 일부 응답은 KRX/NXT 문자열
        raw = str(row.get("dmst_stex_tp") or "").upper()
        if raw in ("KRX", "NXT", "SOR"):
            dmst = raw
    try:
        result = fn_kt10000_cancel_order(host, ord_no, stk_cd, cncl_qty=0, dmst_stex_tp=dmst)
    except Exception as exc:
        _notify(f"취소 실패 #{ord_no}: {exc}")
        return False
    if result.get("return_code") not in (0, "0", None):
        _notify(f"취소 실패 #{ord_no}: {result.get('return_msg')}")
        return False
    return True


def _place_aggressive_sell(host: str, stk_cd: str, qty: int, *, strategy: str) -> str | None:
    """체결 우선 재주문 — 최유리지정가(6) + 실전 SOR."""
    from api.kt10001 import fn_kt10001
    from trading.trade_log import register_order
    from utils.trade_strategy import strategy_scope

    try:
        with strategy_scope(strategy):
            register_order(stk_cd, "sell", strategy=f"{strategy}_followup", qty=qty)
            result = fn_kt10001(host, stk_cd, qty, fill_priority=True)
    except Exception as exc:
        _notify(f"재주문 실패: {exc}")
        return None
    if result.get("return_code") not in (0, "0", None):
        _notify(f"재주문 실패: {result.get('return_msg')}")
        return None
    return _norm_ord(str(result.get("ord_no") or ""))


def _halted(host: str, stk_cd: str) -> bool:
    try:
        from utils.stock_lookup import is_trading_halted

        return bool(is_trading_halted(stk_cd, host=host))
    except Exception:
        return False


def _stop_on_halt(job: SellFollowupJob, *, key: str, row: dict | None = None) -> bool:
    """거래정지면 미체결 매도 주문 취소 후 재주문하지 않는다. 처리했으면 True."""
    if not _halted(job.host, job.stk_cd):
        return False
    label = f"{job.stk_nm or job.stk_cd}({job.stk_cd})"
    if row is None:
        row = _find_row(_fetch_oso(job.host), job.ord_no, job.stk_cd)
    if row is not None:
        _cancel(job.host, job.ord_no, job.stk_cd, row)
    _notify(
        f"{label} #{job.ord_no} 거래정지 — 미체결 매도 취소·재주문 중단 "
        f"(정지 해제 후 수동/다음 진단에서 재시도)"
    )
    with _tracked_lock:
        _tracked_ord.discard(key)
    return True


def _run_job(job: SellFollowupJob) -> None:
    from utils.order_session import current_session

    cfg = get_sell_followup_settings()
    if not cfg.get("enabled", True):
        return
    sec = float(cfg.get("timeout_sec", 20) or 20)
    max_steps = int(cfg.get("max_steps", 5) or 5)
    label = f"{job.stk_nm or job.stk_cd}({job.stk_cd})"
    key = f"{_norm_ord(job.ord_no)}:{_norm_stk(job.stk_cd)}"

    if _stop_on_halt(job, key=key):
        return

    steps = 0
    while steps < max_steps:
        time.sleep(max(1.0, sec))
        cfg = get_sell_followup_settings()
        if not cfg.get("enabled", True):
            return
        sec = float(cfg.get("timeout_sec", 20) or 20)

        session = current_session()
        if session is None:
            _notify(f"{label} #{job.ord_no} 장 종료 — 미체결 매도 감시 종료 (주문 유지)")
            return
        if not session.continuous:
            continue

        rows = _fetch_oso(job.host)
        row = _find_row(rows, job.ord_no, job.stk_cd)
        if row is None:
            _notify(f"{label} #{job.ord_no} 체결(또는 소멸)로 판단 — 감시 종료")
            with _tracked_lock:
                _tracked_ord.discard(key)
            return

        remain = _parse_int(row.get("oso_qty", "0"))
        if remain <= 0:
            with _tracked_lock:
                _tracked_ord.discard(key)
            return

        if _stop_on_halt(job, key=key, row=row):
            return

        steps += 1
        if not _cancel(job.host, job.ord_no, job.stk_cd, row):
            continue
        time.sleep(0.4)
        if _halted(job.host, job.stk_cd):
            _notify(f"{label} 거래정지 확인 — 재주문 생략")
            with _tracked_lock:
                _tracked_ord.discard(key)
            return
        new_no = _place_aggressive_sell(job.host, job.stk_cd, remain, strategy=job.strategy)
        if not new_no:
            _notify(f"{label} 미체결 {remain}주 재주문 실패 — 수동 확인 필요")
            with _tracked_lock:
                _tracked_ord.discard(key)
            return
        _notify(
            f"{label} {sec:.0f}초 미체결 → 취소 후 최유리·SOR 재주문 #{new_no} ({remain}주, {steps}/{max_steps})"
        )
        job.ord_no = new_no
        job.ord_qty = remain
        key = f"{new_no}:{_norm_stk(job.stk_cd)}"
        with _tracked_lock:
            _tracked_ord.add(key)

    _notify(f"{label} 미체결 재주문 한도({max_steps}) 초과 — 남은 주문 #{job.ord_no} 확인")


def schedule_sell_followup(job: SellFollowupJob) -> None:
    """시장가 매도 접수 직후 호출. 설정 off 이거나 주문번호 없으면 무시."""
    cfg = get_sell_followup_settings()
    if not cfg.get("enabled", True):
        return
    if not job.ord_no or job.ord_no in ("-", "0"):
        return
    key = f"{_norm_ord(job.ord_no)}:{_norm_stk(job.stk_cd)}"
    with _tracked_lock:
        if key in _tracked_ord:
            return
        _tracked_ord.add(key)
    threading.Thread(
        target=_run_job,
        args=(job,),
        name=f"sell-followup-{job.ord_no}",
        daemon=True,
    ).start()


def reconcile_unfilled_sells(host: str) -> int:
    """이미 쌓인 매도 미체결을 추적에 올려 체결 우선 재주문을 시작. 시작한 job 수 반환."""
    cfg = get_sell_followup_settings()
    if not cfg.get("enabled", True) or not host:
        return 0
    min_age = float(cfg.get("reconcile_min_age_sec", 30) or 30)
    started = 0
    now = time.time()
    for row in _fetch_oso(host):
        if not _is_sell_side(row):
            continue
        remain = _parse_int(row.get("oso_qty", "0"))
        if remain <= 0:
            continue
        ord_no = _norm_ord(str(row.get("ord_no") or ""))
        stk_cd = _norm_stk(str(row.get("stk_cd") or ""))
        if not ord_no or not stk_cd:
            continue
        # tm: HHMMSS — 오늘 주문 시각으로 대략 나이 추정
        tm = str(row.get("tm") or "").strip()
        age_ok = True
        if len(tm) >= 6 and tm[:6].isdigit() and min_age > 0:
            try:
                from datetime import datetime

                hh, mm, ss = int(tm[0:2]), int(tm[2:4]), int(tm[4:6])
                placed = datetime.now().replace(hour=hh, minute=mm, second=ss, microsecond=0)
                age_ok = (now - placed.timestamp()) >= min_age
            except Exception:
                age_ok = True
        if not age_ok:
            continue
        key = f"{ord_no}:{stk_cd}"
        with _tracked_lock:
            if key in _tracked_ord:
                continue
        # 거래정지 미체결은 재주문 큐에 넣지 않고 취소만
        job = SellFollowupJob(
            host=host,
            stk_cd=stk_cd,
            stk_nm=str(row.get("stk_nm") or ""),
            ord_no=ord_no,
            ord_qty=remain,
            strategy="sell_reconcile",
        )
        if _halted(host, stk_cd):
            with _tracked_lock:
                _tracked_ord.add(key)
            _stop_on_halt(job, key=key, row=row)
            started += 1
            continue
        schedule_sell_followup(job)
        started += 1
    return started
