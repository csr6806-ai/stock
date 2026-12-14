"""보조지표 계산 — pandas-ta 가 설치돼 있으면 사용, 없으면 pandas 로 동일 공식 계산."""

from __future__ import annotations

import numpy as np
import pandas as pd

try:
    import pandas_ta as _ta
except ImportError:
    _ta = None


def rsi(close: pd.Series, length: int = 14) -> pd.Series:
    """Wilder RSI (지수평활 alpha=1/length)."""
    if _ta is not None:
        out = _ta.rsi(close, length=length)
        if out is not None:
            return out
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / length, min_periods=length, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / length, min_periods=length, adjust=False).mean()
    rs = avg_gain / avg_loss
    out = 100 - 100 / (1 + rs)
    out = out.where(avg_loss != 0, 100.0)
    return out


def atr(high: pd.Series, low: pd.Series, close: pd.Series, length: int = 14) -> pd.Series:
    """Average True Range (Wilder 평활)."""
    if _ta is not None:
        out = _ta.atr(high, low, close, length=length)
        if out is not None:
            return out
    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)
    return tr.ewm(alpha=1 / length, min_periods=length, adjust=False).mean()


def stochastic(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    k: int = 14,
    d: int = 3,
    smooth_k: int = 3,
) -> tuple[pd.Series, pd.Series]:
    """Slow Stochastic (%K = fast %K 의 smooth_k 이동평균, %D = %K 의 d 이동평균)."""
    if _ta is not None:
        out = _ta.stoch(high, low, close, k=k, d=d, smooth_k=smooth_k)
        if out is not None and out.shape[1] >= 2:
            return out.iloc[:, 0], out.iloc[:, 1]
    lowest = low.rolling(k).min()
    highest = high.rolling(k).max()
    # pd.NA 대신 np.nan — 이후 float()/astype(float) 경로에서 NAType TypeError 방지
    span = (highest - lowest).replace(0, np.nan)
    fast_k = (close - lowest) / span * 100
    slow_k = fast_k.astype(float).rolling(smooth_k).mean()
    slow_d = slow_k.rolling(d).mean()
    return slow_k, slow_d


def obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    """On-Balance Volume = 상승일 +거래량 / 하락일 −거래량 누적."""
    direction = np.sign(close.diff().fillna(0.0))
    return (direction * volume).cumsum()


def macd(
    close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """(MACD, 시그널, 히스토그램 = MACD − 시그널)."""
    line = close.ewm(span=fast, adjust=False).mean() - close.ewm(span=slow, adjust=False).mean()
    sig = line.ewm(span=signal, adjust=False).mean()
    return line, sig, line - sig


def atr_pct(daily: pd.DataFrame, length: int = 14) -> float | None:
    """마지막 ATR(length) ÷ 마지막 종가 × 100 (일봉 high·low·close 필요, 부족하면 None)."""
    from utils.formatters import to_float

    if daily is None or len(daily) <= length:
        return None
    close = daily["close"].astype(float)
    series = atr(daily["high"].astype(float), daily["low"].astype(float), close, length).dropna()
    last = to_float(close.iloc[-1], None)
    atr_last = to_float(series.iloc[-1], None) if not series.empty else None
    if last is None or last <= 0 or atr_last is None:
        return None
    return atr_last / last * 100


def vwap(minute: pd.DataFrame) -> float | None:
    """당일 분봉(high·low·close·volume) 누적 VWAP = Σ(대표가 × 거래량) ÷ Σ거래량, 대표가 = (고+저+종)/3."""
    if minute is None or minute.empty:
        return None
    vol = minute["volume"].astype(float)
    total = float(vol.sum())
    if total <= 0:
        return None
    typical = (minute["high"].astype(float) + minute["low"].astype(float) + minute["close"].astype(float)) / 3
    return float((typical * vol).sum() / total)


def bollinger(
    close: pd.Series, length: int = 20, mult: float = 2.0
) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series]:
    """(상단, 중심선=MA, 하단, 밴드폭 = (상단−하단) ÷ 중심선)."""
    mid = close.rolling(length).mean()
    std = close.rolling(length).std(ddof=0)
    upper, lower = mid + mult * std, mid - mult * std
    return upper, mid, lower, (upper - lower) / mid


def volume_spike_ratio(today: float, baseline: float) -> float:
    """당일 거래대금(또는 거래량) ÷ 기준 평균. 기준 ≤0 이면 0."""
    return today / baseline if baseline > 0 else 0.0


def upper_wick_ratio(open_: float, high: float, low: float, close: float) -> float:
    """윗꼬리 비율 (고−종)/(고−저). 범위 없으면 0."""
    span = high - low
    if span <= 0:
        return 0.0
    return max(0.0, (high - close) / span)


def weighted_net_supply(
    foreign: float | int,
    institution: float | int,
    *,
    foreign_w: float = 1.2,
    inst_w: float = 1.0,
) -> float:
    """외인·기관 순매수 가중 합 (억원 단위 가정)."""
    return float(foreign) * foreign_w + float(institution) * inst_w


def sector_focus_ratio(
    sector_today: float,
    market_today: float,
    sector_avg: float,
    market_avg: float,
) -> float:
    """섹터 거래대금 집중도 = (당일 섹터/시장 비중) ÷ (평균 섹터/시장 비중)."""
    share_today = sector_today / market_today if market_today > 0 else 0.0
    share_avg = sector_avg / market_avg if market_avg > 0 else share_today
    return share_today / share_avg if share_avg > 0 else 1.0


def volume_profile(
    high: pd.Series, low: pd.Series, volume: pd.Series, bins: int = 20
) -> pd.DataFrame:
    """가격대별 거래량. 하루 거래량을 그날 고가~저가 구간에 겹친 길이 비율로 나눠 담는다.
    반환: lo, hi, volume (가격 오름차순, bins 행)."""
    h = high.to_numpy(dtype=float)
    l = low.to_numpy(dtype=float)
    v = volume.to_numpy(dtype=float)
    top, bottom = float(np.nanmax(h)), float(np.nanmin(l))
    if not top > bottom:
        return pd.DataFrame(columns=["lo", "hi", "volume"])
    edges = np.linspace(bottom, top, bins + 1)
    lo_e, hi_e = edges[:-1], edges[1:]
    span = np.where(h > l, h - l, 1.0)[:, None]
    overlap = np.clip(np.minimum(h[:, None], hi_e) - np.maximum(l[:, None], lo_e), 0, None)
    # 고가 = 저가(점 캔들)는 해당 가격이 속한 구간 하나에 모두 담는다
    flat = (h <= l)[:, None] & (lo_e <= h[:, None]) & (h[:, None] <= hi_e)
    weight = np.where((h > l)[:, None], overlap / span, flat.astype(float))
    weight = weight / np.where(weight.sum(axis=1, keepdims=True) > 0, weight.sum(axis=1, keepdims=True), 1.0)
    return pd.DataFrame({"lo": lo_e, "hi": hi_e, "volume": (weight * v[:, None]).sum(axis=0)})
