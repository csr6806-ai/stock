"""주식외국인종목별매매동향 TR(ka10008) — /tr_docs/ka10008.md"""

from __future__ import annotations

from api.client import post_api
from utils.session import get_token, get_trading_mode


def fn_ka10008(
    host: str,
    stk_cd: str,
    *,
    cont_yn: str = "N",
    next_key: str = "",
) -> tuple[dict, dict[str, str]]:
    """일별 외국인 보유주식수·비중·한도소진률. 응답 배열 stk_frgnr (최신→과거)."""
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    return post_api(
        host,
        "/api/dostk/frgnistt",
        api_id="ka10008",
        token=token,
        body={"stk_cd": stk_cd},
        cont_yn=cont_yn,
        next_key=next_key,
    )
