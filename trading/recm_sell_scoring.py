"""recm_sell — 보유 종목 매도 관점 듀얼 트랙 평가 (익절 0~100 · 위험 0~100, 서로 독립).

익절과 손절 신호는 동시에 잘 나오지 않으므로 합산하지 않고 트랙별로 따로 채점한다.
  매도 대상 = max(익절 점수, 위험 점수) ≥ 70  또는  절대 손절(수익률 ≤ −5% 이면서 위험 ≥ 40)

익절 트랙 (최대 100)
  저항선 도달      +40 : 당일 고가가 상단 매물대 하단·볼린저(20,2) 상단·60일 고점 중 하나에 −1% 이내 근접/터치
  모멘텀 과열      +30 : RSI(14) 70 이상에서 꺾임, 또는 %K 80 초과 과매수권 데드크로스
  목표 수익률 달성 +30 : 평단가 대비 수익률 ≥ tpr(익절 목표, 기본 +5%)
  이익 보존        +30 : 수익률 ≥ +3% 인데 최근 5일(당일 포함) 고가 대비 −2% 이상 하락 (Trailing Stop)
위험 트랙 (최대 100)
  시황 (최우선)    +20 : 소속 시장(KOSPI/KOSDAQ, market_analyzer) Bear 또는 Panic
                   Panic 이면 다른 위험 신호가 없어도 위험 점수를 최소 50(비중 축소)까지 채움
  수급 (supply_analyzer, 1·5·20·60일 외인+기관 누적 패턴)
    당일 수급      +20/+35/+50 : 1일 순매도가 20일 평균 거래대금의 5% 미만 / 5~10% / 10% 이상
    A 추세이탈     +25 : 20·60일 대규모 순매수 → 5일·1일 대규모 순매도 전환 (수익 중이면 익절 트랙)
    B 추세하락     +20 : 전 기간 순매도 + 5일 주가 하락, 손실 가속 ×1.5
    C 눌림목 방어  당일 수급 0점 : 20·60일 순매수 유지 + 1일 매도 < 20일 누적 매수의 10%
  손실 가속        +2 × 손실률(1% 단위 내림) : 평단가 대비 마이너스일 때 (−4.2% → +8, B 패턴이면 +12)
  지지선 이탈      +15 : 최근 3거래일 안에 MA20 하향 이탈, 또는 지지 매물대 하단 이탈
  음봉 거래량 급증 +15 : 당일 음봉 + 거래량 ≥ 직전 20일 평균 × 2
  섹터 (sector_analyzer, 업종 대비 상대 강도)
    💣 개별 악재   +30 : 업종 당일 ≥ −0.5%(상승·보합)인데 종목 ≤ −4% · 업종 대비 −4%p 이하
                         + 지지 이탈·수급 이탈·음봉 거래량 중 2개 이상 → 절대 손절(전량)
    📉 섹터 연동   +10 : 업종 당일 ≤ −1% 동반 하락 → 위험 70점↑ 이어도 비중 축소(2/3)로 상한
  ⚖️ 비중 가중     위험 합계 × 1.2 : 포트폴리오 비중(portfolio_manager, 매입금액 기준) ≥ 10% (가산분을 별도 신호로 표시)
  📰 AI 뉴스       +|news_score| : news 옵션에서 AI 뉴스·공시 점수가 음수일 때 절댓값 그대로 가산 (비중 가중 뒤에 더함),
                   치명적 악재는 점수와 별개로 사유를 요약에 표시 (매도 판정은 트랙 점수 기준 그대로)

판정: 🔴 매도 강력 권장(매도 대상, 3/3 전량) · 비중 축소(🟠 max 60~69 → 2/3, 🟡 50~59 → 1/3) · 🟢 안정 보유(50 미만).
  📉 손실 구간 : 수익률 ≤ auto_sell.loss_zone_pct(−3%) 이고 위험 50점↑ → 1/3 대신 누적 2/3
  ⏳ 시간 손절 : 보유 5영업일↑(체결 로그 기준) · 수익률 +1% 미만 · 종가 < MA20 → 비중 축소 (손실 2/3 · 본전권 1/3)
  (두 규칙은 점수에 더하지 않고 0점 판정 노트로 요약에 표시)
조회 실패한 항목은 0점(데이터 없음) 처리하고, 모두 실패하면 error 로 남긴다 (예외를 밖으로 던지지 않음).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from trading.ai_news_analyzer import MAX_PTS as NEWS_MAX_PTS
from trading.ai_news_analyzer import NewsScore
from trading.kiwoom_tr_manager import _throttle
from trading import market_analyzer
from trading.market_analyzer import MarketStatus
from trading.portfolio_manager import HEAVY_WEIGHT_PCT, bp_text
from trading.recm_scoring import volume_zones, zone_levels
from trading.sector_analyzer import (
    COMPANY_DROP_PCT,
    COMPANY_GAP_PCT,
    COMPANY_SECTOR_MIN,
    DRAG_SECTOR_PCT,
    SectorStatus,
    get_stock_sector,
    sell_line,
    sell_relation,
    stock_change,
)
from trading.sell_signal import SellSignal
from trading.sell_signal import day_label as _day
from trading.sell_signal import missing as _missing
from trading.stock_recommender import load_daily_frame, load_supply_frame
from trading.supply_analyzer import SUPPLY_ROWS, SupplyAssessment, evaluate_supply, load_intraday_estimate
from utils.indicators import bollinger, rsi, stochastic
from trading.exit_policy import final_levels_pct
from utils.settings import get_take_profit_rate
from utils.stock_lookup import lookup_stock_meta, lookup_stock_name

TRIGGER = 70
WATCH = 50
WATCH_HIGH = 60  # 비중 축소 중 2/3 매도 시작 점수 (WATCH~WATCH_HIGH-1 은 1/3)
TRACK_MAX = 100
HARD_STOP_RETURN_PCT = -5.0
HARD_STOP_RISK = 40

PTS_RESIST = 40
PTS_OVERHEAT = 30
PTS_TARGET = 30
PTS_TRAILING = 30
TRAIL_MIN_RETURN_PCT = 3.0
TRAIL_DROP_PCT = 2.0
TRAIL_DAYS = 5
PTS_PER_LOSS_PCT = 2
PTS_SUPPORT = 15
PTS_VOL_BEAR = 15
PTS_COMPANY_RISK = 30
PTS_SECTOR_DRAG = 10
COMPANY_EVIDENCE = 2  # 개별 악재 판정에 필요한 근거 수 (지지 이탈·수급 이탈·음봉 거래량 중)
WEIGHT_RISK_NUM, WEIGHT_RISK_DEN = 12, 10  # 비중 ≥ 10% 위험 합계 × 1.2 (정수 연산)

CHART_ROWS = 130
MIN_DAILY_ROWS = 30
NEAR_PCT = 1.0
RSI_HOT = 70.0
STOCH_HOT = 80.0
BREAK_DAYS = 3
VOL_AVG_DAYS = 20
VOL_SPIKE_RATIO = 2.0
HIGH_DAYS = 60


@dataclass
class SellOpportunity:
    code: str
    name: str
    price: int = 0
    avg_price: int = 0
    profit: list[SellSignal] = field(default_factory=list)
    risk: list[SellSignal] = field(default_factory=list)
    error: str = ""
    data_error: bool = False  # 잔고 무결성 검사 실패로 진단 보류
    supply_line: str = ""  # 🗓️ 1/5/20/60일 외인+기관 누적 시계열
    sector_line: str = ""  # 섹터 동향 한 줄
    weight_bp: int | None = None  # 포트폴리오 비중 (bp, 잔고 조회 실패 시 None)
    news: NewsScore | None = None  # news 옵션 AI 뉴스·공시 평가
    loss_zone_pct: float = -3.0  # 손실 구간 기준 (settings auto_sell.loss_zone_pct)
    held_days: int | None = None  # 이번 보유 시작 후 영업일 (체결 로그 기준, 모르면 None)
    time_stop: bool = False  # 보유 N영업일↑ · 수익률 +1% 미만 · 종가 < MA20
    event_exit: str = ""  # 재료 소멸(Sell on News) 사유 — 있으면 최소 event_exit_thirds/3 비중 축소
    event_exit_thirds: int = 0
    event_exit_deferred: str = ""  # open_guard 유예 사유 (시드 안 함)

    @property
    def signals(self) -> list[SellSignal]:
        return self.risk + self.profit

    def _hit(self, key: str) -> bool:
        return any(s.key == key and s.hit for s in self.risk)

    @property
    def company_risk(self) -> bool:
        """업종은 상승·보합인데 종목만 급락 (개별 악재 의심) → 절대 손절."""
        return not self.error and self._hit("company_risk")

    @property
    def sector_capped(self) -> bool:
        """섹터 동반 하락으로 위험 트랙 70점↑ 이어도 전량이 아닌 비중 축소로 낮춤 (절대 손절·익절 트리거는 제외)."""
        return (
            not self.error
            and self._hit("sector_drag")
            and self.risk_score >= TRIGGER
            and self.profit_score < TRIGGER
            and not self.hard_stop
            and not self.hard_take
        )

    @property
    def profit_score(self) -> int:
        return min(TRACK_MAX, sum(s.points for s in self.profit))

    @property
    def risk_score(self) -> int:
        return min(TRACK_MAX, sum(s.points for s in self.risk))

    @property
    def top_score(self) -> int:
        return max(self.profit_score, self.risk_score)

    @property
    def return_pct(self) -> float | None:
        if self.avg_price > 0 and self.price > 0:
            return (self.price / self.avg_price - 1) * 100
        return None

    @property
    def floor_stop(self) -> bool:
        """수익률 ≤ −하한(exit_policy.hard_floor_pct, 8%) — 위험 점수와 무관한 최후 손절선 (auto_stop 하한선과 동일)."""
        ret = self.return_pct
        return not self.error and ret is not None and ret <= -final_levels_pct()[0]

    @property
    def hard_stop(self) -> bool:
        return not self.error and (
            hard_stop_override(self.return_pct, self.risk_score) or self.company_risk or self.floor_stop
        )

    @property
    def hard_take(self) -> bool:
        """수익률 ≥ 최종 익절(exit_policy.final_take_pct, 20%) — 점수와 무관하게 전량 익절 (auto_stop 2차 익절가와 동일)."""
        ret, take = self.return_pct, final_levels_pct()[1]
        return not self.error and take > 0 and ret is not None and ret >= take

    @property
    def strong(self) -> bool:
        return not self.error and (self.top_score >= TRIGGER or self.hard_stop or self.hard_take) and not self.sector_capped

    @property
    def loss_zone(self) -> bool:
        """손실 구간(수익률 ≤ loss_zone_pct)에서 위험 50점↑ → 1/3 이 아니라 누적 2/3 (남은 물량이 더 싸게 팔리는 것 방지)."""
        ret = self.return_pct
        return not self.error and ret is not None and ret <= self.loss_zone_pct and self.risk_score >= WATCH

    @property
    def verdict(self) -> str:
        if self.data_error:
            return "데이터 오류"
        if self.error:
            return "진단 실패"
        if self.strong:
            return "매도 강력 권장"
        if self.top_score >= WATCH or self.time_stop or self.event_exit:
            return "비중 축소"
        return "안정 보유"

    @property
    def sell_thirds(self) -> int:
        """매도 비율(보유의 n/3): 3 = 전량(70점↑·절대 손절) · 2 = 60~69점·섹터 동반 하락 상한·손실 구간 50점↑
        · 1 = 50~59점 · 0 = 보유. 시간 손절은 손실이면 2, 본전권이면 1 이상 (3분할 단위로 1/2 근사)."""
        if self.error:
            return 0
        if self.strong:
            return 3
        if self.sector_capped or self.top_score >= WATCH_HIGH or self.loss_zone:
            thirds = 2
        else:
            thirds = 1 if self.top_score >= WATCH else 0
        if self.time_stop:
            thirds = max(thirds, 2 if (self.return_pct or 0) < 0 else 1)
        if self.event_exit:
            thirds = max(thirds, self.event_exit_thirds)
        return thirds

    @property
    def sell_type(self) -> str:
        """매도 사유 트랙: 절대 손절 / 위험 손절 / 익절 목표가 도달 / 과열 익절."""
        hit = {s.key for s in self.profit if s.hit}
        if hit & {"resist", "target"}:
            profit_name = "익절 목표가 도달"
        elif "trailing" in hit:
            profit_name = "이익 보존 익절"
        else:
            profit_name = "과열 익절"
        types = []
        if self.company_risk:
            types.append((TRACK_MAX + 1, "개별 악재 손절"))
        elif self.risk_score >= TRIGGER:
            types.append((self.risk_score, "위험 손절"))
        elif self.hard_stop:
            types.append((self.risk_score, "절대 손절"))
        if self.hard_take:
            types.append((TRACK_MAX + 1, f"최종 익절 +{final_levels_pct()[1]:g}%"))
        elif self.profit_score >= TRIGGER:
            types.append((self.profit_score, profit_name))
        types.sort(key=lambda t: t[0], reverse=True)
        return " / ".join(name for _, name in types) or "해당 없음"

    @property
    def trigger_text(self) -> str:
        if self.error:
            return ""
        if self.company_risk:
            return "개별 악재 의심 → 절대 손절"
        floor_pct, take_pct = final_levels_pct()
        if self.floor_stop:
            return f"최후 손절선 (수익률 {self.return_pct:+.1f}% ≤ -{floor_pct:g}%)"
        if self.hard_take:
            return f"최종 익절선 (수익률 {self.return_pct:+.1f}% ≥ +{take_pct:g}%)"
        if self.top_score >= TRIGGER:
            tracks = [n for n, s in (("위험", self.risk_score), ("익절", self.profit_score)) if s >= TRIGGER]
            return f"{'·'.join(tracks)} 트랙 {TRIGGER}점↑"
        if self.hard_stop:
            return f"절대 손절 (수익률 {self.return_pct:+.1f}% · 위험 {self.risk_score}점)"
        return f"기준점 {TRIGGER}점 미달"


def hard_stop_override(return_pct: float | None, risk_score: int) -> bool:
    """수익률 ≤ −5% 이면서 위험 점수 ≥ 40 이면 트랙 점수와 무관하게 매도 대상."""
    return return_pct is not None and return_pct <= HARD_STOP_RETURN_PCT and risk_score >= HARD_STOP_RISK


def _pct(level: float, price: float) -> str:
    return f"{(level / price - 1) * 100:+.1f}%"


# ---------------------------------------------------------------------------
# 익절 트랙
# ---------------------------------------------------------------------------


def signal_resistance(daily: pd.DataFrame | None, err: str = "") -> SellSignal:
    if daily is None:
        return _missing("resist", "profit", "", "저항", PTS_RESIST, err or "ka10081")
    past = daily.iloc[:-1]
    price = float(daily["close"].iloc[-1])
    high = float(daily["high"].iloc[-1])
    prev_close = float(past["close"].iloc[-1])
    levels: list[tuple[str, float]] = []
    _, zone = zone_levels(volume_zones(past), prev_close)
    if zone is not None:
        levels.append(("상단 매물대 저항선", float(zone["lo"])))
    upper = bollinger(daily["close"].astype(float))[0].iloc[-1]
    if not pd.isna(upper):
        levels.append(("볼린저밴드 상단", float(upper)))
    levels.append((f"{HIGH_DAYS}일 고점", float(past["high"].tail(HIGH_DAYS).max())))

    reached = [(n, lv) for n, lv in levels if high >= lv * (1 - NEAR_PCT / 100)]
    check = " · ".join(f"{n} {lv:,.0f}원({_pct(lv, price)})" for n, lv in levels)
    check = f"당일 고가 {high:,.0f}원 / {check} → " + ("도달" if reached else f"{NEAR_PCT:g}% 이내 미도달")
    text = ""
    if reached:
        name, level = min(reached, key=lambda t: abs(t[1] - price))
        action = "터치" if high >= level else f"{NEAR_PCT:g}% 이내 근접"
        others = len(reached) - 1
        text = f"{name}({level:,.0f}원) {action}" + (f" 외 {others}곳" if others else "")
    return SellSignal("resist", "profit", "", "저항", PTS_RESIST if reached else 0, PTS_RESIST, text, check)


def signal_overheat(daily: pd.DataFrame | None, err: str = "") -> SellSignal:
    if daily is None:
        return _missing("overheat", "profit", "", "과열", PTS_OVERHEAT, err or "ka10081")
    close = daily["close"].astype(float)
    r = rsi(close, 14)
    k, d = stochastic(daily["high"].astype(float), daily["low"].astype(float), close)
    vals = [r.iloc[-2], r.iloc[-1], k.iloc[-2], k.iloc[-1], d.iloc[-2], d.iloc[-1]]
    if any(pd.isna(v) for v in vals):
        return _missing("overheat", "profit", "", "과열", PTS_OVERHEAT, "지표 산출 불가")
    r2, r1, k2, k1, d2, d1 = (float(v) for v in vals)
    parts = []
    if r2 >= RSI_HOT and r1 < r2:
        parts.append(f"RSI {r2:.1f} 과매수 후 꺾임")
    if max(k2, d2) > STOCH_HOT and k2 >= d2 and k1 < d1:
        parts.append(f"스토캐스틱 과매수 데드크로스(%K {k1:.1f})")
    check = f"RSI {r2:.1f}→{r1:.1f} · %K {k2:.1f}→{k1:.1f} / %D {d2:.1f}→{d1:.1f} → " + (
        "과열 꺾임" if parts else f"RSI {RSI_HOT:g}↑ 꺾임·%K {STOCH_HOT:g}↑ 데드크로스 없음"
    )
    pts = PTS_OVERHEAT if parts else 0
    return SellSignal("overheat", "profit", "", "과열", pts, PTS_OVERHEAT, " · ".join(parts), check)


def signal_target(price: int, avg_price: int) -> SellSignal:
    goal = get_take_profit_rate()
    if avg_price <= 0 or price <= 0:
        return _missing("target", "profit", "", "수익", PTS_TARGET, "평단가 없음")
    ret = (price / avg_price - 1) * 100
    hit = ret >= goal
    check = f"평단 {avg_price:,}원 → 현재가 {price:,}원 {ret:+.1f}% (목표 +{goal:g}%, tpr) → " + ("달성" if hit else "미달")
    text = f"평단 대비 {ret:+.1f}% (목표 +{goal:g}% 달성)" if hit else ""
    return SellSignal("target", "profit", "", "수익", PTS_TARGET if hit else 0, PTS_TARGET, text, check)


def signal_trailing(daily: pd.DataFrame | None, price: int, avg_price: int, err: str = "") -> SellSignal:
    """수익률 ≥ +3% 인데 최근 5일(당일 포함) 고가 대비 −2% 이상 밀리면 이익 보존 트리거."""
    if daily is None:
        return _missing("trailing", "profit", "", "이익보존", PTS_TRAILING, err or "ka10081")
    if avg_price <= 0 or price <= 0:
        return _missing("trailing", "profit", "", "이익보존", PTS_TRAILING, "평단가 없음")
    ret = (price / avg_price - 1) * 100
    peak = float(daily["high"].tail(TRAIL_DAYS).max())
    drop = (price / peak - 1) * 100 if peak > 0 else 0.0
    hit = ret >= TRAIL_MIN_RETURN_PCT and drop <= -TRAIL_DROP_PCT
    check = (
        f"수익률 {ret:+.1f}% (기준 +{TRAIL_MIN_RETURN_PCT:g}%) · {TRAIL_DAYS}일 고가 {peak:,.0f}원 대비 {drop:+.1f}% "
        f"(기준 -{TRAIL_DROP_PCT:g}%) → " + ("이익 보존 발동" if hit else "해당 없음")
    )
    text = f"{TRAIL_DAYS}일 고점 {peak:,.0f}원 대비 {drop:+.1f}% 하락, 수익 {ret:+.1f}% 보존" if hit else ""
    return SellSignal("trailing", "profit", "", "이익보존", PTS_TRAILING if hit else 0, PTS_TRAILING, text, check)


def evaluate_profit_track(daily: pd.DataFrame | None, daily_err: str, price: int, avg_price: int) -> list[SellSignal]:
    return [
        signal_resistance(daily, daily_err),
        signal_overheat(daily, daily_err),
        signal_target(price, avg_price),
        signal_trailing(daily, price, avg_price, daily_err),
    ]


# ---------------------------------------------------------------------------
# 위험 트랙
# ---------------------------------------------------------------------------


def signal_drawdown(price: int, avg_price: int, multiplier: float = 1.0) -> SellSignal:
    """손실 1%당 +2, 수급 추세 하락(B 패턴)이면 ×1.5."""
    if avg_price <= 0 or price <= 0:
        return _missing("drawdown", "risk", "", "손실가속", None, "평단가 없음")
    ret = (price / avg_price - 1) * 100
    loss_steps = int(-ret) if ret < 0 else 0
    pts = int(loss_steps * PTS_PER_LOSS_PCT * multiplier)
    boost = f" × {multiplier:g}(수급 추세 하락)" if multiplier != 1 else ""
    check = f"평단 대비 {ret:+.1f}% → 1%당 +{PTS_PER_LOSS_PCT}{boost} → +{pts}"
    text = ""
    if pts:
        text = f"평단 대비 {ret:+.1f}% 하락 가중" + (f", 수급 추세 하락으로 리스크 {multiplier:g}배" if boost else "")
    return SellSignal("drawdown", "risk", "", "손실가속", pts, None, text, check)


def signal_support(daily: pd.DataFrame | None, err: str = "") -> SellSignal:
    if daily is None:
        return _missing("support", "risk", "", "지지", PTS_SUPPORT, err or "ka10081")
    close = daily["close"].astype(float)
    ma20 = close.rolling(20).mean()
    price, m = close.iloc[-1], ma20.iloc[-1]
    parts = []
    above = [i for i in range(1, BREAK_DAYS + 1) if close.iloc[-1 - i] >= ma20.iloc[-1 - i]]
    if price < m and above:
        parts.append(f"MA20({m:,.0f}원) 하향 이탈")
    ref = float(close.iloc[-BREAK_DAYS - 1 : -1].max())
    zone, _ = zone_levels(volume_zones(daily.iloc[:-1]), ref)
    if zone is not None and price < float(zone["lo"]):
        parts.append(f"지지 매물대({zone['lo']:,.0f}원) 하향 이탈")
    zone_text = f"지지 매물대 하단 {zone['lo']:,.0f}원({_pct(zone['lo'], price)})" if zone is not None else "아래 지지 매물대 없음"
    check = (
        f"현재가 {price:,.0f}원 · MA20 {m:,.0f}원({'위' if price >= m else '아래'}) · {zone_text} → "
        + ("이탈" if parts else f"최근 {BREAK_DAYS}일 이탈 없음")
    )
    pts = PTS_SUPPORT if parts else 0
    return SellSignal("support", "risk", "", "지지", pts, PTS_SUPPORT, " · ".join(parts), check)


def signal_volume_bear(daily: pd.DataFrame | None, err: str = "") -> SellSignal:
    if daily is None:
        return _missing("volume", "risk", "", "거래량", PTS_VOL_BEAR, err or "ka10081")
    volume = daily["volume"].astype(float)
    avg = float(volume.iloc[-VOL_AVG_DAYS - 1 : -1].mean() or 0)
    vol = float(volume.iloc[-1])
    ratio = vol / avg if avg > 0 else 0.0
    bearish = float(daily["close"].iloc[-1]) < float(daily["open"].iloc[-1])
    hit = bearish and ratio >= VOL_SPIKE_RATIO
    candle = "음봉" if bearish else "양봉"
    check = f"{_day(daily['date'].iloc[-1])} 거래량 {vol:,.0f}주 = 20일 평균의 {ratio:.1f}배 · {candle} → " + (
        "거래량 터진 음봉" if hit else "해당 없음"
    )
    text = f"20일 평균 {ratio:.1f}배 거래량 터진 음봉" if hit else ""
    return SellSignal("volume", "risk", "", "거래량", PTS_VOL_BEAR if hit else 0, PTS_VOL_BEAR, text, check)


def signal_market(market: MarketStatus | None, other_risk: int) -> SellSignal:
    """소속 시장 Bear·Panic → +20. Panic 이면 종목 수급이 버텨도 위험 점수가 최소 50(비중 축소)이 되도록 채운다."""
    if market is None:
        return _missing("market", "risk", "", "시황", None, "소속 시장 시황 조회 실패")
    risk_pts, panic_floor = market_analyzer.SELL_RISK_PTS, market_analyzer.SELL_PANIC_FLOOR
    pts = 0
    if market.risky:
        pts = risk_pts
        if market.panic:
            pts = max(pts, panic_floor - other_risk)
    rule = f"Bear·Panic +{risk_pts} · Panic 은 위험 최소 {panic_floor}점"
    check = f"{market.name} {market.state} (Market Score {market.score:+d}: {market.brief}) · {rule} → +{pts}"
    text = ""
    if pts:
        text = f"{market.kr_name} {market.state} ({market.brief})"
        if pts > risk_pts:
            text += f" → 선제적 비중 축소 (위험 최소 {panic_floor}점)"
    return SellSignal("market", "risk", "", "시황", pts, None, text, check)


def signal_sector(sector: SectorStatus | None, daily: pd.DataFrame | None, others: list[SellSignal]) -> SellSignal:
    """업종 대비 상대 강도: 개별 악재(+30, 절대 손절) / 섹터 동반 하락(+10, 비중 축소 관점)."""
    if sector is None:
        return _missing("sector", "risk", "", "섹터", None, "소속 업종 미확인 (ETF·우선주 등)")
    change = stock_change(daily)
    if change is None:
        return _missing("sector", "risk", "", "섹터", None, "종목 일봉 없음")
    relation = sell_relation(sector, change)
    gap = change - sector.change_pct
    rule = (
        f"개별 악재: 업종 ≥ {COMPANY_SECTOR_MIN:g}% & 종목 ≤ {COMPANY_DROP_PCT:g}% & 업종 대비 ≤ -{COMPANY_GAP_PCT:g}%p"
        f" & 지지 이탈·수급 이탈·음봉 거래량 중 {COMPANY_EVIDENCE}개↑ → +{PTS_COMPANY_RISK}·절대 손절"
        f" · 동반 하락: 업종 ≤ {DRAG_SECTOR_PCT:g}% & 종목 하락 → +{PTS_SECTOR_DRAG}·비중 축소 상한"
    )
    base = f"{sector.detail} · 종목 금일 {change:+.2f}% (업종 대비 {gap:+.2f}%p) · {rule}"
    if relation == "company":
        hit = {s.key for s in others if s.hit}
        groups = (({"support"}, "지지선 이탈"), ({"supply_day", "supply_trend"}, "수급 이탈"), ({"volume"}, "대량 거래량"))
        evidence = [name for keys, name in groups if keys & hit]
        if len(evidence) >= COMPANY_EVIDENCE:
            mood = "강세" if sector.today == "up" else "보합"
            text = (
                f"{sector.name} 섹터 {mood}({sector.change_pct:+.2f}%)에도 불구하고 나홀로 {change:+.1f}% "
                f"{'·'.join(evidence)} (치명적 위험 가중치 +{PTS_COMPANY_RISK}점, 절대 손절)"
            )
            return SellSignal(
                "company_risk", "risk", "", "개별 악재 의심", PTS_COMPANY_RISK, PTS_COMPANY_RISK, text,
                f"{base} → 개별 악재 ({'·'.join(evidence)})",
            )
        return SellSignal(
            "sector", "risk", "", "섹터", 0, None, "",
            f"{base} → 나홀로 급락이나 근거 {len(evidence)}개 ({'·'.join(evidence) or '없음'}) < {COMPANY_EVIDENCE} → 0",
        )
    if relation == "drag":
        text = f"{sector.name} 섹터 전반의 투심 악화({sector.change_pct:+.2f}%)로 동반 하락 — 비중 축소 관점"
        return SellSignal(
            "sector_drag", "risk", "", "섹터 연동", PTS_SECTOR_DRAG, PTS_SECTOR_DRAG, text, f"{base} → 섹터 동반 하락"
        )
    return SellSignal("sector", "risk", "", "섹터", 0, None, "", f"{base} → 해당 없음")


def evaluate_risk_track(
    daily: pd.DataFrame | None,
    daily_err: str,
    supply: SupplyAssessment,
    price: int,
    avg_price: int,
    market: MarketStatus | None = None,
    sector: SectorStatus | None = None,
) -> list[SellSignal]:
    """수급 신호는 supply_analyzer.evaluate_supply 결과를 그대로 끼워 넣는다 (drop-in)."""
    signals = [
        *supply.risk,
        signal_drawdown(price, avg_price, supply.loss_multiplier),
        signal_support(daily, daily_err),
        signal_volume_bear(daily, daily_err),
    ]
    signals.append(signal_sector(sector, daily, signals))
    return [signal_market(market, sum(s.points for s in signals)), *signals]


def signal_weight(weight_bp: int | None, risk: list[SellSignal]) -> SellSignal:
    """포트폴리오 비중 ≥ 10% → 위험 트랙 합계 × 1.2 (가산분을 별도 신호로, 정수 내림)."""
    if weight_bp is None:
        return _missing("weight", "risk", "", "비중 가중", None, "잔고 조회 실패")
    base = sum(s.points for s in risk)
    heavy = weight_bp >= HEAVY_WEIGHT_PCT * 100
    pts = base * WEIGHT_RISK_NUM // WEIGHT_RISK_DEN - base if heavy else 0
    mult = f"{WEIGHT_RISK_NUM / WEIGHT_RISK_DEN:g}"
    check = (
        f"포트폴리오 비중 {bp_text(weight_bp)} (기준 {HEAVY_WEIGHT_PCT}%) · 위험 합계 {base}점"
        + (f" × {mult} = {base + pts}점 → +{pts}" if heavy else " → 가중 없음")
    )
    text = f"포트폴리오 비중 {bp_text(weight_bp)} ≥ {HEAVY_WEIGHT_PCT}% → 위험 점수 ×{mult} 타이트 관리" if pts else ""
    return SellSignal("weight", "risk", "", "비중 가중", pts, None, text, check)


def signal_news(news: NewsScore) -> SellSignal:
    """AI 뉴스·공시 점수가 음수면 절댓값을 위험 트랙에 그대로 가산. 치명적 악재는 0점이어도 요약에 표시."""
    if news.error:
        return _missing("news", "risk", "", "뉴스", NEWS_MAX_PTS, f"AI 뉴스 분석 실패: {news.error}")
    pts = max(0, -news.news_score)
    check = (
        f"최근 뉴스·공시 {news.headlines}건 · 호재 {news.good_score:+d} / 악재 {news.bad_score:+d} = "
        f"{news.news_score:+d}점 ({news.sentiment}) · 음수면 절댓값 가산 → +{pts}"
    )
    parts = [f"치명적 악재: {news.critical_reason}"] if news.is_critical_risk else []
    if pts:
        parts.append("AI 뉴스 악재 " + " · ".join(p.text for p in news.bad[:2]))
    icon = "[BLOCK]" if news.is_critical_risk else "[NEWS]"
    return SellSignal(
        "news", "risk", icon, "뉴스", pts, NEWS_MAX_PTS, " / ".join(parts), check, note=news.is_critical_risk
    )


def _falling(daily: pd.DataFrame | None) -> bool:
    """주가 5거래일 하락 (B 패턴 조건)."""
    if daily is None or len(daily) < 6:
        return False
    close = daily["close"].astype(float)
    return float(close.iloc[-1]) < float(close.iloc[-6])


# ---------------------------------------------------------------------------
# 종합
# ---------------------------------------------------------------------------


def evaluate_sell_opportunity(
    host: str,
    stock_code: str,
    *,
    name: str = "",
    avg_price: int = 0,
    price: int = 0,
    market: MarketStatus | None = None,
    weight_bp: int | None = None,
    news: NewsScore | None = None,
) -> SellOpportunity:
    """보유 종목 1개의 듀얼 트랙 평가. 어떤 오류도 밖으로 던지지 않고 error 에 기록한다."""
    opp = SellOpportunity(stock_code, name or stock_code, price, avg_price, weight_bp=weight_bp, news=news)
    try:
        if not name:
            opp.name = lookup_stock_name(stock_code, host=host) or stock_code
        if lookup_stock_meta(stock_code, host=host).get("audit") == "거래정지":
            opp.error = "거래정지 종목 — 진단·매도 제외"
            return opp

        daily, daily_err = None, ""
        try:
            frame = load_daily_frame(host, stock_code, CHART_ROWS)
            if len(frame) >= MIN_DAILY_ROWS:
                daily = frame
                opp.price = opp.price or int(frame["close"].iloc[-1])
            else:
                daily_err = f"일봉 {len(frame)}개 < {MIN_DAILY_ROWS}"
        except Exception as exc:
            daily_err = f"일봉 조회 실패: {exc}"

        supply, supply_err = None, ""
        try:
            supply = load_supply_frame(host, stock_code, SUPPLY_ROWS)
        except Exception as exc:
            supply_err = f"투자자 조회 실패: {exc}"

        est, est_err = None, ""
        if supply is not None and not supply.empty and bool(supply["provisional"].iloc[-1]):
            _throttle()
            try:
                est = load_intraday_estimate(host, stock_code)
            except Exception as exc:
                est_err = str(exc) or exc.__class__.__name__

        flows = evaluate_supply(
            supply, est, return_pct=opp.return_pct, falling=_falling(daily), supply_err=supply_err, est_err=est_err
        )
        opp.supply_line = flows.windows.line if flows.windows else ""
        sector = get_stock_sector(host, stock_code)
        change = stock_change(daily)
        if sector is not None and change is not None:
            opp.sector_line = sell_line(sector, sell_relation(sector, change))
        opp.profit = evaluate_profit_track(daily, daily_err, opp.price, opp.avg_price) + flows.profit
        opp.risk = evaluate_risk_track(daily, daily_err, flows, opp.price, opp.avg_price, market, sector)
        opp.risk.append(signal_weight(weight_bp, opp.risk))
        if not any(s.available for s in opp.signals if s.key not in ("market", "weight")):
            opp.error = "수급·차트 데이터를 모두 조회하지 못했습니다"
        elif news is not None:
            opp.risk.append(signal_news(news))
        if not opp.error:
            _apply_exit_rules(opp, daily)
    except Exception as exc:
        opp.error = f"진단 오류: {exc}"
    return opp


def apply_event_exit(
    opp: SellOpportunity,
    news: NewsScore | None,
    *,
    now=None,
    supply_100: int | None = None,
) -> None:
    """재료 소멸·트래픽 피크후 수급약화 → exit_thirds/3 비중 축소 시드.

    open_guard 중·hard_floor 미이탈이면 유예(event_exit_deferred만 기록, pending 미시드).
    승인(y) 후 매도는 기존 auto sell 대기 큐가 맡는다.
    """
    from trading.event_driven_analyzer import sell_on_news_reason
    from trading.exit_policy import event_exit_thirds, sell_on_news_should_defer
    from utils.settings import get_event_driven

    if opp.error or news is None:
        return
    reason = sell_on_news_reason(news, supply_100=supply_100)
    if not reason:
        return
    thirds = event_exit_thirds(get_event_driven())
    if sell_on_news_should_defer(opp.return_pct, now=now):
        opp.event_exit_deferred = f"{reason} · open_guard 유예(하한 미이탈)"
        opp.risk.append(SellSignal(
            "event_exit_defer", "risk", "", "재료 소멸 유예", 0, None,
            opp.event_exit_deferred,
            f"{reason} → Sell on News {thirds}/3 예정이나 open_guard 중 하한 미이탈로 유예",
            note=True,
        ))
        return
    opp.event_exit = reason
    opp.event_exit_thirds = thirds
    opp.risk.append(SellSignal(
        "event_exit", "risk", "", "재료 소멸", 0, None,
        f"{reason} → Sell on News, 비중 축소 {thirds}/3",
        f"{reason} (event_driven) → exit_thirds={thirds}/3 매도",
        note=True,
    ))


def _apply_exit_rules(opp: SellOpportunity, daily: pd.DataFrame | None) -> None:
    """손실 구간 2/3 · 시간 손절 판정 (점수에는 더하지 않고 0점 판정 노트로 요약에 표시)."""
    from trading.exit_policy import holding_days
    from utils.settings import get_auto_sell_settings

    cfg = get_auto_sell_settings()
    opp.loss_zone_pct = cfg["loss_zone_pct"]
    ret = opp.return_pct
    if opp.loss_zone:
        opp.risk.append(SellSignal(
            "loss_zone", "risk", "", "손실 구간", 0, None,
            f"수익률 {ret:+.1f}% ≤ {opp.loss_zone_pct:g}% · 위험 {opp.risk_score}점 → 1/3 대신 누적 2/3 매도",
            f"수익률 {ret:+.1f}% / 기준 {opp.loss_zone_pct:g}% · 위험 {opp.risk_score}점 ≥ {WATCH}", note=True,
        ))
    opp.held_days = holding_days(opp.name)
    ma20 = None
    if daily is not None and len(daily) >= 20:
        ma20 = float(daily["close"].astype(float).tail(20).mean())
    days, max_ret = cfg["time_stop_days"], cfg["time_stop_max_return_pct"]
    below = ma20 is not None and opp.price < ma20
    opp.time_stop = (
        opp.held_days is not None and opp.held_days >= days and ret is not None and ret < max_ret and below
    )
    held = f"{opp.held_days}영업일" if opp.held_days is not None else "보유일 미확인(체결 로그 없음)"
    ma = f"MA20 {ma20:,.0f}원 {'아래' if below else '위'}" if ma20 is not None else "MA20 계산 불가"
    ret_text = f"{ret:+.1f}%" if ret is not None else "수익률 없음"
    opp.risk.append(SellSignal(
        "time_stop", "risk", "", "시간 손절", 0, None,
        f"{held} 보유 · {ret_text} < +{max_ret:g}% · {ma} → 비중 축소" if opp.time_stop else "",
        f"보유 {held} (기준 {days}일↑) · {ret_text} (기준 +{max_ret:g}% 미만) · {ma}",
        note=opp.time_stop,
    ))


def sell_score_map(opportunities: list[SellOpportunity]) -> dict[str, int]:
    """교체 매매용 {종목코드: 매도 top_score}."""
    return {o.code: int(o.top_score) for o in opportunities if o.code and not o.error}


def propose_swaps_from_sell(
    opportunities: list[SellOpportunity],
    buy_candidates: list[dict],
    *,
    portfolio=None,
    held_scores: dict[str, int] | None = None,
    host: str | None = None,
):
    """매도 진단 결과 + 신규 매수 후보 → 교체 매매 제안."""
    from trading.portfolio_advisor import propose_swap_candidates
    from trading.swap_rebalance import HeldRow, propose_rebalance_swaps

    scores = sell_score_map(opportunities)
    if portfolio is not None:
        return propose_swap_candidates(
            portfolio,
            buy_candidates,
            sell_scores=scores,
            held_scores=held_scores,
            host=host,
        )
    holdings = [
        HeldRow(
            code=o.code,
            name=o.name or o.code,
            sell_score=int(o.top_score),
            held_score=int((held_scores or {}).get(o.code, 0)),
        )
        for o in opportunities
        if o.code and not o.error
    ]
    from trading.swap_rebalance import BuyRow

    buys = [
        BuyRow(
            code=str(b.get("code") or ""),
            name=str(b.get("name") or ""),
            buy_score=int(b.get("buy_score", b.get("score", b.get("total", 0))) or 0),
        )
        for b in buy_candidates
        if b.get("code")
    ]
    return propose_rebalance_swaps(holdings, buys)
