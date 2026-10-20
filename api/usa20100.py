"""미국주식 현재가 종목정보 (usa20100).
참조: /tr_docs/usa20100.md
"""

from __future__ import annotations

from api.client import post_api
from utils.session import get_token, get_trading_mode

_ENDPOINT = "/api/us/mrkcond"


def fn_usa20100(host: str, stex_tp: str, stk_cd: str, cont_yn: str = "N", next_key: str = "") -> dict:
    token = get_token(get_trading_mode())
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")
    body, _ = post_api(
        host,
        _ENDPOINT,
        api_id="usa20100",
        token=token,
        body={"stex_tp": stex_tp, "stk_cd": stk_cd.upper()},
        cont_yn=cont_yn,
        next_key=next_key,
    )
    return body
