"""종목일별프로그램매매추이요청 TR(ka90013) — /tr_docs/ka90013.md"""

from __future__ import annotations

from api.client import post_api
from utils.session import get_token, get_trading_mode


def fn_ka90013(
    host: str,
    stk_cd: str,
    *,
    date: str = "",
    amt_qty_tp: str = "2",
    cont_yn: str = "N",
    next_key: str = "",
) -> tuple[dict, dict[str, str]]:
    """amt_qty_tp: 1=금액, 2=수량 / date: YYYYMMDD(빈 값이면 최근일부터). 응답 배열 stk_daly_prm_trde_trnsn."""
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    return post_api(
        host,
        "/api/dostk/mrkcond",
        api_id="ka90013",
        token=token,
        body={"amt_qty_tp": amt_qty_tp, "stk_cd": stk_cd, "date": date},
        cont_yn=cont_yn,
        next_key=next_key,
    )
