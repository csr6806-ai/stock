"""kis recmchart — 조건검색 + 차트 4항목 채점 (키움 recmchart 정렬)."""

from __future__ import annotations

from kis.kis_condition import condition_stocks, list_conditions
from kis.kis_session import KisSessionError
from kis.kis_stock_score import evaluate_stock_kis
from trading.recm_scoring import DEFAULT_STRATEGY, parse_strategy
from trading.report_format import SEP, section_title
from trading.stock_recommender import StockScore


def _cond_name(seq: str) -> str:
    for row in list_conditions():
        if str(row.get("seq") or "") == str(seq):
            return str(row.get("condition_nm") or row.get("cond_nm") or f"조건{seq}")
    return f"조건{seq}"


def run_recmchart(seq: str, *, max_stocks: int = 30, strategy: str = DEFAULT_STRATEGY) -> str:
    codes = condition_stocks(seq)
    if not codes:
        return "조건 결과 종목 없음 (실전·HTS 서버저장 확인)"
    ranked: list[StockScore] = []
    skipped: list[str] = []
    for code in codes[:max_stocks]:
        sc = evaluate_stock_kis(code, strategy=strategy, chart_only=True)
        if sc.scored:
            ranked.append(sc)
        else:
            skipped.append(f"{sc.name}: {sc.excluded or sc.error}")
    ranked.sort(key=lambda s: s.total, reverse=True)
    lines = [
        *section_title(1, f"한투 recmchart · {_cond_name(seq)}"),
        f"* 전략: {strategy} · 차트 4항목(거래량·이평·RSI·스토캐스틱)만",
        SEP,
    ]
    for i, sc in enumerate(ranked[:15], 1):
        lines.append(
            f"{i}. {sc.name} — {sc.total}점 "
            f"(Vol{sc.volume} Ch{sc.chart} RSI{sc.rsi} St{sc.stoch})"
        )
    if skipped:
        lines.append(SEP)
        lines.append(f"> 스킵 {len(skipped)} — " + ", ".join(skipped[:5]))
    return "\n".join(lines)


def rank_codes_for_buy(
    codes: list[str],
    *,
    strategy: str = DEFAULT_STRATEGY,
    min_total: int = 60,
) -> list[tuple[str, str, int]]:
    """(code, name, chart total) for auto buy pre-filter."""
    out: list[tuple[str, str, int]] = []
    for code in codes:
        sc = evaluate_stock_kis(code, strategy=strategy, chart_only=True)
        if sc.scored and sc.total >= min_total:
            out.append((code, sc.name, sc.total))
    out.sort(key=lambda x: x[2], reverse=True)
    return out