"""조건검색 + KIS recmtotal (차트 25% + 수급 55% …)."""

from __future__ import annotations

from kis.kis_condition import condition_stocks, list_conditions
from kis.kis_session import KisSessionError
from kis.kis_total import KisTotalItem, format_recmtotal_report, score_stock_kis
from trading.recm_scoring import parse_strategy
from utils.settings import get_kis


def _cond_name(seq: str) -> str:
    for row in list_conditions():
        if str(row.get("seq") or "") == str(seq):
            return str(row.get("condition_nm") or row.get("cond_nm") or f"조건{seq}")
    return f"조건{seq}"


def run_recmtotal(seq: str, *, max_stocks: int | None = None, strategy: str = "pullback") -> str:
    st = parse_strategy(strategy.split()[0] if strategy else None) or "pullback"
    codes = condition_stocks(seq)
    if not codes:
        return f"조건 {seq} 결과 종목이 없습니다. (HTS 서버저장·실전 API 확인)"
    limit = max_stocks or int(get_kis().get("recmtotal_max", 15))
    ranked: list[KisTotalItem] = []
    skipped: list[str] = []
    for code in codes[:limit]:
        scored = score_stock_kis(code, strategy=st)
        if isinstance(scored, KisTotalItem):
            ranked.append(scored)
        else:
            skipped.append(f"{code}: {scored}")
    ranked.sort(key=lambda x: x.total, reverse=True)
    return format_recmtotal_report(_cond_name(seq), seq, ranked, skipped=skipped)