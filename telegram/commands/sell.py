from utils.account import get_api_account_number
from api.kt10001 import fn_kt10001
from api.kt00004 import fn_kt00004
from utils import session
from utils.formatters import normalize_stk_cd, parse_qty


def _sell_style_label() -> str:
    """모의 정규장 매도는 시장가, 실전 정규장 매도는 최유리·SOR."""
    from utils.order_session import is_mock

    return "시장가 매도" if is_mock() else "최유리·SOR 매도"


def _place_sell(host_url: str, stk_cd: str, ord_qty: int, *, stk_nm: str = "") -> str:
    from utils.stock_blacklist import trade_block_reason

    blocked = trade_block_reason(stk_cd)
    if blocked:
        return blocked

    if ord_qty <= 0:
        return "매도 가능 수량이 없습니다."

    try:
        # 최유리·SOR 체결우선 (fill_priority) — 모의는 시장가(3)로 폴백
        result = fn_kt10001(host_url, stk_cd, ord_qty, fill_priority=True)
    except Exception as exc:
        return f"매도 주문 중 오류가 발생했습니다: {exc}"

    # 800033: 미체결에 묶였거나 가능수량 미반영 → 1회 해제 후 재시도
    msg = str(result.get("return_msg") or "")
    if result.get("return_code") not in (0, "0", None) and "800033" in msg:
        try:
            from utils.sellable import prepare_sell_qty

            qty2, nm2, note = prepare_sell_qty(host_url, stk_cd, ord_qty, cancel_pending=True)
            if qty2 > 0:
                result = fn_kt10001(host_url, stk_cd, qty2, fill_priority=True)
                ord_qty = qty2
                if nm2:
                    stk_nm = nm2
                if note and result.get("return_code") in (0, "0", None):
                    msg_ok_suffix = f" ({note})"
                else:
                    msg_ok_suffix = ""
            else:
                return f"매도 주문 실패: {msg}" + (f" · {note}" if note else "")
        except Exception as exc:
            return f"매도 주문 실패: {msg} (재시도 중 오류: {exc})"
    else:
        msg_ok_suffix = ""

    if result.get("return_code") not in (0, "0", None):
        return f"매도 주문 실패: {result.get('return_msg', '알 수 없는 오류')}"

    from trading.trade_log import register_order
    from utils.trade_strategy import current_strategy

    strategy = current_strategy()
    register_order(
        stk_cd,
        "sell",
        strategy=strategy,
        qty=ord_qty,
        reason=f"수동 매도 · {_sell_style_label()} · {ord_qty:,}주 (텔레그램 sell)",
    )

    from utils.sell_cooldown import record_sell

    from utils.order_session import route_note

    record_sell(stk_cd)
    order_no = str(result.get("ord_no") or "-")
    try:
        from trading.sell_followup import SellFollowupJob, schedule_sell_followup

        schedule_sell_followup(
            SellFollowupJob(
                host=host_url,
                stk_cd=stk_cd,
                stk_nm=stk_nm or stk_cd,
                ord_no=order_no,
                ord_qty=ord_qty,
                strategy=strategy or "telegram",
            )
        )
    except Exception as exc:
        print(f"[sell] sell_followup 등록 실패: {exc}", flush=True)
    return (
        f"매도 주문 접수 완료: {ord_qty}주 (주문번호 {order_no})"
        f"{msg_ok_suffix}{route_note(result)}"
    )


def _lookup_holding_qty(host_url: str, stk_cd: str) -> tuple[int, str] | None:
    """보유 수량 조회(폴백 kt00004). 없으면 None."""
    from utils.kt00004_fields import holdings_rows

    try:
        result = fn_kt00004(host_url, get_api_account_number())
    except Exception as exc:
        raise RuntimeError(f"보유 종목 조회 중 오류: {exc}") from exc

    if result.get("return_code") not in (0, "0", None):
        msg = result.get("return_msg") or "알 수 없는 오류"
        raise RuntimeError(f"보유 종목 조회 실패: {msg}")

    target = normalize_stk_cd(stk_cd)
    for item in holdings_rows(result):
        held_cd = normalize_stk_cd(str(item.get("stk_cd", "")))
        if held_cd != target:
            continue
        qty = parse_qty(item.get("rmnd_qty", "0"), None)
        if qty is None or qty <= 0:
            return None
        stk_nm = (item.get("stk_nm") or "").strip()
        return qty, stk_nm
    return None


