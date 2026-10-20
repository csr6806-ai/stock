"""일자별실현손익요청 TR(ka10074) — /tr_docs/ka10074.md"""

from __future__ import annotations

from api.client import collect_paged_results
from utils.session import get_token, get_trading_mode

_ENDPOINT = "/api/dostk/acnt"


def fn_ka10074(host: str, strt_dt: str, end_dt: str) -> dict:
    """
    기간 실현손익 (수수료·세금 차감 후). 실현손익이 발생한 일자만 dt_rlzt_pl 에 채워진다.

    strt_dt / end_dt: YYYYMMDD
    응답: tot_buy_amt, tot_sell_amt, rlzt_pl, trde_cmsn, trde_tax,
          dt_rlzt_pl[{dt, buy_amt, sell_amt, tdy_sel_pl, tdy_trde_cmsn, tdy_trde_tax}] (연속 조회 병합)
    """
    token = get_token(get_trading_mode())
    if not token:
        raise RuntimeError("토큰이 설정되어 있지 않습니다. 로그인 후 사용하세요.")

    pages = collect_paged_results(
        host, _ENDPOINT, api_id="ka10074", token=token, body={"strt_dt": strt_dt, "end_dt": end_dt}
    )
    if not pages:
        return {"dt_rlzt_pl": [], "return_code": 0, "return_msg": ""}

    merged: list[dict] = []
    for page in pages:
        if page.get("return_code") not in (0, "0", None):
            return page
        merged.extend(row for row in page.get("dt_rlzt_pl") or [] if isinstance(row, dict))
    return {**pages[0], "dt_rlzt_pl": merged}
