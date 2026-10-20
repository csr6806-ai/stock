"""주식일봉차트조회요청 TR(ka10081) — /tr_docs/ka10081.md"""

from __future__ import annotations

import time
from datetime import datetime

from api.client import post_api
from utils.session import get_token, get_trading_mode

_PAGE_SLEEP_SEC = 0.3


def fn_ka10081(
    host: str,
    stk_cd: str,
    *,
    base_dt: str = "",
    upd_stkpc_tp: str = "1",
    cont_yn: str = "N",
    next_key: str = "",
) -> tuple[dict, dict[str, str]]:
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    return post_api(
        host,
        "/api/dostk/chart",
        api_id="ka10081",
        token=token,
        body={
            "stk_cd": stk_cd,
            "base_dt": base_dt or datetime.now().strftime("%Y%m%d"),
            "upd_stkpc_tp": upd_stkpc_tp,
        },
        cont_yn=cont_yn,
        next_key=next_key,
    )


def fetch_daily_candles(host: str, stk_cd: str, min_rows: int) -> list[dict]:
    """일봉 행 목록(최신→과거 순, 응답 원본 형식). min_rows 이상 모일 때까지 연속조회."""
    rows: list[dict] = []
    cont_yn = "N"
    next_key = ""
    while True:
        body, headers = fn_ka10081(host, stk_cd, cont_yn=cont_yn, next_key=next_key)
        if body.get("return_code") not in (0, "0", None):
            raise RuntimeError(body.get("return_msg") or "일봉 조회 실패")
        rows.extend(body.get("stk_dt_pole_chart_qry") or [])
        if len(rows) >= min_rows or headers.get("cont-yn") != "Y":
            break
        cont_yn = "Y"
        next_key = headers.get("next-key", "")
        time.sleep(_PAGE_SLEEP_SEC)
    return rows