def _fetch_all_holdings(host_url: str) -> list[tuple[str, int, str]]:
    """(종목코드, 매도수량, 종목명) — 가능하면 매매가능수량, 없으면 보유수량.

    kt00018 trde_able_qty 우선. 실패 시 kt00004 rmnd_qty 폴백.
    """
    try:
        from utils.sellable import fetch_sellable_holdings

        rows = []
        for h in fetch_sellable_holdings(host_url):
            qty = h.tradeable if h.tradeable > 0 else 0
            if qty <= 0 and h.held > 0:
                # 가능 0·보유>0 은 호출부에서 스킵/안내 — held 만 표시용으로 넘기지 않음
                continue
            if qty <= 0:
                continue
            rows.append((h.code, qty, h.name))
        if rows:
            return rows
    except Exception as exc:
        print(f"[sell] kt00018 매매가능 조회 실패 → kt00004 폴백: {exc}", flush=True)

    from utils.kt00004_fields import holdings_rows

    try:
        result = fn_kt00004(host_url, get_api_account_number())
    except Exception as exc:
        raise RuntimeError(f"보유 종목 조회 중 오류: {exc}") from exc

    if result.get("return_code") not in (0, "0", None):
        msg = result.get("return_msg") or "알 수 없는 오류"
        raise RuntimeError(f"보유 종목 조회 실패: {msg}")

    rows: list[tuple[str, int, str]] = []
    for item in holdings_rows(result):
        stk_cd = normalize_stk_cd(str(item.get("stk_cd", "")))
        if not stk_cd:
            continue
        qty = parse_qty(item.get("rmnd_qty", "0"), None)
        if qty is None or qty <= 0:
            continue
        stk_nm = (item.get("stk_nm") or "").strip()
        rows.append((stk_cd, qty, stk_nm))
    return rows


def handle_sell_all() -> str:
    host_url = session.get_host_url()
    if not host_url:
        return "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."

    import time

    from utils.multi_order import ORDER_INTERVAL_SEC
    from utils.sellable import cancel_pending_sells, fetch_sellable_holdings

    # 1) 매도 미체결 일괄 해제 → 매매가능수량 복구
    try:
        ok, total = cancel_pending_sells(host_url)
    except Exception as exc:
        print(f"[sell all] 미체결 취소 실패: {exc}", flush=True)
        ok, total = 0, 0

    # 2) 매매가능 기준 보유
    try:
        sellable = fetch_sellable_holdings(host_url)
    except Exception:
        try:
            holdings = _fetch_all_holdings(host_url)
        except RuntimeError as exc:
            return str(exc)
        sellable = None
        if not holdings:
            prefix = f"매도 미체결 {ok}/{total}건 취소 후 " if total else ""
            return f"{prefix}보유 중인 종목이 없습니다."

    lines: list[str] = []
    if total:
        lines.append(f"매도 미체결 {ok}/{total}건 취소")
        lines.append("")

    if sellable is not None:
        actionable = [(h.code, h.tradeable, h.name, h.held) for h in sellable if h.tradeable > 0]
        locked = [h for h in sellable if h.held > 0 and h.tradeable <= 0]
        if not actionable and not locked:
            lines.append("보유 중인 종목이 없습니다.")
            return "\n".join(lines)
        lines.append(f"보유 {len(actionable) + len(locked)}종목 전량 {_sell_style_label()}")
        lines.append("")
        for idx, (stk_cd, ord_qty, stk_nm, held) in enumerate(actionable):
            if idx > 0:
                time.sleep(ORDER_INTERVAL_SEC)
            label = f"{stk_nm}({stk_cd})" if stk_nm else stk_cd
            note = f" (보유 {held}주)" if held != ord_qty else ""
            order_msg = _place_sell(host_url, stk_cd, ord_qty, stk_nm=stk_nm)
            lines.append(f"· {label} {ord_qty}주{note}\n  {order_msg}")
        for h in locked:
            label = f"{h.name}({h.code})" if h.name else h.code
            lines.append(f"· {label} 보유 {h.held}주\n  매매가능 0주 — 스킵 (미체결·결제대기 확인)")
        return "\n".join(lines)

    lines.append(f"보유 {len(holdings)}종목 전량 {_sell_style_label()}")
    lines.append("")
    for idx, (stk_cd, ord_qty, stk_nm) in enumerate(holdings):
        if idx > 0:
            time.sleep(ORDER_INTERVAL_SEC)
        label = f"{stk_nm}({stk_cd})" if stk_nm else stk_cd
        order_msg = _place_sell(host_url, stk_cd, ord_qty, stk_nm=stk_nm)
        lines.append(f"· {label} {ord_qty}주\n  {order_msg}")

    return "\n".join(lines)


