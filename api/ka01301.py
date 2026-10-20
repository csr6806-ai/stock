"""관심종목 그룹 상세 조회 TR(ka01301) — /tr_docs/ka01301.md

그룹(ka01300 의 gcod)에 속한 종목 (nofj: cod2 종목코드, bgb 북마크 구분, bgb_clr 북마크 컬러).
"""

from __future__ import annotations

from api.client import collect_paged_results
from utils.session import get_token, get_trading_mode

_ENDPOINT = "/api/dostk/watchlist"


def fn_ka01301(host: str, arn_grp_id: str) -> dict:
    token = get_token(get_trading_mode())
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")
    pages = collect_paged_results(
        host, _ENDPOINT, api_id="ka01301", token=token, body={"arn_grp_id": str(arn_grp_id)}
    )
    if not pages:
        return {"nofj": [], "return_code": 0, "return_msg": ""}
    merged: list[dict] = []
    for page in pages:
        if page.get("return_code") not in (0, "0", None):
            return page
        merged.extend(row for row in page.get("nofj") or [] if isinstance(row, dict))
    return {**pages[-1], "nofj": merged}
