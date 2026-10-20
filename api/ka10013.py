"""신용매매동향요청 TR(ka10013) — /tr_docs/ka10013.md"""

from __future__ import annotations

from datetime import datetime

from api.client import post_api
from utils.session import get_token, get_trading_mode


def fn_ka10013(
    host: str,
    stk_cd: str,
    *,
    dt: str = "",
    qry_tp: str = "1",
    cont_yn: str = "N",
    next_key: str = "",
) -> tuple[dict, dict[str, str]]:
    """qry_tp: 1=융자, 2=대주. 응답 배열 crd_trde_trend (최신→과거).

    실측상 융자 remn(잔고)은 주식 수, remn_rt 는 상장주식 대비 잔고율(%)이다 (명세의 '백만원' 표기와 다름).
    """
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    return post_api(
        host,
        "/api/dostk/stkinfo",
        api_id="ka10013",
        token=token,
        body={"stk_cd": stk_cd, "dt": dt or datetime.now().strftime("%Y%m%d"), "qry_tp": qry_tp},
        cont_yn=cont_yn,
        next_key=next_key,
    )