def handle_sell(command: str) -> str:
    """sell {종목코드} [{수량}] — 수량 생략 시 보유 전량 시장가 매도.
    여러 종목은 콤마로 구분 (sell 삼성전자,카카오 · sell 삼성전자 5, 카카오 3)."""
    from utils.multi_order import run_orders, split_orders, strip_thousands

    orders = split_orders(command.strip()[4:])
    if orders:
        if any(o.split()[0].lower() == "all" for o in orders):
            return "sell all 은 다른 종목과 함께 쓸 수 없습니다. sell all 만 입력해 주세요."
        return run_orders("sell", "매도", orders, handle_sell)
    parts = strip_thousands(command).split()
    if len(parts) < 2 or len(parts) > 3:
        return (
            "사용법:\n"
            "  sell all — 보유 종목 전부 전량 시장가 매도\n"
            "  sell {종목코드|종목명} {수량} (예: sell 삼성전자 5)\n"
            "  sell {종목코드|종목명} — 보유 수량 전량 시장가 매도\n"
            "  여러 종목: 콤마로 구분 (예: sell 삼성전자,카카오 · sell 삼성전자 5, 카카오 3)"
        )

    host_url = session.get_host_url()
    if not host_url:
        return "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."

    if len(parts) == 2 and parts[1].lower() == "all":
        return handle_sell_all()

    from utils.stock_lookup import resolve_stk_cd_query

    stk_cd, resolve_err = resolve_stk_cd_query(parts[1])
    if resolve_err:
        return resolve_err
    stk_cd = normalize_stk_cd(stk_cd or parts[1])

    if len(parts) == 2:
        try:
            from utils.sellable import prepare_sell_qty

            qty, stk_nm, note = prepare_sell_qty(host_url, stk_cd, cancel_pending=True)
        except Exception as exc:
            try:
                found = _lookup_holding_qty(host_url, stk_cd)
            except RuntimeError as lookup_exc:
                return str(lookup_exc)
            if found is None:
                return f"보유하지 않은 종목입니다: {stk_cd} (매매가능 조회 오류: {exc})"
            qty, stk_nm = found
            note = ""
        if qty <= 0:
            extra = f" ({note})" if note else ""
            return f"매도 가능 수량이 없습니다: {stk_cd}{extra}"
        label = f"{stk_nm}({stk_cd})" if stk_nm else stk_cd
        order_msg = _place_sell(host_url, stk_cd, qty, stk_nm=stk_nm)
        prefix = f"{label} 전량 {_sell_style_label()} ({qty}주)"
        if note:
            prefix += f" · {note}"
        return f"{prefix}\n{order_msg}"

    ord_qty = parse_qty(parts[2], None)
    if ord_qty is None or ord_qty <= 0:
        return "수량은 1 이상의 정수로 입력해 주세요."

    try:
        from utils.sellable import prepare_sell_qty

        able, stk_nm, note = prepare_sell_qty(host_url, stk_cd, ord_qty, cancel_pending=True)
        if able <= 0:
            extra = f" ({note})" if note else ""
            return f"매도 가능 수량이 없습니다: {stk_cd}{extra}"
        if able < ord_qty:
            order_msg = _place_sell(host_url, stk_cd, able, stk_nm=stk_nm)
            return f"요청 {ord_qty}주 → 매매가능 {able}주로 조정" + (
                f" · {note}" if note else ""
            ) + f"\n{order_msg}"
        return _place_sell(host_url, stk_cd, able, stk_nm=stk_nm)
    except Exception:
        return _place_sell(host_url, stk_cd, ord_qty)
