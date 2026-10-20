from api.client import post_api
from utils.session import get_token, get_trading_mode


def fn_ka10001(
    host: str,
    stk_cd: str,
    cont_yn: str = "N",
    next_key: str = "",
) -> dict:
    """주식기본정보요청 TR(ka10001) 호출"""
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    body, _ = post_api(
        host,
        "/api/dostk/stkinfo",
        api_id="ka10001",
        token=token,
        body={"stk_cd": stk_cd},
        cont_yn=cont_yn,
        next_key=next_key,
    )
    return body
