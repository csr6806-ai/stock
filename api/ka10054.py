"""변동성완화장치발동종목요청 TR(ka10054). /tr_docs/ka10054.md"""

from __future__ import annotations

from api.client import post_api
from utils.session import get_token, get_trading_mode


def fn_ka10054(host: str, stk_cd: str = "", *, mrkt_tp: str = "000", stex_tp: str = "3") -> dict:
    """stk_cd 를 주면 해당 종목의 당일 VI 발동 내역만, 비우면 시장 전체."""
    token = get_token(get_trading_mode())
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")
    body, _ = post_api(
        host,
        "/api/dostk/stkinfo",
        api_id="ka10054",
        token=token,
        body={
            "mrkt_tp": mrkt_tp,
            "bf_mkrt_tp": "0",
            "stk_cd": stk_cd,
            "motn_tp": "0",
            "skip_stk": "000000000",
            "trde_qty_tp": "0",
            "min_trde_qty": "0",
            "max_trde_qty": "0",
            "trde_prica_tp": "0",
            "min_trde_prica": "0",
            "max_trde_prica": "0",
            "motn_drc": "0",
            "stex_tp": stex_tp,
        },
    )
    return body


def fetch_vi_events(host: str, stk_cd: str) -> list[dict]:
    """종목의 당일 VI 발동 행 목록 (motn_stk). 응답 오류면 RuntimeError."""
    body = fn_ka10054(host, stk_cd)
    if str(body.get("return_code")) not in ("0", "0.0", "None"):
        raise RuntimeError(body.get("return_msg") or "ka10054 조회 실패")
    return [row for row in body.get("motn_stk") or [] if isinstance(row, dict)]
