"""관심종목 그룹 리스트 조회 TR(ka01300) — /tr_docs/ka01300.md

영웅문(HTS·MTS)에서 만든 국내주식 관심그룹 목록 (nofi: gcod 그룹코드, name 그룹명).
"""

from __future__ import annotations

from api.client import collect_paged_results
from utils.session import get_token, get_trading_mode

_ENDPOINT = "/api/dostk/watchlist"


def fn_ka01300(host: str) -> dict:
    token = get_token(get_trading_mode())
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")
    pages = collect_paged_results(host, _ENDPOINT, api_id="ka01300", token=token, body={})
    if not pages:
        return {"nofi": [], "return_code": 0, "return_msg": ""}
    merged: list[dict] = []
    for page in pages:
        if page.get("return_code") not in (0, "0", None):
            return page
        merged.extend(row for row in page.get("nofi") or [] if isinstance(row, dict))
    return {**pages[-1], "nofi": merged}
