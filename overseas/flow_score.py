"""미국 수급 대체 점수 — 일봉 거래량·OBV·상대강도로 국내 analyze(smart_score) 0~100 구조에 맞춤.

미국 외인·기관·공매도 TR 이 없어 OHLCV 기반 프록시를 쓴다.
출력은 SmartScore (섹션·요인·결론) 이라 recmtotal 리포트 형식을 그대로 재사용한다.

영역(국내 카테고리 키 재사용):
  👑 leader   OBV·대금 누적 (주포 대체)
  🏢 smart    시장 대비 상대강도 20일
  🧩 detail   거래량 패턴(급증·건조·양봉 동반)
  💣 retail   단기 과열(이격·RSI)
  💻 program  거래대금 추세 5·20일
  그 외 영역은 데이터 없음(중립 0)
기본 30 + 가감 → 0~100 (국내 smart_score BASE_SCORE 와 동일).
"""

from __future__ import annotations

import pandas as pd

from trading.smart_score import BASE_SCORE, Factor, Section, SmartScore
from utils.indicators import obv, rsi

POSITIVE_MIN = 60
NEUTRAL_MIN = 45


def _conclusion(total: int) -> str:
    if total >= POSITIVE_MIN:
        return "매수 긍정적"
    if total >= NEUTRAL_MIN:
        return "관망"
    return "주의"


