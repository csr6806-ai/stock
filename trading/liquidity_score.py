"""유동성·체결 품질 점수(0~100) — 종합 점수의 '유동성' 대분류 (가중치 settings total_score.weights.liquidity).

항목 (각 0~100, 확보된 항목만 가중 평균 · 하나도 없으면 중립 50):
  거래대금 규모 40%  20일 평균 거래대금 vs 시장 기준(settings entry_guard, 기본 개인형 15억/5억, 미국 $20M)
                     기준 = 50점 · 기준×10 = 100점 · 기준÷10 = 0점 (로그 비례)
  당일 페이스   20%  당일 환산 거래대금 ÷ 20일 평균 — 1배 50점 · 2배 75 · 4배 100 · 0.5배 25 (log2 비례)
  체결강도     20%  최근 체결 평균 — 100 = 50점 · 140↑ = 100 · 60↓ = 0 (장중·ka10003)
  호가 스프레드 20%  최우선 매도-매수 틱 수 — 1틱 100 · 2틱 75 · 3틱 50 · 4틱 25 · 5틱↑ 0 (장중·ka10004)

체결강도·호가는 장중에만 조회한다 (장 외에는 값이 비어 판단 불가 · 종목당 TR 2회 절약).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd

COMPONENT_WEIGHTS: dict[str, float] = {"value": 0.4, "pace": 0.2, "strength": 0.2, "spread": 0.2}
NEUTRAL = 50
US_VALUE_FLOOR_MIL = 20.0  # 미국 20일 평균 거래대금 기준 ($백만)
_SPREAD_POINTS = {0: 100, 1: 100, 2: 75, 3: 50, 4: 25}


def _clamp(value: float) -> int:
    return int(max(0, min(100, round(value))))


def value_points(avg_mil: float, floor_mil: float) -> int:
    if avg_mil <= 0 or floor_mil <= 0:
        return 0
    return _clamp(50.0 + 50.0 * math.log10(avg_mil / floor_mil))


def pace_points(pace: float) -> int:
    if pace <= 0:
        return 0
    return _clamp(50.0 + 25.0 * math.log2(pace))


def strength_points(strength: float) -> int:
    return _clamp(50.0 + (strength - 100.0) * 1.25)


def spread_points(ticks: int) -> int:
    return _SPREAD_POINTS.get(max(0, ticks), 0)


@dataclass
class LiquidityScore:
    total: int = NEUTRAL
    parts: dict[str, int] = field(default_factory=dict)  # 항목 → 0~100 (확보된 항목만)
    avg_value_mil: float | None = None
    floor_mil: float = 0.0
    pace: float | None = None
    strength: float | None = None
    spread_ticks: int | None = None
    currency: str = "KRW"

    def _money(self, mil: float) -> str:
        return f"${mil:,.0f}M" if self.currency == "USD" else f"{mil / 100:,.0f}억"

    @property
    def brief(self) -> str:
        """점수 요약 줄 괄호 안: '대금 120억 · 페이스 1.3배 · 체결강도 108 · 스프레드 1틱'."""
        bits = []
        if self.avg_value_mil is not None:
            bits.append(f"대금 {self._money(self.avg_value_mil)}")
        if self.pace is not None:
            bits.append(f"페이스 {self.pace:.1f}배")
        if self.strength is not None:
            bits.append(f"체결강도 {self.strength:.0f}")
        if self.spread_ticks is not None:
            bits.append(f"스프레드 {self.spread_ticks}틱")
        return " · ".join(bits) if bits else "데이터 없음 → 중립"

    def detail_lines(self) -> list[str]:
        """리포트용 점수 근거 — 항목별 값·점수·비중과 가중 평균식. 빠진 항목은 사유 표시."""
        p, w = self.parts, COMPONENT_WEIGHTS
        lines = []
        if "value" in p:
            lines.append(
                f"거래대금 규모: 20일 평균 {self._money(self.avg_value_mil or 0)} vs 기준 {self._money(self.floor_mil)} "
                f"(기준 50점·기준×10 100점) -> {p['value']}점 (비중 {w['value']:.0%})"
            )
        else:
            lines.append("거래대금 규모: 일봉 부족 -> 제외")
        if "pace" in p:
            lines.append(
                f"당일 페이스: 당일 거래대금(장 마감 환산) {self.pace:.2f}배 (20일 평균 대비, 1배 50점·4배 100점)"
                f" -> {p['pace']}점 (비중 {w['pace']:.0%})"
            )
        else:
            lines.append("당일 페이스: 오늘 거래 데이터 없음 -> 제외")
        if "strength" in p:
            lines.append(
                f"체결강도: 최근 체결 평균 {self.strength:.0f} (100 균형 50점·140↑ 100점)"
                f" -> {p['strength']}점 (비중 {w['strength']:.0%})"
            )
        else:
            lines.append("체결강도: 장중에만 조회 (또는 필드 없음) -> 제외")
        if "spread" in p:
            lines.append(
                f"호가 스프레드: 최우선 매도-매수 {self.spread_ticks}틱 (1틱 100점·5틱↑ 0점)"
                f" -> {p['spread']}점 (비중 {w['spread']:.0%})"
            )
        else:
            lines.append("호가 스프레드: 장중에만 조회 (또는 호가 없음) -> 제외")
        if p:
            used = sum(w[k] for k in p)
            terms = " + ".join(f"{v}×{w[k]:.0%}" for k, v in p.items())
            lines.append(f"점수 산출: ({terms}) ÷ 확보 비중 {used:.0%} = {self.total}점")
        else:
            lines.append(f"점수 산출: 확보한 항목 없음 -> 중립 {NEUTRAL}점")
        return lines


def _value_series(daily: pd.DataFrame, currency: str) -> pd.Series:
    """일별 거래대금 (KRW: 백만원 · USD: 백만달러)."""
    if currency != "USD" and "trade_value" in daily.columns:
        return daily["trade_value"].astype(float)
    return daily["close"].astype(float) * daily["volume"].astype(float) / 1e6


def score_liquidity(
    daily: pd.DataFrame | None,
    *,
    floor_mil: float,
    strength_values: list[float] | None = None,
    spread_ticks: int | None = None,
    currency: str = "KRW",
    now: datetime | None = None,
) -> LiquidityScore:
    """순수 함수 — 주어진 데이터로만 채점. 없는 항목은 빼고 남은 항목 가중치로 재정규화."""
    from trading.recm_scoring import intraday_volume_factor

    out = LiquidityScore(floor_mil=floor_mil, currency=currency)
    if daily is not None and len(daily) >= 6:
        values = _value_series(daily, currency)
        today = str(daily["date"].iloc[-1]) == (now or datetime.now()).strftime("%Y%m%d")
        hist = values.iloc[:-1] if today else values
        avg = float(hist.tail(20).mean() or 0.0)
        out.avg_value_mil = avg
        out.parts["value"] = value_points(avg, floor_mil)
        if today and avg > 0:
            factor = intraday_volume_factor(str(daily["date"].iloc[-1]), now)
            out.pace = float(values.iloc[-1]) / factor / avg
            out.parts["pace"] = pace_points(out.pace)
    if strength_values:
        out.strength = sum(strength_values) / len(strength_values)
        out.parts["strength"] = strength_points(out.strength)
    if spread_ticks is not None:
        out.spread_ticks = spread_ticks
        out.parts["spread"] = spread_points(spread_ticks)
    if out.parts:
        weight = sum(COMPONENT_WEIGHTS[k] for k in out.parts)
        out.total = _clamp(sum(COMPONENT_WEIGHTS[k] * v for k, v in out.parts.items()) / weight)
    return out


def market_floor_mil(market_code: str) -> float:
    """시장별 20일 평균 거래대금 기준 (백만원) — entry_guard 유동성 기준과 동일."""
    from utils.settings import get_entry_guard

    cfg = get_entry_guard()
    key = "min_avg_value_kosdaq_mil" if str(market_code) == "10" else "min_avg_value_kospi_mil"
    fallback = 500.0 if str(market_code) == "10" else 1500.0
    return float(cfg.get(key, fallback))


def fetch_liquidity(host: str, code: str, daily: pd.DataFrame, market_code: str) -> LiquidityScore:
    """국내 종목 — 일봉 + (장중이면) 체결강도·호가. 조회 실패 항목은 빼고 채점, 예외는 던지지 않는다."""
    from utils.krx_tick import krx_tick_size
    from utils.market_hours import is_market_open

    strength: list[float] | None = None
    ticks: int | None = None
    if is_market_open():
        from api.ka10003 import fetch_trade_strength
        from api.ka10004 import fetch_order_book

        try:
            strength = fetch_trade_strength(host, code) or None
        except Exception as exc:
            print(f"[liquidity] {code} 체결강도 조회 실패: {exc}", flush=True)
        try:
            book = fetch_order_book(host, code)
            if not book.empty:
                tick = krx_tick_size(book.best_bid)
                ticks = (book.best_ask - book.best_bid) // tick if tick else None
        except Exception as exc:
            print(f"[liquidity] {code} 호가 조회 실패: {exc}", flush=True)
    return score_liquidity(daily, floor_mil=market_floor_mil(market_code), strength_values=strength, spread_ticks=ticks)


def us_liquidity(daily: pd.DataFrame) -> LiquidityScore:
    """미국 종목 — 일봉(달러 거래대금)만으로 채점."""
    return score_liquidity(daily, floor_mil=US_VALUE_FLOOR_MIL, currency="USD")
