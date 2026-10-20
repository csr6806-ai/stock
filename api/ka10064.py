"""장중투자자별매매차트요청 TR(ka10064) — /tr_docs/ka10064.md"""

from __future__ import annotations

from api.client import post_api
from utils.session import get_token, get_trading_mode


def fn_ka10064(
    host: str,
    stk_cd: str,
    *,
    mrkt_tp: str = "000",
    amt_qty_tp: str = "1",
    trde_tp: str = "0",
) -> dict:
    """
    당일 장중 투자자별 순매수 추정치 시계열 (opmr_invsr_trde_chart: tm, frgnr_invsr, orgn, …).

    amt_qty_tp: 1=금액(백만원), 2=수량(주) / trde_tp: 0=순매수, 1=매수, 2=매도
    """
    token = get_token(get_trading_mode())
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    body, _ = post_api(
        host,
        "/api/dostk/chart",
        api_id="ka10064",
        token=token,
        body={"mrkt_tp": mrkt_tp, "amt_qty_tp": amt_qty_tp, "trde_tp": trde_tp, "stk_cd": stk_cd},
    )
    return body
