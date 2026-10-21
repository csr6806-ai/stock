"""종목별투자자기관별요청 TR(ka10059) — /tr_docs/ka10059.md"""

from __future__ import annotations

import time
from datetime import datetime

from api.client import post_api
from utils.session import get_token, get_trading_mode

_PAGE_SLEEP_SEC = 0.3


def fn_ka10059(
    host: str,
    stk_cd: str,
    *,
    dt: str = "",
    amt_qty_tp: str = "2",
    trde_tp: str = "0",
    unit_tp: str = "1",
    cont_yn: str = "N",
    next_key: str = "",
) -> tuple[dict, dict[str, str]]:
    """amt_qty_tp: 1=금액, 2=수량 / trde_tp: 0=순매수 / unit_tp: 1=단주, 1000=천주."""
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    return post_api(
        host,
        "/api/dostk/stkinfo",
        api_id="ka10059",
        token=token,
        body={
            "dt": dt or datetime.now().strftime("%Y%m%d"),
            "stk_cd": stk_cd,
            "amt_qty_tp": amt_qty_tp,
            "trde_tp": trde_tp,
            "unit_tp": unit_tp,
        },
        cont_yn=cont_yn,
        next_key=next_key,
    )


def fetch_investor_daily(
    host: str, stk_cd: str, min_rows: int, *, amt_qty_tp: str = "2", dt: str = ""
) -> list[dict]:
    """일별 투자자 순매수 행 목록(최신→과거, amt_qty_tp 1=금액(백만원)·2=수량(단주)).
    dt(YYYYMMDD, 기본 오늘) 기준일부터 과거로, min_rows 이상 모일 때까지 연속조회."""
    rows: list[dict] = []
    cont_yn = "N"
    next_key = ""
    while True:
        body, headers = fn_ka10059(
            host, stk_cd, dt=dt, amt_qty_tp=amt_qty_tp, cont_yn=cont_yn, next_key=next_key
        )
        if body.get("return_code") not in (0, "0", None):
            raise RuntimeError(body.get("return_msg") or "투자자별 매매 조회 실패")
        rows.extend(body.get("stk_invsr_orgn") or [])
        if len(rows) >= min_rows or headers.get("cont-yn") != "Y":
            break
        cont_yn = "Y"
        next_key = headers.get("next-key", "")
        time.sleep(_PAGE_SLEEP_SEC)
    return rows
