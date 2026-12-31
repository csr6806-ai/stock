"""KIS 일봉 기반 recmchart 채점 (stock_recommender.evaluate_stock 대체)."""

from __future__ import annotations

from trading.recm_scoring import (
    DEFAULT_STRATEGY,
    chart_sections,
    exclusion_reason,
    score_chart_items,
    trade_plan,
    volume_zones,
    price_metrics,
    LOW_REWARD_PENALTY,
    MA_PERIODS,
)
from trading.stock_recommender import StockScore
from utils.stock_lookup import lookup_stock_name

from kis.kis_chart_data import load_daily_frame_kis


def evaluate_stock_kis(
    code: str,
    name: str = "",
    *,
    strategy: str = DEFAULT_STRATEGY,
    chart_only: bool = True,
) -> StockScore:
    label = name or lookup_stock_name(code) or code
    result = StockScore(code=code, name=label, chart_only=chart_only)
    try:
        daily = load_daily_frame_kis(code)
    except Exception as exc:
        result.error = str(exc)[:120]
        return result
    if daily.empty or len(daily) < 21:
        result.error = "일봉 데이터 부족"
        return result
    need = max(MA_PERIODS)
    if len(daily) < need:
        result.error = f"일봉 {len(daily)}일 (채점은 {need}일 필요)"
        return result
    result.excluded = exclusion_reason(daily, {}, result.name)
    if result.excluded:
        return result
    items = score_chart_items(daily, strategy)
    for attr, (score, detail) in items.items():
        setattr(result, attr, score)
        result.details[attr] = detail
    result.chart_view = chart_sections(daily, strategy, items=items)
    result.metrics = price_metrics(daily)
    result.plan = trade_plan(result.metrics, volume_zones(daily))
    if result.plan.get("low_reward"):
        result.plan_adjust = LOW_REWARD_PENALTY
    return result