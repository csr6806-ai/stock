"""보유기간 검증 스케줄.

거래일 15:15에 단타·역매공파·스윙 보유 기한을 점검하고 결과를 알린다.
기한이 된 종목은 매도한다. 당일 매도가 안 된 종목은 다음 거래일 10:00에
매도 사유를 알리고 다시 매도한다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from telegram.tel_send import send_message


def _notify(text: str, notify_fn: Callable[[str], Any] | None) -> None:
    print(text, flush=True)
    sender = notify_fn or send_message
    try:
        sender(text)
    except Exception as exc:
        print(f"[hold_expiry] 텔레그램 전송 실패: {exc}", flush=True)


def _host() -> str | None:
    from utils import session

    host = session.get_host_url()
    return host if host and session.is_logged_in() else None


def _held_qty(host: str, code: str) -> int | None:
    if not host:
        return None
    try:
        from trading.auto_stop import _fetch_holdings
        from utils.formatters import normalize_stk_cd

        held = _fetch_holdings(host)
        item = held.get(normalize_stk_cd(code)) or held.get(code)
        if item is None:
            return 0
        return int(getattr(item, "qty", 0) or 0)
    except Exception as exc:
        print(f"[hold_expiry] {code} 보유 재확인 실패: {exc}", flush=True)
        return None


def _pending_sell(host: str, code: str) -> bool:
    if not host:
        return False
    try:
        from api.ka10075 import fn_ka10075
        from utils.formatters import normalize_stk_cd

        result = fn_ka10075(host, trde_tp="1")
        if result.get("return_code") not in (0, "0", None):
            return False
        want = normalize_stk_cd(code)
        for row in result.get("oso") or []:
            if not isinstance(row, dict):
                continue
            if normalize_stk_cd(row.get("stk_cd")) == want:
                return True
    except Exception as exc:
        print(f"[hold_expiry] {code} 미체결 확인 실패: {exc}", flush=True)
    return False


def _already_handled(host: str, code: str, before_qty: int) -> bool:
    now_qty = _held_qty(host, code)
    if now_qty is not None and now_qty < before_qty:
        return True
    return _pending_sell(host, code)


def _sell_one(host: str, code: str, name: str, qty: int, price: int, reason: str) -> tuple[bool, str]:
    from trading.auto_stop import _sell, list_stops, remove_stop
    from trading.sell_claim import sell_claimed
    from utils.formatters import normalize_stk_cd

    norm = normalize_stk_cd(code)
    current = _held_qty(host, norm)
    if current is not None and current <= 0:
        return True, ""
    if current is not None:
        qty = min(qty, current)
    # 다른 매도가 진행 중이면 중복 주문을 내지 않는다. 미체결만 남은 경우는
    # 아래에서 해제하고 매매가능 수량으로 다시 판다.
    if sell_claimed(norm):
        return True, ""
    for entry in list_stops():
        if normalize_stk_cd(entry.stk_cd) != norm:
            continue
        detail: list[str] = []
        ok = _sell(host, entry, min(qty, entry.qty or qty), price, qty, "hold_expiry", detail_out=detail)
        if ok:
            remove_stop(norm)
            return True, ""
        message = detail[0] if detail else "자동 청산 매도 주문이 실패했습니다."
        if "800033" in message or "매도가능수량" in message or "이미 같은 종목" in message:
            if _already_handled(host, norm, qty):
                return True, ""
        return False, message
    from api.kt10001 import fn_kt10001
    from trading.sell_claim import claim_sell, release_sell
    from trading.trade_log import register_order
    from utils.sellable import resolve_order_qty, shortage_message
    from utils.trade_strategy import strategy_scope

    if not claim_sell(norm):
        return True, ""
    able, note = resolve_order_qty(host, norm, qty, cancel_pending=True)
    if able <= 0:
        release_sell(norm)
        if _already_handled(host, norm, qty) or (_held_qty(host, norm) or 0) <= 0:
            return True, ""
        message = "매도가능수량 부족" + (f" · {note}" if note else "")
        print(f"[hold_expiry] {name} 매도 실패: {message}", flush=True)
        return False, message
    if able < qty:
        print(
            f"[hold_expiry] {name} 매도 수량 {qty}주 → 매매가능 {able}주"
            + (f" ({note})" if note else ""),
            flush=True,
        )
        qty = able
    try:
        with strategy_scope("auto_stop"):
            register_order(
                norm,
                "sell",
                strategy="auto_stop",
                qty=qty,
                stk_nm=name,
                reason=reason,
            )
            result = fn_kt10001(host, norm, qty, fill_priority=True)
    except Exception as exc:
        release_sell(norm)
        print(f"[hold_expiry] {name} 매도 오류: {exc}", flush=True)
        return False, str(exc)
    if result.get("return_code") not in (0, "0", None) and shortage_message(str(result.get("return_msg") or "")):
        able2, _note2 = resolve_order_qty(host, norm, qty, cancel_pending=True)
        if able2 > 0:
            try:
                with strategy_scope("auto_stop"):
                    result = fn_kt10001(host, norm, able2, fill_priority=True)
                qty = able2
            except Exception as exc:
                release_sell(norm)
                print(f"[hold_expiry] {name} 매도 오류: {exc}", flush=True)
                return False, str(exc)
    if result.get("return_code") not in (0, "0", None):
        message = str(result.get("return_msg") or "알 수 없는 오류")
        release_sell(norm)
        print(f"[hold_expiry] {name} 매도 실패: {message}", flush=True)
        if shortage_message(message):
            if _already_handled(host, norm, qty):
                return True, ""
        return False, message
    return True, ""


def _sell_result(seller, host: str, code: str, name: str, qty: int, price: int, reason: str) -> tuple[bool, str]:
    result = seller(host, code, name, qty, price, reason)
    if isinstance(result, tuple):
        ok = bool(result[0])
        detail = str(result[1] or "") if len(result) > 1 else ""
        return ok, detail
    return bool(result), ""


def run_hold_period_schedule(
    phase: str,
    *,
    now: datetime | None = None,
    holdings: dict | None = None,
    meta_map: dict | None = None,
    sell_fn: Callable[..., bool] | None = None,
    notify_fn: Callable[[str], Any] | None = None,
    host: str | None = None,
) -> str:
    """phase=close 는 15:15 검증, phase=catchup 은 다음 거래일 10:00 미매도 청산."""
    from trading.auto_stop import _fetch_holdings
    from trading.condition_strategy import evaluate_hold_expiry, load_position_strategy_meta
    from utils.formatters import normalize_stk_cd
    from utils.market_hours import is_trading_session

    stamp = now or datetime.now()
    if not is_trading_session(now=stamp):
        print(f"[hold_expiry] {phase} 건너뜀 (장 시간·휴장)", flush=True)
        return "skipped"
    use_host = host if host is not None else _host()
    if not use_host and holdings is None:
        _notify("[보유기간 검증] 로그인되어 있지 않아 점검을 건너뜁니다.", notify_fn)
        return "skipped"

    if holdings is None:
        try:
            fetched = _fetch_holdings(use_host)
        except Exception as exc:
            _notify(f"[보유기간 검증] 보유 조회 실패: {exc}", notify_fn)
            return "skipped"
        holdings = {
            code: {"qty": item.qty, "price": item.price, "name": item.name}
            for code, item in fetched.items()
        }
    if meta_map is None:
        meta_map = load_position_strategy_meta()

    hhmm = stamp.strftime("%H:%M")
    today = stamp.date()
    title = "보유기간 검증 15:15" if phase == "close" else "보유기간 미매도 청산 10:00"
    lines = [f"[{title}] 단타·역매공파·스윙 보유 기한을 확인합니다."]
    due_rows: list[tuple[str, str, int, int, str]] = []
    kept = 0
    unknown = 0
    for code, raw in (holdings or {}).items():
        if not isinstance(raw, dict):
            continue
        try:
            qty = int(raw.get("qty") or 0)
        except (TypeError, ValueError):
            qty = 0
        if qty <= 0:
            continue
        norm = normalize_stk_cd(code)
        name = str(raw.get("name") or norm)
        meta = {}
        if isinstance(meta_map, dict):
            for key in (norm, str(code), f"A{norm}"):
                if isinstance(meta_map.get(key), dict):
                    meta = meta_map[key]
                    break
        strategy = str(meta.get("strategy_key") or "")
        if strategy not in ("단타", "역매공파", "스윙"):
            unknown += 1
            continue
        should, reason, _force = evaluate_hold_expiry(meta, today, hhmm)
        if not should:
            kept += 1
            lines.append(f"· {name}: {strategy} 기한 안")
            continue
        due_rows.append((norm, name, qty, int(raw.get("price") or 0), reason or "보유 기한 만기"))

    if not due_rows:
        lines.append(f"매도 대상 없음 · 기한 안 {kept}종목 · 전략 미확인 {unknown}종목")
        _notify("\n".join(lines), notify_fn)
        return "ok"

    from trading.hold_expiry_log import explain_sell_failure, failure_summary, record_hold_sell

    seller = sell_fn or _sell_one
    sold = 0
    failed = 0
    fail_rows: list[dict] = []
    for code, name, qty, price, reason in due_rows:
        lines.append(f"· {name}: {reason} → {qty}주 매도")
        _notify(f"[보유기간 매도] {name}\n사유: {reason}\n수량: {qty}주", notify_fn)
        detail = ""
        try:
            ok, detail = _sell_result(seller, use_host or "", code, name, qty, price, reason)
        except Exception as exc:
            ok = False
            detail = str(exc)
            print(f"[hold_expiry] {name} 매도 예외: {exc}", flush=True)
        explain, next_action = explain_sell_failure(detail) if not ok else ("", "")
        record_hold_sell(
            {
                "at": stamp.isoformat(timespec="seconds"),
                "phase": phase,
                "code": code,
                "name": name,
                "qty": qty,
                "price": price,
                "hold_reason": reason,
                "ok": ok,
                "fail_message": "" if ok else (detail or "매도 주문이 실패했습니다."),
                "fail_explain": explain,
                "next_action": next_action,
            }
        )
        if ok:
            sold += 1
        else:
            failed += 1
            lines.append(f"  매도 실패 · {name} · {detail or '사유 없음'}")
            fail_rows.append({"name": name, "fail_message": detail or "사유 없음"})
    lines.append(f"매도 성공 {sold} · 실패 {failed} · 기한 안 {kept} · 전략 미확인 {unknown}")
    _notify("\n".join(lines), notify_fn)
    if failed:
        summary = failure_summary(fail_rows)
        raise RuntimeError(f"보유기간 매도 실패 {failed}건" + (f" · {summary}" if summary else ""))
    return "ok"
