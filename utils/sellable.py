"""매도 가능 수량 — 미체결 매도 해제 + kt00018 매매가능수량.

보유수량(rmnd_qty)으로 전량 매도하면 미체결 매도에 묶인 수량 때문에
모의/실전 모두 800033(매도가능수량 부족)이 난다.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from utils.formatters import abs_int, normalize_stk_cd


@dataclass(frozen=True)
class SellableHolding:
    code: str
    name: str
    held: int
    tradeable: int


def _return_ok(code) -> bool:
    return code in (0, "0", None)


def _resolve_orig_ord_no(item: dict) -> str:
    orig = str(item.get("orig_ord_no") or "").strip()
    ord_no = str(item.get("ord_no") or "").strip()
    if orig and orig not in ("0", "0000000", "00000000000000000000"):
        return orig.zfill(7)[-7:]
    return ord_no.zfill(7)[-7:]


def _stex_to_dmst(stex_tp: str) -> str:
    return {"1": "KRX", "2": "NXT", "0": "KRX"}.get(str(stex_tp).strip(), "KRX")


def cancel_pending_sells(host: str, stk_cd: str | None = None) -> tuple[int, int]:
    """해당(또는 전체) 종목 매도 미체결 취소. (성공 건수, 대상 건수)."""
    from api.ka10075 import fn_ka10075
    from api.kt10000 import fn_kt10000_cancel_order

    code = normalize_stk_cd(stk_cd) if stk_cd else ""
    try:
        if code:
            pending = fn_ka10075(host, all_stk_tp="1", trde_tp="1", stk_cd=code)
        else:
            pending = fn_ka10075(host, trde_tp="1")
    except Exception as exc:
        print(f"[sellable] 매도 미체결 조회 실패: {exc}", flush=True)
        return 0, 0

    if not _return_ok(pending.get("return_code")):
        print(f"[sellable] 매도 미체결 조회 거부: {pending.get('return_msg')}", flush=True)
        return 0, 0

    seen: set[str] = set()
    targets: list[dict] = []
    for item in pending.get("oso") or []:
        if not isinstance(item, dict):
            continue
        row_cd = normalize_stk_cd(str(item.get("stk_cd") or ""))
        if code and row_cd != code:
            continue
        orig = _resolve_orig_ord_no(item)
        if not orig or not row_cd:
            continue
        key = f"{orig}:{row_cd}"
        if key in seen:
            continue
        seen.add(key)
        targets.append(item)

    ok = 0
    for item in targets:
        orig = _resolve_orig_ord_no(item)
        row_cd = normalize_stk_cd(str(item.get("stk_cd") or ""))
        dmst = _stex_to_dmst(str(item.get("stex_tp") or "1"))
        try:
            result = fn_kt10000_cancel_order(
                host, orig, row_cd, cncl_qty=0, dmst_stex_tp=dmst
            )
        except Exception as exc:
            print(f"[sellable] 취소 실패 #{orig} {row_cd}: {exc}", flush=True)
            continue
        if _return_ok(result.get("return_code")):
            ok += 1
        else:
            print(
                f"[sellable] 취소 거부 #{orig} {row_cd}: {result.get('return_msg')}",
                flush=True,
            )
    if ok:
        time.sleep(0.25)
    return ok, len(targets)


def fetch_sellable_holdings(host: str) -> list[SellableHolding]:
    """kt00018 기준 보유·매매가능. 종목코드별 합산."""
    from api.kt00018 import fn_kt00018

    result = fn_kt00018(host)
    if not _return_ok(result.get("return_code")):
        msg = result.get("return_msg") or "알 수 없는 오류"
        raise RuntimeError(f"매매가능수량 조회 실패: {msg}")

    rows = result.get("acnt_evlt_remn_indv_tot") or []
    if not isinstance(rows, list):
        rows = []

    agg: dict[str, SellableHolding] = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        code = normalize_stk_cd(str(item.get("stk_cd") or ""))
        if not code:
            continue
        held = abs_int(item.get("rmnd_qty"))
        able = abs_int(item.get("trde_able_qty"))
        name = (item.get("stk_nm") or "").strip()
        prev = agg.get(code)
        if prev is None:
            agg[code] = SellableHolding(code, name, held, able)
        else:
            agg[code] = SellableHolding(
                code,
                prev.name or name,
                prev.held + held,
                prev.tradeable + able,
            )
    return [h for h in agg.values() if h.held > 0 or h.tradeable > 0]


def prepare_sell_qty(
    host: str,
    stk_cd: str,
    wanted: int | None = None,
    *,
    cancel_pending: bool = True,
) -> tuple[int, str, str]:
    """매도 직전: 미체결 매도 해제 후 매매가능수량 확정.

    Returns (qty, name, note). qty<=0 이면 매도 불가.
    wanted 가 있으면 min(wanted, tradeable).
    """
    code = normalize_stk_cd(stk_cd)
    note_parts: list[str] = []
    if cancel_pending:
        ok, total = cancel_pending_sells(host, code)
        if total:
            note_parts.append(f"매도미체결 {ok}/{total}건 취소")

    holdings = fetch_sellable_holdings(host)
    hit = next((h for h in holdings if h.code == code), None)
    if hit is None:
        return 0, "", "보유 없음"

    qty = hit.tradeable
    if wanted is not None:
        qty = min(max(0, int(wanted)), hit.tradeable)
    if hit.tradeable < hit.held:
        note_parts.append(f"매매가능 {hit.tradeable}/{hit.held}주")
    note = " · ".join(note_parts)
    return qty, hit.name, note


def shortage_message(message: str) -> bool:
    text = str(message or "")
    return "800033" in text or "매도가능수량" in text


def resolve_order_qty(
    host: str,
    stk_cd: str,
    wanted: int,
    *,
    cancel_pending: bool,
) -> tuple[int, str]:
    """주문 직전 매매가능수량. 조회 실패 때만 요청 수량을 그대로 쓴다."""
    try:
        qty, _name, note = prepare_sell_qty(
            host, stk_cd, wanted, cancel_pending=cancel_pending
        )
    except Exception as exc:
        print(f"[sellable] {stk_cd} 매매가능 조회 실패, 요청 수량 유지: {exc}", flush=True)
        return max(0, int(wanted or 0)), ""
    return max(0, int(qty or 0)), note
