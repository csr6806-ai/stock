"""공매도추이요청 TR(ka10014) — /tr_docs/ka10014.md"""

from __future__ import annotations

from api.client import post_api
from utils.session import get_token, get_trading_mode


def fn_ka10014(
    host: str,
    stk_cd: str,
    *,
    strt_dt: str,
    end_dt: str,
    tm_tp: str = "1",
    cont_yn: str = "N",
    next_key: str = "",
) -> tuple[dict, dict[str, str]]:
    """tm_tp: 0=시작일, 1=기간 / 일자 YYYYMMDD. 응답 배열 shrts_trnsn (최신→과거)."""
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    return post_api(
        host,
        "/api/dostk/shsa",
        api_id="ka10014",
        token=token,
        body={"stk_cd": stk_cd, "tm_tp": tm_tp, "strt_dt": strt_dt, "end_dt": end_dt},
        cont_yn=cont_yn,
        next_key=next_key,
    )
