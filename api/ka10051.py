"""업종별투자자순매수요청 TR(ka10051) — /tr_docs/ka10051.md"""

from __future__ import annotations

from api.client import post_api
from utils.session import get_token, get_trading_mode


def fn_ka10051(host: str, mrkt_tp: str, *, amt_qty_tp: str = "0", base_dt: str = "", stex_tp: str = "1") -> dict:
    """
    업종별 투자자 순매수 (inds_netprps: inds_cd, inds_nm, cur_prc, flu_rt, frgnr_netprps, orgn_netprps …).

    mrkt_tp: 0=코스피, 1=코스닥 / amt_qty_tp: 0=금액(억원), 1=수량(천주) / stex_tp: 1=KRX, 2=NXT, 3=통합
    """
    token = get_token(get_trading_mode())
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    body, _ = post_api(
        host,
        "/api/dostk/sect",
        api_id="ka10051",
        token=token,
        body={"mrkt_tp": mrkt_tp, "amt_qty_tp": amt_qty_tp, "base_dt": base_dt, "stex_tp": stex_tp},
    )
    return body
