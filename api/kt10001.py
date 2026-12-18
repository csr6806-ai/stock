from utils import http_gate
from utils.order_session import blocked_result, resolve_order_route
from utils.session import get_token, get_trading_mode


def fn_kt10001(
    host: str,
    stk_cd: str,
    ord_qty: int,
    *,
    fill_priority: bool = False,
) -> dict:
    """주식 매도주문 TR(kt10001) 호출 — 시장가/최유리 매도.

    거래소·매매구분은 시간대별로 utils.order_session 이 정한다 (NXT 프리·애프터마켓은 현재가 -2틱 지정가,
    모의투자 15:40~16:00 은 장마감후 시간외 종가). 정규장 외 주문이면 응답에 order_session 안내를 붙인다.

    정규장 시장가 매도는 실전 최유리지정가(6)+SOR, 모의는 시장가(3) (RC4026 최유리 불가).
    fill_priority 는 동일 경로(재주문 태그용).
    """
    route = resolve_order_route(host, stk_cd, "sell", None, fill_priority=fill_priority)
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
        "api-id": "kt10001",
    }

    data = {
        "dmst_stex_tp": route.stex,  # 모의투자 도메인은 KRX만 지원
        "stk_cd": stk_cd,
        "ord_qty": str(ord_qty),
        "ord_uv": route.ord_uv,
        "trde_tp": route.trde_tp,
        "cond_uv": "0",
    }

    response = http_gate.post(url, headers=headers, json=data, timeout=10)
    response.raise_for_status()
    result = response.json()
    if route.note and isinstance(result, dict):
        result["order_session"] = route.note
    return result
