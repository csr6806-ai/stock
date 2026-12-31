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


def _sell_one(host: str, code: str, name: str, qty: int, price: int, reason: str) -> tuple[bool, str]:
    from trading.auto_stop import _sell, list_stops, remove_stop
    from utils.formatters import normalize_stk_cd

    norm = normalize_stk_cd(code)
    for entry in list_stops():
        if normalize_stk_cd(entry.stk_cd) != norm:
            continue
        detail: list[str] = []
        ok = _sell(host, entry, min(qty, entry.qty or qty), price, qty, "hold_expiry", detail_out=detail)
        if ok:
            remove_stop(norm)
            return True, ""
        return False, (detail[0] if detail else "자동 청산 매도 주문이 실패했습니다.")
    from api.kt10001 import fn_kt10001
    from trading.trade_log import register_order
    from utils.trade_strategy import strategy_scope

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
        print(f"[hold_expiry] {name} 매도 오류: {exc}", flush=True)
        return False, str(exc)
    if result.get("return_code") not in (0, "0", None):
        message = str(result.get("return_msg") or "알 수 없는 오류")
        print(f"[hold_expiry] {name} 매도 실패: {message}", flush=True)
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
