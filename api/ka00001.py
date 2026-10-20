from api.client import collect_paged_results, post_api
from utils.session import get_token, get_trading_mode


def fn_ka00001(
    host: str,
    cont_yn: str = "N",
    next_key: str = "",
) -> tuple[dict, dict[str, str]]:
    """계좌번호조회 TR(ka00001) 호출"""
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    return post_api(
        host,
        "/api/dostk/acnt",
        api_id="ka00001",
        token=token,
        body={},
        cont_yn=cont_yn,
        next_key=next_key,
    )


def fn_ka00001_all(host: str) -> list[dict]:
    """연속 조회를 포함해 모든 계좌번호 조회 페이지를 반환한다."""
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    return collect_paged_results(
        host,
        "/api/dostk/acnt",
        api_id="ka00001",
        token=token,
        body={},
    )