def score_us_flow(daily: pd.DataFrame, market_daily: pd.DataFrame | None = None) -> SmartScore:
    """일봉(과거→최신) → SmartScore. market_daily 있으면 상대강도 반영."""
    factors: list[Factor] = []
    sections: list[Section] = []
    if daily is None or len(daily) < 25:
        return SmartScore(
            total=BASE_SCORE,
            conclusion=_conclusion(BASE_SCORE),
            sections=[],
            factors=[],
            missing=["일봉 부족"],
        )

    close = daily["close"].astype(float)
    volume = daily["volume"].astype(float)
    high = daily["high"].astype(float)
    low = daily["low"].astype(float)
    open_ = daily["open"].astype(float)
    price = float(close.iloc[-1])
    trade = daily["trade_value"].astype(float) if "trade_value" in daily.columns else close * volume

    # --- leader: OBV ---
    obv_s = obv(close, volume)
    obv_ma = obv_s.rolling(20).mean()
    leader_pts = 0
    leader_lines: list[str] = []
    if len(obv_s.dropna()) >= 20 and pd.notna(obv_ma.iloc[-1]):
        obv_now, obv_m = float(obv_s.iloc[-1]), float(obv_ma.iloc[-1])
        slope = float(obv_s.iloc[-1] - obv_s.iloc[-6]) if len(obv_s) >= 6 else 0.0
        if obv_now > obv_m and slope > 0:
            leader_pts = 12
            leader_lines.append("OBV > MA20 상승 — 누적 매집")
        elif obv_now > obv_m:
            leader_pts = 6
            leader_lines.append("OBV > MA20 — 매집 유지")
        elif obv_now < obv_m and slope < 0:
            leader_pts = -12
            leader_lines.append("OBV < MA20 하락 — 누적 이탈")
        else:
            leader_pts = -4
            leader_lines.append("OBV MA20 아래 — 중립~약세")
        # 눌림 중 OBV 유지
        high20 = float(high.iloc[-20:].max())
        if price <= high20 * 0.97 and obv_now >= obv_m:
            leader_pts = min(17, leader_pts + 5)
            leader_lines.append("고점 대비 −3%↓ 눌림 + OBV 유지 (+5)")
    if leader_pts:
        factors.append(Factor("leader", leader_pts, leader_lines[0] if leader_lines else "OBV"))
    sections.append(
        Section(
            "leader",
            leader_lines or ["OBV 데이터 부족"],
            leader_lines[0] if leader_lines else "OBV 불가",
            available=bool(leader_lines),
        )
    )

    # --- smart: relative strength ---
    smart_pts = 0
    smart_lines: list[str] = []
    if market_daily is not None and len(market_daily) >= 21 and len(close) >= 21:
        mclose = market_daily["close"].astype(float)
        # align by last N days (ETFs/stocks may differ by holiday — use tail lengths)
        n = min(21, len(close), len(mclose))
        s_ret = float(close.iloc[-1] / close.iloc[-n] - 1) * 100
        m_ret = float(mclose.iloc[-1] / mclose.iloc[-n] - 1) * 100
        gap = s_ret - m_ret
        if gap >= 5:
            smart_pts = 9
            smart_lines.append(f"20일 상대강도 +{gap:.1f}%p (종목 {s_ret:+.1f}% · 시장 {m_ret:+.1f}%)")
        elif gap >= 2:
            smart_pts = 4
            smart_lines.append(f"20일 상대강도 +{gap:.1f}%p")
        elif gap <= -5:
            smart_pts = -9
            smart_lines.append(f"20일 상대강도 {gap:.1f}%p (시장 대비 열위)")
        elif gap <= -2:
            smart_pts = -3
            smart_lines.append(f"20일 상대강도 {gap:.1f}%p")
        else:
            smart_lines.append(f"20일 상대강도 {gap:+.1f}%p (중립)")
    else:
        smart_lines.append("시장 일봉 없음 — 상대강도 생략")
    if smart_pts:
        factors.append(Factor("smart", smart_pts, smart_lines[0]))
    sections.append(Section("smart", smart_lines, smart_lines[0], available=len(smart_lines) > 0))

    # --- detail: volume pattern ---
    detail_pts = 0
    detail_lines: list[str] = []
    avg20 = float(volume.iloc[-21:-1].mean()) if len(volume) >= 21 else 0.0
    vol_ratio = float(volume.iloc[-1] / avg20) if avg20 > 0 else 0.0
    bullish = float(close.iloc[-1]) >= float(open_.iloc[-1])
    if avg20 > 0:
        if vol_ratio >= 2.0 and bullish:
            detail_pts = 7
            detail_lines.append(f"거래량 {vol_ratio:.1f}배 급증 + 양봉")
        elif vol_ratio >= 1.5 and bullish:
            detail_pts = 4
            detail_lines.append(f"거래량 {vol_ratio:.1f}배 + 양봉")
        elif vol_ratio >= 2.0 and not bullish:
            detail_pts = -5
            detail_lines.append(f"거래량 {vol_ratio:.1f}배 급증 + 음봉 (투매 경계)")
        elif vol_ratio <= 0.5:
            detail_pts = -2
            detail_lines.append(f"거래량 건조 {vol_ratio:.1f}배")
        else:
            detail_lines.append(f"거래량 {vol_ratio:.1f}배")
    if detail_pts:
        factors.append(Factor("detail", detail_pts, detail_lines[0] if detail_lines else "거래량"))
    sections.append(Section("detail", detail_lines or ["거래량 불가"], detail_lines[0] if detail_lines else "-", available=True))

    # --- retail: overheat ---
    retail_pts = 0
    retail_lines: list[str] = []
    ma20 = float(close.tail(20).mean()) if len(close) >= 20 else price
    gap_ma = (price / ma20 - 1) * 100 if ma20 else 0.0
    rsi_s = rsi(close, 14).dropna()
    rsi_now = float(rsi_s.iloc[-1]) if len(rsi_s) else 50.0
    if gap_ma >= 15 and rsi_now >= 70:
        retail_pts = -8
        retail_lines.append(f"과열: MA20 이격 {gap_ma:+.1f}% · RSI {rsi_now:.0f}")
    elif gap_ma >= 10:
        retail_pts = -4
        retail_lines.append(f"단기 과열 경계: MA20 이격 {gap_ma:+.1f}%")
    elif gap_ma <= -8 and rsi_now <= 30:
        retail_pts = 2
        retail_lines.append(f"과매도 구간: 이격 {gap_ma:+.1f}% · RSI {rsi_now:.0f}")
    else:
        retail_lines.append(f"이격 {gap_ma:+.1f}% · RSI {rsi_now:.0f}")
    if retail_pts:
        factors.append(Factor("retail", retail_pts, retail_lines[0]))
    sections.append(Section("retail", retail_lines, retail_lines[0], available=True))

    # --- program: trade value trend ---
    prog_pts = 0
    prog_lines: list[str] = []
    if len(trade) >= 21:
        t5 = float(trade.iloc[-5:].mean())
        t20 = float(trade.iloc[-20:].mean())
        if t20 > 0:
            ratio = t5 / t20
            if ratio >= 1.5:
                prog_pts = 6
                prog_lines.append(f"5일 대금 / 20일 평균 {ratio:.1f}배 (활발)")
            elif ratio >= 1.2:
                prog_pts = 3
                prog_lines.append(f"5일 대금 {ratio:.1f}배")
            elif ratio <= 0.6:
                prog_pts = -4
                prog_lines.append(f"5일 대금 위축 {ratio:.1f}배")
            else:
                prog_lines.append(f"5일 대금 {ratio:.1f}배 (중립)")
    if prog_pts:
        factors.append(Factor("program", prog_pts, prog_lines[0] if prog_lines else "대금"))
    sections.append(
        Section("program", prog_lines or ["대금 데이터 부족"], prog_lines[0] if prog_lines else "-", available=bool(prog_lines))
    )

    # unused KR categories — mark missing
    missing = ["외국인 지분", "공매도", "대차", "신용"]
    raw = BASE_SCORE + sum(f.points for f in factors)
    total = raw  # 상·하한 없음 (국내 smart_score 와 동일)
    return SmartScore(
        total=total,
        conclusion=_conclusion(total),
        sections=sections,
        factors=factors,
        missing=missing,
        price=int(price) if price >= 1 else 0,
    )
