"""미국 현재가·일봉 조회 (국내 ka10001/ka10081 대체)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import pandas as pd

from api.usa06012 import fn_usa06012
from api.usa20100 import fn_usa20100
from overseas.watchlist import STEX_ORDER, UsItem
from utils.formatters import to_float


@dataclass
class UsQuote:
    code: str
    name: str
    stex_tp: str
    price: float = 0.0
    change_pct: float | None = None
    open: float = 0.0
    high: float = 0.0
    low: float = 0.0
    volume: float = 0.0
    sector: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.price > 0 and not self.error


def fetch_quote(host: str, stex_tp: str, code: str) -> UsQuote:
    """거래소·티커로 현재가. 실패 시 error 채움."""
    out = UsQuote(code.upper(), "", stex_tp.upper())
    try:
        body = fn_usa20100(host, stex_tp, code)
    except Exception as exc:
        out.error = str(exc)
        return out
    if body.get("return_code") not in (0, "0", None):
        out.error = str(body.get("return_msg") or "조회 실패")
        return out
    out.name = (body.get("stk_nm") or body.get("stk_enm") or code).strip()
    out.price = to_float(body.get("cur_prc"), absolute=True)
    out.change_pct = to_float(body.get("flu_rt"), None)
    out.open = to_float(body.get("open_pric") or body.get("pre_open_pric"), absolute=True)
    out.high = to_float(body.get("high_pric") or body.get("pre_high_pric"), absolute=True)
    out.low = to_float(body.get("low_pric") or body.get("pre_low_pric"), absolute=True)
    out.volume = to_float(body.get("acc_trde_qty"), absolute=True)
    out.sector = str(body.get("sm_inds_cd") or body.get("lg_inds_cd") or "")
    if out.price <= 0:
        out.error = "현재가 없음"
    return out


def resolve_ticker(host: str, code: str, stex_hint: str = "") -> UsQuote | str:
    """티커 확인. stex_hint 없으면 ND→NY→NA 순으로 시도."""
    code = code.upper().strip()
    order = (stex_hint.upper(),) if stex_hint.upper() in STEX_ORDER else STEX_ORDER
    last_err = ""
    for stex in order:
        if not stex:
            continue
        q = fetch_quote(host, stex, code)
        if q.ok:
            q.stex_tp = stex
            return q
        last_err = q.error or "실패"
    return f"{code}: 미국 시세 조회 실패 ({last_err}). 거래소(ND/NY/NA)를 지정해 보세요."


def load_daily_frame(host: str, stex_tp: str, code: str, *, days: int = 400) -> pd.DataFrame:
    """과거→최신 일봉 DataFrame (date, open, high, low, close, volume, trade_value)."""
    strt = (datetime.now() - timedelta(days=days)).strftime("%Y%m%d")
    body = fn_usa06012(host, stex_tp, code, strt_dt=strt)
    if body.get("return_code") not in (0, "0", None):
        raise RuntimeError(body.get("return_msg") or "일봉 조회 실패")
    rows = []
    for r in body.get("result_list") or []:
        dt = str(r.get("dt") or "")
        if len(dt) != 8:
            continue
        rows.append(
            {
                "date": dt,
                "open": to_float(r.get("open_pric"), absolute=True),
                "high": to_float(r.get("high_pric"), absolute=True),
                "low": to_float(r.get("low_pric"), absolute=True),
                "close": to_float(r.get("cur_prc"), absolute=True),
                "volume": to_float(r.get("acc_trde_qty"), absolute=True),
                "trade_value": to_float(r.get("acc_trde_prica"), absolute=True),
            }
        )
    if not rows:
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume", "trade_value"])
    df = pd.DataFrame(rows).sort_values("date").reset_index(drop=True)
    return df


def quote_items(host: str, items: list[UsItem]) -> list[UsQuote]:
    import time

    from overseas.watchlist import QUERY_INTERVAL_SEC

    out: list[UsQuote] = []
    for idx, item in enumerate(items):
        if idx:
            time.sleep(QUERY_INTERVAL_SEC)
        q = fetch_quote(host, item.stex_tp, item.code)
        if not q.name:
            q.name = item.name
        out.append(q)
    return out
