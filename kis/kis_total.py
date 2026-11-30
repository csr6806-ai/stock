"""KIS recmtotal — 차트(한투 일봉) + 수급(smart_score) 가중 통합."""

from __future__ import annotations

from dataclasses import dataclass

from kis.kis_adapter import to_standard_flow_data
from kis.kis_stock_score import evaluate_stock_kis
from trading.report_format import SEP, section_title
from trading.smart_score import SmartScore, calculate_smart_score
from trading.stock_recommender import StockScore
from trading.total_score import TotalScoreBreakdown, calculate_total_score, weights_text
from trading.kiwoom_tr_manager import FlowData


@dataclass
class KisTotalItem:
    chart: StockScore
    data: FlowData
    sd: SmartScore

    def score_breakdown(self) -> TotalScoreBreakdown:
        return calculate_total_score(
            self.chart.raw_total,
            self.sd.total,
            market_score=0,
            sector_adj=0,
            liquidity=None,
            event_catalyst=None,
        )

    @property
    def total(self) -> int:
        return self.score_breakdown().total


def score_stock_kis(code: str, name: str = "", *, strategy: str = "pullback") -> KisTotalItem | str:
    chart = evaluate_stock_kis(code, name, chart_only=True)
    if not chart.scored:
        return chart.excluded or chart.error or "채점 제외"
    flow = to_standard_flow_data(code, stk_nm=chart.name)
    if not flow.prices and not flow.investor:
        return "수급·일봉 데이터 부족"
    sd = calculate_smart_score(flow)
    return KisTotalItem(chart, flow, sd)


def format_recmtotal_report(
    cond_label: str,
    seq: str,
    ranked: list[KisTotalItem],
    *,
    skipped: list[str] | None = None,
) -> str:
    lines = [
        *section_title(1, f"한투 recmtotal · {cond_label} (seq={seq})"),
        f"* 가중: {weights_text()} (키움 recmtotal 동일 비율)",
        f"* 데이터: 차트=한투 일봉 · 수급=한투 투자자/일봉 (프로그램·공매도 제외)",
        SEP,
    ]
    for i, item in enumerate(ranked, 1):
        br = item.score_breakdown()
        lines.append(
            f"{i}. {item.data.label} — 종합 {br.total}점 "
            f"(차트 {item.chart.raw_total} · 수급 {item.sd.total})"
        )
    if skipped:
        lines.append(f"\n> 제외/실패 {len(skipped)}건")
    return "\n".join(lines)