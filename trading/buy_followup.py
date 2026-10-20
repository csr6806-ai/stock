"""매수 후 time 설정에 따른 미체결 취소 / 호가 상향 재주문."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from utils.account import get_api_account_number
from telegram.tel_send import send_message
from utils.krx_tick import krx_tick_size
from utils.settings import get_buy_time_settings


@dataclass
class BuyFollowupJob:
    host: str
    stk_cd: str
    stk_nm: str
    ord_no: str
    ord_qty: int
    ord_uv: int | None
    qty_before: int
    oso_keys_before: frozenset[str]
    strategy: str = "telegram"


def _norm_ord(no: str) -> str:
    return str(no).strip().zfill(7)[-7:]


def _norm_stk(raw: str) -> str:
    value = str(raw).strip()
    if len(value) >= 7 and value[0].isalpha():
        return value[1:7]
    if value.isdigit():
        return value.zfill(6)
    return value[-6:] if len(value) > 6 else value


def _parse_int(raw) -> int:
    try:
        return int(str(raw).replace(",", "").strip())
    except ValueError:
        return 0


def _parse_price(raw) -> int:
    try:
        return int(float(str(raw).replace(",", "").lstrip("+-").strip()))
    except ValueError:
        return 0


def _holding_qty(host: str, stk_cd: str) -> int:
    from api.kt00004 import fn_kt00004

    try:
        result = fn_kt00004(host, get_api_account_number())
    except Exception:
        return 0
    if result.get("return_code") not in (0, "0", None):
        return 0
    target = _norm_stk(stk_cd)
    for item in result.get("acnt_evlt_dtl", []) or []:
        if _norm_stk(str(item.get("stk_cd", ""))) != target:
            continue
        return _parse_int(item.get("rmnd_qty", "0"))
    return 0


def _fetch_oso(host: str) -> list[dict]:
    from api.ka10075 import fn_ka10075

    try:
        result = fn_ka10075(host)
    except Exception:
        return []
    if result.get("return_code") not in (0, "0", None):
        return []
    return [r for r in (result.get("oso") or []) if isinstance(r, dict)]


def _oso_keys(rows: list[dict]) -> frozenset[str]:
    keys: set[str] = set()
    for row in rows:
        no = _norm_ord(str(row.get("ord_no") or ""))
        stk = _norm_stk(str(row.get("stk_cd") or ""))
        if no and stk:
            keys.add(f"{no}:{stk}")
    return frozenset(keys)


def _find_oso_row(rows: list[dict], ord_no: str, stk_cd: str) -> dict | None:
    target_no = _norm_ord(ord_no)
    target_stk = _norm_stk(stk_cd)
    for row in rows:
        if _norm_ord(str(row.get("ord_no", ""))) != target_no:
            continue
        if _norm_stk(str(row.get("stk_cd", ""))) != target_stk:
            continue
        return row
    return None


def snapshot_before_buy(host: str, stk_cd: str) -> tuple[int, frozenset[str]]:
    return _holding_qty(host, stk_cd), _oso_keys(_fetch_oso(host))


def _is_still_pending(
    host: str,
    job: BuyFollowupJob,
) -> tuple[bool, int, dict | None]:
    """
    미체결 여부.

    Returns: (pending, remain_qty, oso_row)
    """
    oso = _fetch_oso(host)
    row = _find_oso_row(oso, job.ord_no, job.stk_cd)
    qty_now = _holding_qty(host, job.stk_cd)
    filled_by_qty = qty_now >= job.qty_before + job.ord_qty

    if row is None:
        if filled_by_qty or job.ord_no not in {k.split(":")[0] for k in _oso_keys(oso)}:
            return False, 0, None
        return False, 0, None

    remain = _parse_int(row.get("oso_qty", "0"))
    if remain <= 0:
        return False, 0, row
    return True, remain, row


def _notify(text: str) -> None:
    print(f"[time] {text}", flush=True)
    try:
        send_message(f"[time] {text}")
    except Exception as exc:
        print(f"[time] 텔레그램 전송 실패: {exc}", flush=True)


def _cancel(host: str, ord_no: str, stk_cd: str, row: dict | None) -> bool:
    from api.kt10000 import fn_kt10000_cancel_order

    dmst = "KRX"
    if row:
        stex = str(row.get("stex_tp") or "1")
        dmst = {"1": "KRX", "2": "NXT"}.get(stex, "KRX")
    try:
        result = fn_kt10000_cancel_order(
            host,
            ord_no,
            stk_cd,
            cncl_qty=0,
            dmst_stex_tp=dmst,
        )
    except Exception as exc:
        _notify(f"취소 실패 #{ord_no}: {exc}")
        return False
    if result.get("return_code") not in (0, "0", None):
        _notify(f"취소 실패 #{ord_no}: {result.get('return_msg')}")
        return False
    return True


def _place_limit(
    host: str,
    stk_cd: str,
    qty: int,
    price: int,
    *,
    strategy: str = "telegram",
) -> str | None:
    from trading.safety_guard import guarded_buy
    from trading.trade_log import register_order
    from utils.stock_blacklist import trade_block_reason
    from utils.trade_strategy import strategy_scope

    blocked = trade_block_reason(stk_cd)
    if blocked:
        _notify(blocked)
        return None

    try:
        with strategy_scope(strategy):
            register_order(stk_cd, "buy", strategy=strategy, qty=qty)
            result = guarded_buy(host, stk_cd, qty, price, source=f"{strategy}_followup", count_order=False)
    except Exception as exc:
        _notify(f"재주문 실패: {exc}")
        return None
    if result.get("return_code") not in (0, "0", None):
        _notify(f"재주문 실패: {result.get('return_msg')}")
        return None
    return _norm_ord(str(result.get("ord_no") or ""))


def _place_market(
    host: str,
    stk_cd: str,
    qty: int,
    *,
    strategy: str = "telegram",
) -> str | None:
    from trading.safety_guard import guarded_buy
    from trading.trade_log import register_order
    from utils.stock_blacklist import trade_block_reason
    from utils.trade_strategy import strategy_scope

    blocked = trade_block_reason(stk_cd)
    if blocked:
        _notify(blocked)
        return None

    try:
        with strategy_scope(strategy):
            register_order(stk_cd, "buy", strategy=strategy, qty=qty)
            result = guarded_buy(host, stk_cd, qty, None, source=f"{strategy}_followup", count_order=False)
    except Exception as exc:
        _notify(f"시장가 재주문 실패: {exc}")
        return None
    if result.get("return_code") not in (0, "0", None):
        _notify(f"시장가 재주문 실패: {result.get('return_msg')}")
        return None
    return _norm_ord(str(result.get("ord_no") or ""))


def _current_price(host: str, stk_cd: str) -> int:
    from api.ka10001 import fn_ka10001

    try:
        info = fn_ka10001(host, stk_cd)
    except Exception:
        return 0
    if info.get("return_code") not in (0, "0", None):
        return 0
    return _parse_price(info.get("cur_prc", ""))


def _lost_order(label: str, old_no: str) -> None:
    _notify(f"{label} 기존 주문 #{old_no} 취소 후 재주문 실패 — 남은 주문 없음, 필요하면 다시 매수해 주세요")


def _run_job(job: BuyFollowupJob) -> None:
    from utils.order_session import current_session

    sec, mode = get_buy_time_settings()
    if mode == "off" or sec <= 0:
        return

    label = f"{job.stk_nm}({job.stk_cd})"
    max_steps = 50
    steps = 0

    while steps < max_steps:
        time.sleep(sec)

        sec_now, mode_now = get_buy_time_settings()
        if mode_now == "off" or sec_now <= 0:
            return
        mode = mode_now
        sec = sec_now

        pending, remain, row = _is_still_pending(job.host, job)
        if not pending:
            _notify(f"{label} #{job.ord_no} 체결 완료로 판단")
            return

        session = current_session()
        if session is None:
            _notify(f"{label} #{job.ord_no} 장 종료 — 미체결 감시를 끝냅니다 (주문은 유지)")
            return
        if not session.continuous:
            # 동시호가·시간외 종가는 정해진 시각·가격에 일괄 체결 — 취소·재주문하면 순번만 잃는다
            continue
        steps += 1

        if mode == "cancel":
            if _cancel(job.host, job.ord_no, job.stk_cd, row):
                _notify(f"{label} #{job.ord_no} {sec}초 미체결 — 주문 취소")
            return

        if mode == "market":
            _cancel(job.host, job.ord_no, job.stk_cd, row)
            base = job.ord_uv
            if row is not None:
                pr = _parse_price(row.get("ord_pric", ""))
                if pr > 0:
                    base = pr
            if base is None or base <= 0:
                new_no = _place_market(
                    job.host, job.stk_cd, remain, strategy=job.strategy,
                )
                if not new_no:
                    _lost_order(label, job.ord_no)
                    return
                job.ord_no = new_no
                job.ord_uv = None
                job.ord_qty = remain
                _notify(f"{label} 시장가 재주문 #{new_no} ({remain}주)")
                continue

            cur = _current_price(job.host, job.stk_cd)
            next_price = base + krx_tick_size(base)
            if cur > 0 and next_price >= cur:
                new_no = _place_market(
                    job.host, job.stk_cd, remain, strategy=job.strategy,
                )
                if not new_no:
                    _lost_order(label, job.ord_no)
                    return
                job.ord_no = new_no
                job.ord_uv = None
                job.ord_qty = remain
                _notify(
                    f"{label} 호가 {base:,}원 → 시장가 재주문 #{new_no} ({remain}주)",
                )
                continue

            new_no = _place_limit(
                job.host,
                job.stk_cd,
                remain,
                next_price,
                strategy=job.strategy,
            )
            if not new_no:
                _lost_order(label, job.ord_no)
                return
            job.ord_no = new_no
            job.ord_uv = next_price
            job.ord_qty = remain
            _notify(
                f"{label} 호가 {base:,}→{next_price:,}원 재주문 #{new_no} ({remain}주)",
            )
            continue

    _notify(f"{label} 호가 상향 재시도 한도 초과")


def schedule_buy_followup(job: BuyFollowupJob) -> None:
    sec, mode = get_buy_time_settings()
    if mode == "off" or sec <= 0:
        return
    if not job.ord_no or job.ord_no == "-":
        return

    thread = threading.Thread(
        target=_run_job,
        args=(job,),
        name=f"buy-time-{job.ord_no}",
        daemon=True,
    )
    thread.start()

