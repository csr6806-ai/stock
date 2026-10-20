"""미체결요청 TR(ka10075) — /tr_docs/ka10075.md"""

from __future__ import annotations

from api.client import collect_paged_results
from utils.session import get_token, get_trading_mode

_ENDPOINT = "/api/dostk/acnt"


def fn_ka10075(
    host: str,
    *,
    all_stk_tp: str = "0",
    trde_tp: str = "0",
    stk_cd: str = "",
    stex_tp: str | None = None,
) -> dict:
    """
    계좌 미체결 주문 조회.

    all_stk_tp: 0=전체, 1=종목
    trde_tp: 0=전체, 1=매도, 2=매수
    stex_tp: 0=통합, 1=KRX, 2=NXT — 생략 시 실전은 통합(NXT 프리·애프터마켓 주문 포함), 모의투자는 KRX
    """
    if stex_tp is None:
        from utils.order_session import is_mock

        stex_tp = "1" if is_mock() else "0"
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    body: dict[str, str] = {
        "all_stk_tp": all_stk_tp,
        "trde_tp": trde_tp,
        "stex_tp": stex_tp,
    }
    if stk_cd.strip():
        body["stk_cd"] = stk_cd.strip()

    pages = collect_paged_results(
        host,
        _ENDPOINT,
        api_id="ka10075",
        token=token,
        body=body,
    )

    if not pages:
        return {"oso": [], "return_code": 0, "return_msg": ""}

    merged: list[dict] = []
    for page in pages:
        if page.get("return_code") not in (0, "0", None):
            return page
        for row in page.get("oso") or []:
            if isinstance(row, dict):
                merged.append(row)

    last = pages[-1]
    return {
        **last,
        "oso": merged,
    }
