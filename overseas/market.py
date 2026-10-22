"""미국 시황 — QQQ(나스닥)·SPY(S&P) 일봉으로 국내와 동일한 추세(score_trend) 체계.

  추세: trading.market_analyzer.score_trend (MA20·이격·당일 등락·GC 임박)
  수급 대체(미국 투자자 TR 없음): 당일 거래량 ≥ 20일 평균 ×1.2 이고 양봉 → +10
                                 당일 거래량 ≥ 20일 평균 ×1.2 이고 음봉 → -10
                                 그 외 0
  Market Score = 추세 + 수급대체 (±30), 상태 Strong Bull / Neutral / Bear / Panic 동일
  종목 거래소: ND→NASDAQ(QQQ) · NY/NA→S&P(SPY)
"""

from __future__ import annotations

import threading
import time

from overseas.quotes import load_daily_frame
from trading import market_analyzer
from trading.market_analyzer import (
    MarketStatus,
    _prev_ma5,
    market_panel_html,
    market_status_lines,
    score_trend,
)

CACHE_SEC = 60
_VOL_RATIO = 1.2
# (market_key, name, kr_name, stex, etf)
_MARKETS = (
    ("ND", "NASDAQ", "나스닥", "ND", "QQQ"),
    ("NY", "S&P500", "S&P500", "NY", "SPY"),
)
_lock = threading.Lock()
_cached: dict[str, MarketStatus] = {}
_cached_at = 0.0


def market_key_for_stex(stex_tp: str) -> str:
    """종목 거래소 → 시황 키 (NA는 S&P 쪽)."""
    return "ND" if stex_tp.upper() == "ND" else "NY"


def _load_one(host: str, market: str, name: str, kr_name: str, stex: str, etf: str) -> MarketStatus:
    st = MarketStatus(market, name, kr_name)
    try:
        daily = load_daily_frame(host, stex, etf, days=120)
    except Exception as exc:
        st.flow_error = str(exc)
        st.lines = [f"{name}({etf}) 일봉 조회 실패: {exc}"]
        return st
    if daily.empty or len(daily) < 25:
        st.flow_error = f"일봉 부족 ({len(daily)})"
        st.lines = [f"{name}({etf}) 일봉 부족"]
        return st
    close = daily["close"].astype(float)
    volume = daily["volume"].astype(float)
    open_ = daily["open"].astype(float)
    st.frame = daily
    st.close = float(close.iloc[-1])
    st.ma5 = float(close.tail(5).mean())
    st.ma20 = float(close.tail(20).mean())
    prev = float(close.iloc[-2]) if len(close) >= 2 and close.iloc[-2] else st.close
    st.change_pct = (st.close / prev - 1) * 100 if prev else 0.0
    st.trend_pts, st.trend_note = score_trend(
        st.close, st.ma5, st.ma20, st.change_pct, prev_ma5=_prev_ma5(close)
    )
    avg_vol = float(volume.iloc[-21:-1].mean()) if len(volume) >= 21 else 0.0
    vol_ratio = float(volume.iloc[-1] / avg_vol) if avg_vol > 0 else 0.0
    bullish = float(close.iloc[-1]) >= float(open_.iloc[-1])
    if avg_vol > 0 and vol_ratio >= _VOL_RATIO:
        st.flow_pts = market_analyzer.FLOW_BUY_PTS if bullish else market_analyzer.FLOW_SELL_PTS
        st.flow_note = f"거래량 {vol_ratio:.1f}배·{'양봉' if bullish else '음봉'} → 수급대체 {st.flow_pts:+d}"
    else:
        st.flow_pts = 0
        st.flow_note = f"거래량 {vol_ratio:.1f}배 (기준 {_VOL_RATIO:g}배) → 수급대체 0"
    st.lines = [
        f"{name} {etf} {st.close:,.2f} ({st.change_pct:+.2f}%) · MA20 {st.ma20:,.2f} (이격 {st.gap_pct:+.1f}%)",
        f"추세: {st.trend_note}",
        f"수급: {st.flow_note}",
        f"Market Score {st.score:+d} · {st.state}",
    ]
    return st


def get_us_market_status(host: str, *, refresh: bool = False) -> dict[str, MarketStatus]:
    global _cached, _cached_at
    now = time.monotonic()
    with _lock:
        if not refresh and _cached and now - _cached_at < CACHE_SEC:
            return dict(_cached)
        out: dict[str, MarketStatus] = {}
        for market, name, kr_name, stex, etf in _MARKETS:
            out[market] = _load_one(host, market, name, kr_name, stex, etf)
            time.sleep(0.3)
        _cached = out
        _cached_at = now
        return dict(out)


def us_market_panel_html(regimes: dict[str, MarketStatus]) -> str:
    """국내와 동일 시황 브리핑 + 미국 ETF 근거 한 줄."""
    base = market_panel_html(regimes, context="recm", include_detail=False)
    note = italic_note()
    return f"{base}\n{note}" if base else note


def us_regime_lines(status: MarketStatus) -> list[str]:
    """종목 리포트 시황 항목용 근거 — 국내와 같은 지수·추세·수급 + 미국 ETF 프록시 안내."""
    etf = next((e for m, _, _, _, e in _MARKETS if m == status.market), "")
    if status.flow_error:
        return [f"{status.name}({etf}) 시황 조회 실패: {status.flow_error}"]
    index, trend = market_status_lines(status)[:2]
    flow = status.flow_note.rsplit(" → ", 1)[0] if status.flow_note else "거래량 데이터 없음"
    return [f"{index} · 근거 ETF {etf}", trend, f"수급대체 ({status.flow_pts:+d}점): {flow}"]


def italic_note() -> str:
    from utils.tg_format import italic

    return italic(
        "* 미국 시황 근거: QQQ(나스닥) · SPY(S&P) · 추세=국내 동일 · 수급=거래량x방향 대체"
        " · ND→나스닥 · NY/NA→S&P"
    )


def sector_from_market(
    regimes: dict[str, MarketStatus], stex_tp: str, industry: str = ""
):
    """시장 ETF를 섹터 프록시로 SectorStatus 생성 (양매수≈수급대체 양수)."""
    from trading.sector_analyzer import SectorStatus

    key = market_key_for_stex(stex_tp)
    st = regimes.get(key)
    if st is None or not st.close:
        return None
    name = industry.strip() or st.kr_name
    ret5 = None
    if st.frame is not None and len(st.frame) >= 6:
        c = st.frame["close"].astype(float)
        if float(c.iloc[-6]):
            ret5 = (float(c.iloc[-1]) / float(c.iloc[-6]) - 1) * 100
    flow = 1 if st.flow_pts > 0 else (-1 if st.flow_pts < 0 else 0)
    return SectorStatus(
        market=key,
        code=st.name,
        name=name,
        change_pct=st.change_pct,
        ret5=ret5,
        foreign=flow,
        institution=flow,
        value=abs(st.flow_pts) * 100.0,
    )
