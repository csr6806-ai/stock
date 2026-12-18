"""계좌평가잔고내역요청 TR(kt00018) — 매매가능수량(trde_able_qty) 포함.

보유수량(rmnd_qty)과 매매가능수량은 다를 수 있다(미체결 매도·결제 미완료 등).
전량 매도 시 이 TR의 trde_able_qty 를 써야 800033(매도가능수량 부족)을 피한다.
"""

from __future__ import annotations

from api.client import post_api
from utils.session import get_token, get_trading_mode


def fn_kt00018(
    host: str,
    *,
    qry_tp: str = "1",
    dmst_stex_tp: str = "KRX",
) -> dict:
    """계좌평가잔고내역요청. qry_tp: 1=합산, 2=개별."""
    mode = get_trading_mode()
    token = get_token(mode)
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    result, _ = post_api(
        host,
        "/api/dostk/acnt",
        api_id="kt00018",
        token=token,
        body={"qry_tp": qry_tp, "dmst_stex_tp": dmst_stex_tp},
    )
    return result
