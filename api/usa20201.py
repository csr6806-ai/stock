"""미국주식 관심종목 그룹 상세 조회 (usa20201).
참조: /tr_docs/usa20201.md
"""

from __future__ import annotations

from api.client import collect_paged_results
from utils.session import get_token, get_trading_mode

_ENDPOINT = "/api/us/watchlist"


def fn_usa20201(host: str, arn_grp_id: str) -> dict:
    token = get_token(get_trading_mode())
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")
    pages = collect_paged_results(
        host, _ENDPOINT, api_id="usa20201", token=token, body={"arn_grp_id": arn_grp_id}
    )
    if not pages:
        return {"nofj": [], "return_code": 0, "return_msg": ""}
    merged: list[dict] = []
    for page in pages:
        if page.get("return_code") not in (0, "0", None):
            return page
        merged.extend(row for row in page.get("nofj") or [] if isinstance(row, dict))
    return {**pages[-1], "nofj": merged}
