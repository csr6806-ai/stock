"""체결요청 TR(ka10076) — /tr_docs/ka10076.md"""

from __future__ import annotations

from api.client import collect_paged_results
from utils.session import get_token, get_trading_mode

_ENDPOINT = "/api/dostk/acnt"


def fn_ka10076(
    host: str,
    *,
    stk_cd: str = "",
    sell_tp: str = "0",
    ord_no: str = "",
    stex_tp: str = "1",
) -> dict:
    """
    당일 체결 내역 조회 (cntr: ord_no, stk_cd, cntr_pric, cntr_qty, oso_qty, ord_stt …).

    stk_cd 를 주면 종목 조회(qry_tp=1), 없으면 전체(qry_tp=0)
    sell_tp: 0=전체, 1=매도, 2=매수
    stex_tp: 0=통합, 1=KRX, 2=NXT (주문 TR 이 KRX 로 나가므로 기본 KRX)
    """
    token = get_token(get_trading_mode())
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    body: dict[str, str] = {
        "qry_tp": "1" if stk_cd.strip() else "0",
        "sell_tp": sell_tp,
        "ord_no": ord_no,
        "stex_tp": stex_tp,
    }
    if stk_cd.strip():
        body["stk_cd"] = stk_cd.strip()

    pages = collect_paged_results(host, _ENDPOINT, api_id="ka10076", token=token, body=body)
    if not pages:
        return {"cntr": [], "return_code": 0, "return_msg": ""}

    merged: list[dict] = []
    for page in pages:
        if page.get("return_code") not in (0, "0", None):
            return page
        merged.extend(row for row in page.get("cntr") or [] if isinstance(row, dict))
    return {**pages[-1], "cntr": merged}
