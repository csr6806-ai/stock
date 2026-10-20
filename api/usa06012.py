"""미국주식 일 차트 (usa06012).
참조: /tr_docs/usa06012.md
"""

from __future__ import annotations

from datetime import datetime, timedelta

from api.client import collect_paged_results
from utils.session import get_token, get_trading_mode

_ENDPOINT = "/api/us/chart"


def fn_usa06012(
    host: str,
    stex_tp: str,
    stk_cd: str,
    *,
    strt_dt: str = "",
    upd_stkpc_tp: str = "1",
    exrt_appl_tp: str = "0",
) -> dict:
    """일봉 조회. strt_dt 미지정이면 약 1년 전부터."""
    token = get_token(get_trading_mode())
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")
    if not strt_dt:
        strt_dt = (datetime.now() - timedelta(days=400)).strftime("%Y%m%d")
    pages = collect_paged_results(
        host,
        _ENDPOINT,
        api_id="usa06012",
        token=token,
        body={
            "stex_tp": stex_tp,
            "stk_cd": stk_cd.upper(),
            "strt_dt": strt_dt,
            "upd_stkpc_tp": upd_stkpc_tp,
            "exrt_appl_tp": exrt_appl_tp,
        },
    )
    if not pages:
        return {"result_list": [], "return_code": 0, "return_msg": ""}
    merged: list[dict] = []
    for page in pages:
        if page.get("return_code") not in (0, "0", None):
            return page
        merged.extend(row for row in page.get("result_list") or [] if isinstance(row, dict))
    return {**pages[-1], "result_list": merged}
