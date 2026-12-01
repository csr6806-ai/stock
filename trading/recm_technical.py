"""recm 차트 채점 — 이동평균·거래량 등 기술 지표 (recm_scoring 에서 분리)."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

import pandas as pd

from utils.indicators import atr, bollinger, obv, rsi, stochastic
from utils.krx_tick import align_krx_price


class RecmTechnicalAnalyzer:
    """scoring_params(recm_scoring) 주입으로 임계값을 읽는다."""

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        if params is None:
            from utils.settings import get_scoring_params

            params = get_scoring_params()
        self.params = params

    def p(self, key: str, default: Any = None) -> Any:
        return self.params.get(key, default)

    def intraday_volume_factor(self, last_date: str, now: datetime | None = None) -> float:
        now = now or datetime.now()
        if last_date != now.strftime("%Y%m%d"):
            return 1.0
        start = now.replace(hour=9, minute=0, second=0, microsecond=0)
        end = now.replace(hour=15, minute=30, second=0, microsecond=0)
        if now <= start or now >= end:
            return 1.0
        return max((now - start) / (end - start), 0.15)

    def adjusted_volume(self, daily: pd.DataFrame) -> tuple[pd.Series, float]:
        vol = daily["volume"].astype(float).reset_index(drop=True)
        factor = self.intraday_volume_factor(str(daily["date"].iloc[-1]))
        if factor < 1.0:
            vol.iloc[-1] = vol.iloc[-1] / factor
        return vol, factor

    def moving_averages(self, daily: pd.DataFrame) -> dict[int, float]:
        close = daily["close"].astype(float)
        periods = self.p("MA_PERIODS", (5, 10, 20, 60, 120))
        return {n: float(close.tail(n).mean()) for n in periods if len(close) >= n}

    def is_uptrend(self, daily: pd.DataFrame) -> bool:
        ma = self.moving_averages(daily)
        return ma.get(20, 0) > ma.get(60, 0) > 0

    def volume_dryup(self, daily: pd.DataFrame, factor: float) -> tuple[str, bool]:
        dry_days = int(self.p("DRYUP_PRICE_DAYS", 5))
        vol_days = int(self.p("DRYUP_VOL_DAYS", 3))
        peak_ratio = float(self.p("DRYUP_PEAK_RATIO", 0.4))
        if len(daily) < max(dry_days, 20):
            return "데이터 부족", False
        frame = daily.tail(dry_days + 5).copy()
        a = atr(frame)
        if not math.isfinite(a) or a <= 0:
            return "ATR 없음", False
        highs = frame["high"].astype(float)
        lows = frame["low"].astype(float)
        closes = frame["close"].astype(float)
        ranges = (highs - lows).tail(dry_days)
        avg_rng = float(ranges.mean())
        rise = float(closes.iloc[-1] - closes.iloc[-dry_days])
        price_ok = avg_rng < a and abs(rise) < a
        vol = frame["volume"].astype(float)
        if factor < 1.0:
            vol = vol.copy()
            vol.iloc[-1] = vol.iloc[-1] / factor
        vol20 = vol.tail(20)
        peak = float(vol20.max())
        avg3 = float(vol.tail(vol_days).mean())
        ratio = avg3 / peak if peak > 0 else 1.0
        vol_ok = ratio < peak_ratio
        ok = price_ok and vol_ok
        text = (
            f"5일 평균 변동폭 {avg_rng:,.0f} · ATR {a:,.0f} · 5일 상승 {rise:+,.0f} · "
            f"3일/20일 최대 거래량 {ratio:.0%}"
        )
        return text, ok

    def bollinger_state(self, daily: pd.DataFrame) -> dict | None:
        squeeze = float(self.p("BB_SQUEEZE_RATIO", 1.1))
        if len(daily) < 25:
            return None
        bb = bollinger(daily["close"])
        if bb is None:
            return None
        width = bb["upper"] - bb["lower"]
        recent = width.tail(20)
        if recent.empty:
            return None
        return {"squeeze": float(recent.iloc[-1]) <= float(recent.min()) * squeeze, "bb": bb}


_default_analyzer: RecmTechnicalAnalyzer | None = None


def default_technical() -> RecmTechnicalAnalyzer:
    global _default_analyzer
    from utils import config_loader

    if _default_analyzer is None or config_loader.maybe_reload():
        _default_analyzer = RecmTechnicalAnalyzer()
    return _default_analyzer