from api.client import collect_paged_results, post_api
from utils.session import get_token, get_trading_mode


def fn_ka10099(
    host: str,
    mrkt_tp: str,
    cont_yn: str = "N",
    next_key: str = "",
) -> tuple[dict, dict[str, str]]:
    """종목정보 리스트 TR(ka10099). mrkt_tp: 0=코스피, 10=코스닥 등."""
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    return post_api(
        host,
        "/api/dostk/stkinfo",
        api_id="ka10099",
        token=token,
        body={"mrkt_tp": mrkt_tp},
        cont_yn=cont_yn,
        next_key=next_key,
    )


def fn_ka10099_all(host: str, mrkt_tp: str) -> list[dict]:
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    return collect_paged_results(
        host,
        "/api/dostk/stkinfo",
        api_id="ka10099",
        token=token,
        body={"mrkt_tp": mrkt_tp},
    )
