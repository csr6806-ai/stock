from utils import http_gate
from utils.order_session import blocked_result, resolve_order_route
from utils.session import get_token, get_trading_mode


def fn_kt10000(host: str, stk_cd: str, ord_qty: int, ord_uv: int | None = None) -> dict:
    """주식 매수주문 TR(kt10000) 호출. ord_uv None = 시장가.

    거래소·매매구분은 시간대별로 utils.order_session 이 정한다 (NXT 프리·애프터마켓은 지정가로 변환,
    모의투자 15:40~16:00 은 장마감후 시간외 종가). 정규장 외 주문이면 응답에 order_session 안내를 붙인다."""
    route = resolve_order_route(host, stk_cd, "buy", ord_uv)
    if route.blocked:
        return blocked_result(route)
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    url = f"{host}/api/dostk/ordr"
    headers = {
        "Content-Type": "application/json;charset=UTF-8",
        "authorization": f"Bearer {token}",
        "api-id": "kt10000",
    }

    data = {
        "dmst_stex_tp": route.stex,
        "stk_cd": stk_cd,
        "ord_qty": str(ord_qty),
        "ord_uv": route.ord_uv,
        "trde_tp": route.trde_tp,
        "cond_uv": "",
    }

    response = http_gate.post(url, headers=headers, json=data, timeout=10)
    response.raise_for_status()
    result = response.json()
    if route.note and isinstance(result, dict):
        result["order_session"] = route.note
    return result


def fn_kt10000_cancel_order(
    host: str,
    orig_ord_no: str,
    stk_cd: str,
    *,
    cncl_qty: int | str = 0,
    dmst_stex_tp: str = "KRX",
) -> dict:
    """
    미체결 취소 주문.

    kt10000 명세에는 취소 필드가 없어 주식 취소주문 TR(kt10003)을 호출한다.
    """
    from api.kt10003 import fn_kt10003

    return fn_kt10003(
        host,
        orig_ord_no,
        stk_cd,
        cncl_qty=cncl_qty,
        dmst_stex_tp=dmst_stex_tp,
    )
