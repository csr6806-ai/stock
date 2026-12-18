"""시장가/최유리 매도 미체결 감시 → 취소 후 체결 우선 재주문.

매수 buy_followup 과 달리 매도는 '청산'이 목적이라 재주문 횟수 한도로 중단하지 않는다.
체결·소멸 또는 장 종료까지 재추격한다.
거래정지·블랙리스트(예: 아시아나항공)는 주문 유지 없이 잔여 매도를 취소한다.
정규장에서 시장가(trde_tp=3)가 VI·얇은 호가·거래소 편중으로 남는 경우를 겨냥한다.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from telegram.tel_send import send_message
from utils.settings import get_sell_followup_settings

_tracked_lock = threading.Lock()
_tracked_ord: set[str] = set()
_OUTCOME_PATH = Path(__file__).resolve().parent.parent / "logs" / "review" / "sell_followup_outcomes.jsonl"


def record_sell_followup_outcome(
    *,
    status: str,
    code: str = "",
    name: str = "",
    action: str = "",
    qty: int = 0,
    steps: int = 0,
    detail: str = "",
) -> None:
    """매도 미체결 재주문 판정 append (사후 복기용)."""
    row = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "date": f"{datetime.now():%Y-%m-%d}",
        "side": "sell",
        "status": status,  # filled|reordered|reorder_failed|exhausted|session_end
        "action": str(action or status),
        "code": str(code or ""),
        "name": str(name or ""),
        "qty": int(qty or 0),
        "steps": int(steps or 0),
        "detail": str(detail or "")[:240],
    }
    try:
        _OUTCOME_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _OUTCOME_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"[sell_followup] outcome log: {exc}", flush=True)


def load_sell_followup_outcomes(*, days: int = 7, max_items: int = 300) -> list[dict]:
    if not _OUTCOME_PATH.is_file():
        return []
    since = (datetime.now() - timedelta(days=max(1, days))).strftime("%Y-%m-%d")
    out: list[dict] = []
    try:
        for line in _OUTCOME_PATH.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            if str(row.get("date") or "") < since:
                continue
            out.append(row)
    except OSError:
        return []
    return out[-max_items:]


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
    """체결 우선 재주문 — 실전 최유리(6)+SOR, 모의는 시장가(3) (RC4026)."""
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


def _chase_stop_reason(stk_cd: str) -> str | None:
    """거래정지·블랙리스트면 재주문을 멈추고 잔여 주문을 취소한다(주문 유지 없음)."""
    try:
        from utils.stock_blacklist import is_blacklisted, is_weight_excluded

        if is_blacklisted(stk_cd) or is_weight_excluded(stk_cd):
            return "거래정지·블랙리스트"
    except Exception:
        return None
    return None


def _cancel_open_sell(host: str, ord_no: str, stk_cd: str) -> bool:
    """미체결 매도 잔량 취소. 행을 조회해 거래소 구분까지 맞춘다."""
    rows = _fetch_oso(host)
    row = _find_row(rows, ord_no, stk_cd)
    if row is None:
        return True  # 이미 없음
    return _cancel(host, ord_no, stk_cd, row)


def _finish_halt_cancel(
    job: SellFollowupJob,
    *,
    label: str,
    key: str,
    steps: int,
    reason: str,
) -> None:
    """거래정지·블랙리스트 — 잔여 매도 주문 취소 후 감시 종료 (주문 유지하지 않음)."""
    cancelled = _cancel_open_sell(job.host, job.ord_no, job.stk_cd)
    detail = f"#{job.ord_no} {reason} — 주문 취소" if cancelled else f"#{job.ord_no} {reason} — 취소 실패"
    record_sell_followup_outcome(
        status="halt_cancel",
        code=job.stk_cd,
        name=job.stk_nm,
        action="HALT_CANCEL",
        qty=job.ord_qty,
        steps=steps,
        detail=detail,
    )
    if cancelled:
        _notify(f"{label} #{job.ord_no} {reason} — 미체결 매도 취소")
    else:
        _notify(f"{label} #{job.ord_no} {reason} — 미체결 취소 실패 · 수동 확인")
    with _tracked_lock:
        _tracked_ord.discard(key)


def _run_job(job: SellFollowupJob) -> None:
    """체결·소멸 또는 장 종료까지 재추격. max_steps 로 중단하지 않는다(한도 초과 없음).

    max_steps 는 알림·대기 간격만 조절하는 소프트 구간이다.
    거래정지·블랙리스트는 주문 유지 없이 잔여 매도를 취소한다.
    """
    from utils.order_session import current_session

    cfg = get_sell_followup_settings()
    if not cfg.get("enabled", True):
        return
    base_sec = float(cfg.get("timeout_sec", 5) or 5)
    soft_steps = int(cfg.get("max_steps", 8) or 8)  # 소프트: 알림/대기 스트레치
    label = f"{job.stk_nm or job.stk_cd}({job.stk_cd})"
    key = f"{_norm_ord(job.ord_no)}:{_norm_stk(job.stk_cd)}"

    # 시작 시점에 이미 거래정지면 재추격 없이 즉시 취소
    early = _chase_stop_reason(job.stk_cd)
    if early:
        _finish_halt_cancel(job, label=label, key=key, steps=0, reason=early)
        return

    steps = 0
    cancel_gap = float(cfg.get("cancel_gap_sec", 0.15) or 0.15)
    while True:
        # 첫 확인은 짧게, soft 구간 이후에는 대기 늘림(한도 중단 없음)
        wait = 2.0 if steps == 0 else base_sec
        if soft_steps > 0 and steps >= soft_steps:
            wait = max(wait, base_sec * 2.0)
        time.sleep(max(1.0, wait))
        cfg = get_sell_followup_settings()
        if not cfg.get("enabled", True):
            return
        base_sec = float(cfg.get("timeout_sec", 5) or 5)
        soft_steps = int(cfg.get("max_steps", 8) or 8)
        cancel_gap = float(cfg.get("cancel_gap_sec", 0.15) or 0.15)

        stop = _chase_stop_reason(job.stk_cd)
        if stop:
            _finish_halt_cancel(job, label=label, key=key, steps=steps, reason=stop)
            return

        session = current_session()
        if session is None:
            # 거래정지·블랙리스트는 장종료에도 주문 유지하지 않고 취소
            halt = _chase_stop_reason(job.stk_cd)
            if halt:
                _finish_halt_cancel(job, label=label, key=key, steps=steps, reason=halt)
                return
            record_sell_followup_outcome(
                status="session_end",
                code=job.stk_cd,
                name=job.stk_nm,
                action="SESSION_END",
                qty=job.ord_qty,
                steps=steps,
                detail=f"#{job.ord_no} 장종료 감시종료",
            )
            _notify(f"{label} #{job.ord_no} 장 종료 — 미체결 매도 감시 종료 (주문 유지)")
            with _tracked_lock:
                _tracked_ord.discard(key)
            return
        if not session.continuous:
            continue

        rows = _fetch_oso(job.host)
        row = _find_row(rows, job.ord_no, job.stk_cd)
        if row is None:
            record_sell_followup_outcome(
                status="filled",
                code=job.stk_cd,
                name=job.stk_nm,
                action="FILLED",
                qty=job.ord_qty,
                steps=steps,
                detail=f"#{job.ord_no} 체결·소멸",
            )
            _notify(f"{label} #{job.ord_no} 체결(또는 소멸)로 판단 — 감시 종료")
            with _tracked_lock:
                _tracked_ord.discard(key)
            return

        remain = _parse_int(row.get("oso_qty", "0"))
        if remain <= 0:
            record_sell_followup_outcome(
                status="filled",
                code=job.stk_cd,
                name=job.stk_nm,
                action="FILLED",
                qty=job.ord_qty,
                steps=steps,
                detail=f"#{job.ord_no} 잔량 0",
            )
            with _tracked_lock:
                _tracked_ord.discard(key)
            return

        steps += 1
        if not _cancel(job.host, job.ord_no, job.stk_cd, row):
            continue
        time.sleep(max(0.05, cancel_gap))
        new_no = _place_aggressive_sell(job.host, job.stk_cd, remain, strategy=job.strategy)
        if not new_no:
            record_sell_followup_outcome(
                status="reorder_failed",
                code=job.stk_cd,
                name=job.stk_nm,
                action="REORDER_FAILED",
                qty=remain,
                steps=steps,
                detail=f"#{job.ord_no} 재주문 실패",
            )
            _notify(f"{label} 미체결 {remain}주 재주문 실패 — 수동 확인 필요")
            with _tracked_lock:
                _tracked_ord.discard(key)
            return
        record_sell_followup_outcome(
            status="reordered",
            code=job.stk_cd,
            name=job.stk_nm,
            action="REORDER",
            qty=remain,
            steps=steps,
            detail=f"#{job.ord_no}→#{new_no} 체결우선 재주문",
        )
        # soft 구간 이후에는 알림 빈도 축소 (매 soft_steps 번째만)
        notify = soft_steps <= 0 or steps <= soft_steps or (steps % soft_steps == 0)
        if notify:
            _notify(
                f"{label} {base_sec:.0f}초 미체결 → 취소 후 체결우선 재주문 "
                f"#{new_no} ({remain}주, {steps}회)"
            )
        job.ord_no = new_no
        job.ord_qty = remain
        key = f"{new_no}:{_norm_stk(job.stk_cd)}"
        with _tracked_lock:
            _tracked_ord.add(key)


def schedule_sell_followup(job: SellFollowupJob) -> None:
    """시장가 매도 접수 직후 호출. 설정 off 이거나 주문번호 없으면 무시.

    거래정지·블랙리스트면 재추격 스레드를 띄우지 않고 즉시 취소한다.
    """
    cfg = get_sell_followup_settings()
    if not cfg.get("enabled", True):
        return
    if not job.ord_no or job.ord_no in ("-", "0"):
        return
    key = f"{_norm_ord(job.ord_no)}:{_norm_stk(job.stk_cd)}"
    halt = _chase_stop_reason(job.stk_cd)
    if halt:
        label = f"{job.stk_nm or job.stk_cd}({job.stk_cd})"
        _finish_halt_cancel(job, label=label, key=key, steps=0, reason=halt)
        return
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
        schedule_sell_followup(
            SellFollowupJob(
                host=host,
                stk_cd=stk_cd,
                stk_nm=str(row.get("stk_nm") or ""),
                ord_no=ord_no,
                ord_qty=remain,
                strategy="sell_reconcile",
            )
        )
        started += 1
    return started
