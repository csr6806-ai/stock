"""실현손익 집계 (ka10074 일자별실현손익, 수수료·세금 차감 후) — 잔고(report)·장마감정리 공통.

kt00004 의 당일·당월·누적 투자손익(tdy_lspft·lspft2·lspft)은 모의투자 등에서 0 으로만 내려와 쓰지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

REALIZED_DAYS = 365  # 누적 실현손익 조회 기간


@dataclass
class RealizedPnl:
    since: date
    today: float = 0.0
    today_sell: float = 0.0  # 당일 매도금액
    today_cost: float = 0.0  # 당일 매도분 매입 원가
    month: float = 0.0
    month_sell: float = 0.0  # 당월 매도금액
    total: float = 0.0

    @property
    def today_rate(self) -> float:
        """당일 실현손익률 (매도분 매입 원가 대비, %)."""
        return self.today / self.today_cost * 100 if self.today_cost > 0 else 0.0


def _num(raw) -> float:
    try:
        return float(str(raw or "0").replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def fetch_realized_pnl(host: str, *, days: int = REALIZED_DAYS) -> RealizedPnl | None:
    """최근 days 일 실현손익 → 당일·당월·누적. 실패 시 None."""
    from api.ka10074 import fn_ka10074

    today = date.today()
    since = today - timedelta(days=days)
    try:
        res = fn_ka10074(host, since.strftime("%Y%m%d"), today.strftime("%Y%m%d"))
    except Exception as exc:
        print(f"[pnl] 실현손익(ka10074) 조회 오류: {exc}", flush=True)
        return None
    if res.get("return_code") not in (0, "0", None):
        print(f"[pnl] 실현손익 조회 실패: {res.get('return_msg')}", flush=True)
        return None

    today_key, month_key = today.strftime("%Y%m%d"), today.strftime("%Y%m01")
    out = RealizedPnl(since)
    for row in res.get("dt_rlzt_pl") or []:
        dt = str(row.get("dt", "")).strip()
        pl = _num(row.get("tdy_sel_pl"))
        out.total += pl
        sell = _num(row.get("sell_amt"))
        if dt >= month_key:
            out.month += pl
            out.month_sell += sell
        if dt == today_key:
            fees = _num(row.get("tdy_trde_cmsn")) + _num(row.get("tdy_trde_tax"))
            out.today += pl
            out.today_sell += sell
            out.today_cost += sell - (pl + fees)
    if res.get("rlzt_pl") not in (None, ""):
        out.total = _num(res.get("rlzt_pl"))
    return out
