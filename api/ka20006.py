"""업종일봉조회요청 TR(ka20006) — /tr_docs/ka20006.md"""

from __future__ import annotations

import time
from datetime import datetime

from api.client import post_api
from utils.session import get_token, get_trading_mode

_PAGE_SLEEP_SEC = 0.3

INDS_KOSPI = "001"
INDS_KOSDAQ = "101"


def fn_ka20006(
    host: str,
    inds_cd: str,
    *,
    base_dt: str = "",
    cont_yn: str = "N",
    next_key: str = "",
) -> tuple[dict, dict[str, str]]:
    """inds_cd: 001 종합(KOSPI), 101 종합(KOSDAQ), 201 KOSPI200 등."""
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    return post_api(
        host,
        "/api/dostk/chart",
        api_id="ka20006",
        token=token,
        body={"inds_cd": inds_cd, "base_dt": base_dt or datetime.now().strftime("%Y%m%d")},
        cont_yn=cont_yn,
        next_key=next_key,
    )


def fetch_index_daily(host: str, inds_cd: str, min_rows: int) -> list[dict]:
    """업종 일봉 행 목록(최신→과거, 지수 값은 ×100 정수). min_rows 이상 모일 때까지 연속조회."""
    rows: list[dict] = []
    cont_yn = "N"
    next_key = ""
    while True:
        body, headers = fn_ka20006(host, inds_cd, cont_yn=cont_yn, next_key=next_key)
        if body.get("return_code") not in (0, "0", None):
            raise RuntimeError(body.get("return_msg") or "업종 일봉 조회 실패")
        rows.extend(body.get("inds_dt_pole_qry") or [])
        if len(rows) >= min_rows or headers.get("cont-yn") != "Y":
            break
        cont_yn = "Y"
        next_key = headers.get("next-key", "")
        time.sleep(_PAGE_SLEEP_SEC)
    return rows
