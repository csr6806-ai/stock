from utils.account import get_api_account_number
from api.kt10001 import fn_kt10001
from api.kt00004 import fn_kt00004
from utils import session


def _normalize_stk_cd(stk_cd: str) -> str:
    raw = stk_cd.strip()
    if raw.isdigit():
        return raw.zfill(6)
    return raw


def _parse_qty(raw) -> int | None:
    try:
        return int(str(raw).replace(",", "").strip())
    except ValueError:
        return None


def _place_sell(host_url: str, stk_cd: str, ord_qty: int) -> str:
    from utils.stock_blacklist import trade_block_reason

    blocked = trade_block_reason(stk_cd)
    if blocked:
        return blocked

    try:
        result = fn_kt10001(host_url, stk_cd, ord_qty)
    except Exception as exc:
        return f"매도 주문 중 오류가 발생했습니다: {exc}"

    if result.get("return_code") not in (0, "0", None):
        return f"매도 주문 실패: {result.get('return_msg', '알 수 없는 오류')}"

    from trading.trade_log import register_order
    from utils.trade_strategy import current_strategy

    register_order(
        stk_cd,
        "sell",
        strategy=current_strategy(),
        qty=ord_qty,
    )

    from utils.sell_cooldown import record_sell

    from utils.order_session import route_note

    record_sell(stk_cd)
    order_no = result.get("ord_no") or "-"
    return f"매도 주문 접수 완료: {ord_qty}주 (주문번호 {order_no}){route_note(result)}"


def _lookup_holding_qty(host_url: str, stk_cd: str) -> tuple[int, str] | None:
    """보유 수량 조회. 없으면 None."""
    try:
        result = fn_kt00004(host_url, get_api_account_number())
    except Exception as exc:
        raise RuntimeError(f"보유 종목 조회 중 오류: {exc}") from exc

    if result.get("return_code") not in (0, "0", None):
        msg = result.get("return_msg") or "알 수 없는 오류"
        raise RuntimeError(f"보유 종목 조회 실패: {msg}")

    target = _normalize_stk_cd(stk_cd)
    for item in result.get("acnt_evlt_dtl", []) or []:
        held_cd = _normalize_stk_cd(str(item.get("stk_cd", "")))
        if held_cd != target:
            continue
        qty = _parse_qty(item.get("rmnd_qty", "0"))
        if qty is None or qty <= 0:
            return None
        stk_nm = (item.get("stk_nm") or "").strip()
        return qty, stk_nm
    return None


def _fetch_all_holdings(host_url: str) -> list[tuple[str, int, str]]:
    """(종목코드, 보유수량, 종목명) 목록."""
    try:
        result = fn_kt00004(host_url, get_api_account_number())
    except Exception as exc:
        raise RuntimeError(f"보유 종목 조회 중 오류: {exc}") from exc

    if result.get("return_code") not in (0, "0", None):
        msg = result.get("return_msg") or "알 수 없는 오류"
        raise RuntimeError(f"보유 종목 조회 실패: {msg}")

    rows: list[tuple[str, int, str]] = []
    for item in result.get("acnt_evlt_dtl", []) or []:
        stk_cd = _normalize_stk_cd(str(item.get("stk_cd", "")))
        if not stk_cd:
            continue
        qty = _parse_qty(item.get("rmnd_qty", "0"))
        if qty is None or qty <= 0:
            continue
        stk_nm = (item.get("stk_nm") or "").strip()
        rows.append((stk_cd, qty, stk_nm))
    return rows


def handle_sell_all() -> str:
    host_url = session.get_host_url()
    if not host_url:
        return "호스트 URL이 설정되어 있지 않습니다. 로그인 후 다시 시도하세요."

    try:
        holdings = _fetch_all_holdings(host_url)
    except RuntimeError as exc:
        return str(exc)

    if not holdings:
        return "보유 중인 종목이 없습니다."

    lines = [f"보유 {len(holdings)}종목 전량 시장가 매도", ""]
    for stk_cd, ord_qty, stk_nm in holdings:
        label = f"{stk_nm}({stk_cd})" if stk_nm else stk_cd
        order_msg = _place_sell(host_url, stk_cd, ord_qty)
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
    stk_cd = _normalize_stk_cd(stk_cd or parts[1])

    if len(parts) == 2:
        try:
            found = _lookup_holding_qty(host_url, stk_cd)
        except RuntimeError as exc:
            return str(exc)
        if found is None:
            return f"보유하지 않은 종목입니다: {stk_cd}"
        ord_qty, stk_nm = found
        label = f"{stk_nm}({stk_cd})" if stk_nm else stk_cd
        order_msg = _place_sell(host_url, stk_cd, ord_qty)
        return f"{label} 전량 시장가 매도 ({ord_qty}주)\n{order_msg}"

    ord_qty = _parse_qty(parts[2])
    if ord_qty is None or ord_qty <= 0:
        return "수량은 1 이상의 정수로 입력해 주세요."

    return _place_sell(host_url, stk_cd, ord_qty)
