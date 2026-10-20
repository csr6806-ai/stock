"""대차거래추이요청(종목별) TR(ka20068) — /tr_docs/ka20068.md"""

from __future__ import annotations

from api.client import post_api
from utils.session import get_token, get_trading_mode


def fn_ka20068(
    host: str,
    stk_cd: str,
    *,
    strt_dt: str,
    end_dt: str,
    cont_yn: str = "N",
    next_key: str = "",
) -> tuple[dict, dict[str, str]]:
    """일별 대차 체결·상환·잔고주수. 응답 배열 dbrt_trde_trnsn (최신→과거)."""
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    return post_api(
        host,
        "/api/dostk/slb",
        api_id="ka20068",
        token=token,
        body={"strt_dt": strt_dt, "end_dt": end_dt, "all_tp": "0", "stk_cd": stk_cd[:6]},
        cont_yn=cont_yn,
        next_key=next_key,
    )
