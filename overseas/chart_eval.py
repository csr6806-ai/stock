"""미국 종목 차트 채점 — 국내 evaluate_stock(chart_only) 와 동일 항목·총점 규칙.

score_chart_items(거래량·이평·RSI·스토캐) → StockScore.
타점(trade_plan)은 원화 호가 정렬 없이 USD 소수점 2자리.
시황·섹터는 호출측에서 StockScore 에 채운다.
"""

from __future__ import annotations

import pandas as pd

from trading.recm_scoring import (
    DEFAULT_STRATEGY,
    LOW_REWARD_PENALTY,
    PLAN_FALLBACK_STOP_ATR,
    PLAN_FALLBACK_TARGET_ATR,
    PLAN_MAX_STOP_ATR,
    PLAN_MIN_STOP_ATR,
    PLAN_MIN_TARGET_ATR,
    PLAN_STOP_BUFFER,
    PULLBACK_BAND_PCT,
    chart_sections,
    price_metrics,
    score_chart_items,
    volume_zones,
    zone_levels,
)
from trading.liquidity_score import us_liquidity
from trading.stock_recommender import StockScore


def usd_trade_plan(metrics: dict[str, float], profile: dict | None = None) -> dict:
    """trade_plan 과 동일 로직, 호가는 USD 소수점 2자리 (KRX 틱 미사용)."""
    c = metrics.get("close")
    a = metrics.get("atr14")
    if not c or not a:
        return {}

    supports = {f"MA{p}": metrics[f"ma{p}"] for p in (20, 60, 120) if 0 < metrics.get(f"ma{p}", 0) < c}
    ma20 = metrics.get("ma20", 0)
    if c <= ma20 < c * (1 + PULLBACK_BAND_PCT / 100) and ma20 * (1 - PLAN_STOP_BUFFER) < c:
        supports["MA20"] = ma20
    zone_sup, zone_res = zone_levels(profile or {}, c)
    if zone_sup is not None:
        supports["매물대"] = float(zone_sup["lo"])

    if supports:
        support_key = max(supports, key=supports.get)
        stop_raw = supports[support_key] * (1 - PLAN_STOP_BUFFER)
        stop_label = f"{support_key} 하향이탈"
    elif 0 < metrics.get("low20", 0) < c:
        stop_raw = metrics["low20"] * (1 - PLAN_STOP_BUFFER)
        stop_label = "20일 저점 이탈"
    else:
        stop_raw = c - PLAN_FALLBACK_STOP_ATR * a
        stop_label = f"ATR×{PLAN_FALLBACK_STOP_ATR:g}"

    if c - stop_raw > PLAN_MAX_STOP_ATR * a:
        stop_raw = c - PLAN_MAX_STOP_ATR * a
        stop_label = f"{stop_label}→ATR×{PLAN_MAX_STOP_ATR:g}"
    elif c - stop_raw < PLAN_MIN_STOP_ATR * a:
        stop_raw = c - PLAN_MIN_STOP_ATR * a
        stop_label = f"{stop_label}→ATR×{PLAN_MIN_STOP_ATR:g}"

    resists = {f"MA{p}": metrics[f"ma{p}"] for p in (60, 120) if metrics.get(f"ma{p}", 0) > c}
    if zone_res is not None:
        resists["매물대"] = float(zone_res["lo"])
    if resists:
        target_key = min(resists, key=resists.get)
        target_raw = resists[target_key]
        target_label = f"{target_key} 저항"
    elif metrics.get("high60", 0) > c:
        target_raw = metrics["high60"]
        target_label = "60일 고점"
    else:
        target_raw = c + PLAN_FALLBACK_TARGET_ATR * a
        target_label = f"ATR×{PLAN_FALLBACK_TARGET_ATR:g}"

    low_reward = target_raw - c < PLAN_MIN_TARGET_ATR * a
    stop = round(float(stop_raw), 2)
    target = round(max(float(target_raw), c + 0.01), 2)
    risk = c - stop
    rr = (target - c) / risk if risk > 0 else 0.0
    return {
        "entry": round(float(c), 2),
        "stop": stop,
        "target": target,
        "stop_pct": (stop / c - 1) * 100,
        "target_pct": (target / c - 1) * 100,
        "stop_label": stop_label,
        "target_label": target_label,
        "rr": rr,
        "low_reward": low_reward,
        "atr": round(float(a), 2),
    }


def evaluate_us_stock(
    code: str,
    name: str,
    daily: pd.DataFrame,
    *,
    strategy: str = DEFAULT_STRATEGY,
) -> StockScore:
    """일봉만으로 StockScore(chart_only) 생성. 시황·섹터는 호출측에서 채움."""
    result = StockScore(code=code, name=name or code, chart_only=True)
    if daily is None or daily.empty or len(daily) < 21:
        result.error = "일봉 데이터 부족"
        return result
    items = score_chart_items(daily, strategy)
    for attr, (score, detail) in items.items():
        setattr(result, attr, score)
        result.details[attr] = detail
    result.chart_view = chart_sections(daily, strategy, currency="USD", items=items)
    result.liquidity = us_liquidity(daily)
    result.metrics = price_metrics(daily)
    result.plan = usd_trade_plan(result.metrics, volume_zones(daily))
    if result.plan.get("low_reward"):
        result.plan_adjust = LOW_REWARD_PENALTY
    return result
