"""신용매매동향요청 TR(ka10013) — /tr_docs/ka10013.md

신용 잔고율(remn_rt)·공여율(shr_rt) 등 일별 동향. 전략·텔레그램 로직 없음.
"""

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
) -> dict:
    """신용매매동향요청.

    qry_tp: 1=융자, 2=대주. dt: YYYYMMDD (기본 오늘).
    응답 body.crd_trde_trend[*].remn_rt = 잔고율(%).
    """
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    body, _ = post_api(
        host,
        "/api/dostk/stkinfo",
        api_id="ka10013",
        token=token,
        body={
            "stk_cd": stk_cd,
            "dt": dt or datetime.now().strftime("%Y%m%d"),
            "qry_tp": qry_tp,
        },
        cont_yn=cont_yn,
        next_key=next_key,
    )
    return body
