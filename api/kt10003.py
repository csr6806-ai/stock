"""주식 취소주문 TR(kt10003) — /tr_docs/kt10003.md"""

from __future__ import annotations

from api.client import post_api
from utils.session import get_token, get_trading_mode

_ORDR_PATH = "/api/dostk/ordr"


def fn_kt10003(
    host: str,
    orig_ord_no: str,
    stk_cd: str,
    *,
    cncl_qty: int | str = 0,
    dmst_stex_tp: str = "KRX",
) -> dict:
    """
    주식 미체결/잔량 취소.

    cncl_qty: 0 이면 잔량 전부 취소 (명세).
    """
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    ord_no = str(orig_ord_no).strip().zfill(7)[-7:]
    body = {
        "dmst_stex_tp": dmst_stex_tp,
        "orig_ord_no": ord_no,
        "stk_cd": stk_cd.strip(),
        "cncl_qty": str(cncl_qty),
    }
    result, _ = post_api(
        host,
        _ORDR_PATH,
        api_id="kt10003",
        token=token,
        body=body,
    )
    return result
