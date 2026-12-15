"""
시황 분석 — KOSPI(업종 001)·KOSDAQ(업종 101) 지수 추세·모멘텀 + 가중 합산 수급 → Market Score (-30 ~ +30).

  추세 (ka20006 업종일봉) — score_trend()
    지수 ≥ MA20 → +10
    지수 < MA20 · 이격 ≤ −10% · 당일 ≥ +2.0% → 0 (과매도 강한 반등)
    지수 < MA20 · 이격 ≤ −10% · 당일 ≥ +1.5% → −5 (과매도 반등)
    그 외 지수 < MA20 → −15
    MA5 가 MA20 아래 2% 이내·상승 중(골든크로스 임박) → +5 가산

  수급 (ka10051) — score_supply()
    Net = 외인×1.2 + 기관×1.0 (억원)
    >+5000 → +10 · +1000~+5000 → +5 · −1000~+1000 → 0 · −5000~−1000 → −5 · <−5000 → −10

  Market Score = 추세 + 수급 (±30 으로 제한)

  상태: Strong Bull (≥ +20) · Neutral (0 ~ +19) · Bear (-1 ~ -29)
        · Panic (≤ -30, 또는 지수 당일 등락률 ≤ -3% 급락)

  Panic 성격 (PanicProfile, Panic 시장만 계산 — 지수 일봉·ka10051 재사용, 과거일 수급은 프로세스 동안 캐시)
    🧯 투매형   : 지수 당일 ≤ -3% · 거래대금 ≥ 20일 평균 × 1.5 · MA20 이격 ≤ -8% · RSI(14) ≤ 25 · 5일 누적 ≤ -8% 중 2개 이상
    🧱 추세 붕괴: 지수 < MA60 & MA20 < MA60 + 외인·기관 최근 5거래일 중 4일 이상 동반 순매도
    ⚖️ 혼합형   : 그 외 · 🌱 진정 신호(장중): 저가 대비 +1.5% 반등 · 외인 또는 기관 당일 순매수 전환
    1주일 흐름 : ⚡ 단발성 급락(직전 4일 ≥ -2%) +10 / 📉 며칠 하락 후 폭락(5일 ≤ -8% + 거래대금 폭증 = 투매 클라이맥스) +10
                / 🔁 연쇄 폭락(5일 중 -3% 급락 2회↑) -10 / 🐌 급락 없는 연속 하락(4/5일 하락) -10
                · 5일 누적 ≤ -8% 는 투매 신호에도 포함 (투매형 = 5개 중 2개 이상)
    반등 점수 = 투매 신호 × 20 + 진정 신호 × 10 + 1주일 흐름 − 추세 붕괴 15 − 동반 매도 15 (0~100)

사용처
  recm(차트·종합) 총점 += 소속 시장 Market Score, Panic 이면 총점 50점 상한
  auto buy   Bear → 매수 비중 50% · Panic → 일반 매수 차단 + 패닉 추매 검토 (auto_buy.panic_mode, trading/panic_review.py)
  auto sell  Bear·Panic → 위험 트랙 +20, Panic 은 위험 점수 최소 50(비중 축소 구간)

REST TR 은 요청마다 응답이 바로 돌아오는 동기 호출이라 종목 TR 과 응답이 섞이지 않는다.
여러 작업(auto buy·auto sell·recm)이 동시에 불러도 지수 TR 을 한 번만 보내도록 잠금 + 60초 캐시를 둔다.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

import pandas as pd

from api.ka10051 import fn_ka10051
from api.ka20006 import INDS_KOSDAQ, INDS_KOSPI, fetch_index_daily
from utils import config_loader
from utils.formatters import to_float
from utils.indicators import rsi
from utils.stock_lookup import lookup_stock_meta
from utils.tg_format import esc, fold

TREND_UP_PTS = 10
TREND_DOWN_PTS = -15
TREND_REBOUND_STRONG_PTS = 0  # 과매도 + 강한 당일 반등
TREND_REBOUND_MILD_PTS = -5  # 과매도 + 완만한 당일 반등
TREND_GC_NEAR_PTS = 5  # MA5→MA20 골든크로스 임박 가산
OVERSOLD_GAP_PCT = -10.0  # MA20 이격 이 이하면 과매도
REBOUND_PCT = 1.5  # 과매도 반등 인정 최소 당일 등락률(%)
STRONG_REBOUND_PCT = 2.0  # 강한 반등 → 페널티 0
GC_NEAR_PCT = 2.0  # MA5 가 MA20 아래 이 이내(%) 이면 임박

# 가중 합산 수급 (억원)
FOREIGN_FLOW_WEIGHT = 1.2
INST_FLOW_WEIGHT = 1.0
SUPPLY_STRONG_ABS = 5_000
SUPPLY_MILD_ABS = 1_000
FLOW_STRONG_BUY_PTS = 10
FLOW_MILD_BUY_PTS = 5
FLOW_MILD_SELL_PTS = -5
FLOW_STRONG_SELL_PTS = -10
# 하위 호환(해외 거래량 대체·구 코드): 강한 매수/매도 상한에 맞춤
FLOW_BUY_PTS = FLOW_STRONG_BUY_PTS
FLOW_SELL_PTS = FLOW_STRONG_SELL_PTS

SCORE_LIMIT = 30
STRONG_BULL_MIN = 20
PANIC_MAX = -30
PANIC_DROP_PCT = -3.0
PANIC_TOTAL_CAP = 50  # recm 총점 상한
BUY_BEAR_RATIO = 0.9  # Bear 시 종목 배정 비중(1.0=축소 없음). 약세장 저가 매수 여력 확보
SELL_RISK_PTS = 20
SELL_PANIC_FLOOR = 50

CAP_VALUE_RATIO = 1.5  # 투매형: 거래대금 ≥ 직전 20일 평균 × 1.5
CAP_GAP_PCT = -8.0  # 투매형: MA20 이격도
CAP_RSI = 25.0
CAP_MIN_HITS = 2
STRUCT_SELL_DAYS = 4  # 추세 붕괴: 최근 FLOW_LOOKBACK_DAYS 거래일 중 외인·기관 동반 순매도 일수
FLOW_LOOKBACK_DAYS = 5
CALM_REBOUND_PCT = 1.5  # 진정: 당일 저가 대비 반등
REBOUND_HIT_PTS = 20
REBOUND_CALM_PTS = 10
REBOUND_BROKEN_PTS = -15
# 1주일(5거래일) 흐름 — 하루짜리 패닉인지, 며칠 하락하다 폭락했는지
WEEK_DAYS = 5
WEEK_CASCADE_PCT = -8.0  # 5일 누적 ≤ -8% → 투매 신호 (며칠 하락 끝의 폭락)
WEEK_SHOCK_PRIOR_PCT = -2.0  # 직전 4일 누적 ≥ -2% 에서 당일 급락 → 단발성 급락
WEEK_REPEAT_DAYS = 2  # 5일 중 -3% 이하 급락일 ≥ 2 → 연쇄 폭락
WEEK_GRIND_DAYS = 4  # 급락 없이 5일 중 4일 이상 하락 → 투매 미완료
WEEK_SHOCK_PTS = 10
WEEK_CLIMAX_PTS = 10  # 며칠 하락 + 당일 거래대금 폭증 = 투매 클라이맥스
WEEK_REPEAT_PTS = -10
WEEK_GRIND_PTS = -10

# 위 값은 코드 기본값 — config/data/scoring_params.json 의 market_analyzer 섹션이 덮어쓴다 (params · setparam 으로 무중단 변경)
PARAM_KEYS = (
    "TREND_UP_PTS", "TREND_DOWN_PTS", "TREND_REBOUND_STRONG_PTS", "TREND_REBOUND_MILD_PTS", "TREND_GC_NEAR_PTS",
    "OVERSOLD_GAP_PCT", "REBOUND_PCT", "STRONG_REBOUND_PCT", "GC_NEAR_PCT",
    "FOREIGN_FLOW_WEIGHT", "INST_FLOW_WEIGHT", "SUPPLY_STRONG_ABS", "SUPPLY_MILD_ABS",
    "FLOW_STRONG_BUY_PTS", "FLOW_MILD_BUY_PTS", "FLOW_MILD_SELL_PTS", "FLOW_STRONG_SELL_PTS",
    "SCORE_LIMIT", "STRONG_BULL_MIN", "PANIC_MAX", "PANIC_DROP_PCT", "PANIC_TOTAL_CAP",
    "BUY_BEAR_RATIO", "SELL_RISK_PTS", "SELL_PANIC_FLOOR",
    "CAP_VALUE_RATIO", "CAP_GAP_PCT", "CAP_RSI", "CAP_MIN_HITS", "STRUCT_SELL_DAYS", "FLOW_LOOKBACK_DAYS",
    "CALM_REBOUND_PCT", "REBOUND_HIT_PTS", "REBOUND_CALM_PTS", "REBOUND_BROKEN_PTS",
    "WEEK_DAYS", "WEEK_CASCADE_PCT", "WEEK_SHOCK_PRIOR_PCT", "WEEK_REPEAT_DAYS", "WEEK_GRIND_DAYS",
    "WEEK_SHOCK_PTS", "WEEK_CLIMAX_PTS", "WEEK_REPEAT_PTS", "WEEK_GRIND_PTS",
)


def _derive_params(g: dict) -> None:
    g["FLOW_BUY_PTS"] = g["FLOW_STRONG_BUY_PTS"]
    g["FLOW_SELL_PTS"] = g["FLOW_STRONG_SELL_PTS"]


PARAMS = config_loader.bind("market_analyzer", globals(), PARAM_KEYS, derive=_derive_params)

CACHE_SEC = 60
_FETCH_ROWS = 70  # MA60 + 20일 평균 거래대금
_PROFILE_MIN_ROWS = 61
_MARKETS = {"0": ("KOSPI", "코스피", INDS_KOSPI, "0"), "10": ("KOSDAQ", "코스닥", INDS_KOSDAQ, "1")}
_ICONS = {"Strong Bull": "", "Neutral": "", "Bear": "", "Panic": ""}  # 리포트는 텍스트만 사용
_PROFILE_TITLES = {
    "capitulation": "투매형 패닉",
    "structural": "추세 붕괴형 패닉",
    "mixed": "혼합형 패닉",
    "unknown": "패닉 성격 판정 불가",
}


@dataclass
class PanicProfile:
    """Panic 시장 성격. kind: capitulation(투매·반등 기회) / structural(추세 붕괴·회피) / mixed / unknown(판정 불가)."""

    kind: str
    rebound_score: int = 0
    evidence: list[str] = field(default_factory=list)  # 충족한 신호 (수치 포함)
    checks: list[str] = field(default_factory=list)  # 전 항목 판정 근거 (미충족 포함)
    pattern: str = "none"  # 1주일 흐름: shock(단발성) / cascade(며칠 하락 후 폭락) / repeat(연쇄 폭락) / grind / none
    pattern_text: str = ""  # '⚡ 단발성 급락 (직전 4일 +0.8%)'
    week_ret: float | None = None  # 지수 5거래일 누적 등락률

    @property
    def title(self) -> str:
        return _PROFILE_TITLES[self.kind]

    @property
    def headline(self) -> str:
        if self.kind == "unknown":
            return self.title
        week = f" · {self.pattern_text}" if self.pattern_text else ""
        return f"{self.title} (반등 점수 {self.rebound_score}/100){week}"

    @property
    def evidence_text(self) -> str:
        return " · ".join(self.evidence) if self.evidence else "충족 신호 없음"


@dataclass
class MarketStatus:
    market: str  # "0" KOSPI / "10" KOSDAQ
    name: str
    kr_name: str
    close: float = 0.0
    ma5: float = 0.0
    ma20: float = 0.0
    change_pct: float = 0.0
    foreign: int | None = None  # 억원
    institution: int | None = None
    net_supply: float | None = None  # 외인×1.2 + 기관 (억원)
    trend_pts: int = 0
    flow_pts: int = 0
    trend_note: str = ""  # 추세 판정 근거 한 줄
    flow_note: str = ""  # 수급 판정 근거 한 줄
    flow_error: str = ""
    lines: list[str] = field(default_factory=list)
    frame: pd.DataFrame | None = field(default=None, repr=False)  # 지수 일봉 date·close·high·low·value (과거→최신)
    panic_profile: PanicProfile | None = None  # Panic 시장만

    @property
    def score(self) -> int:
        return max(-SCORE_LIMIT, min(SCORE_LIMIT, self.trend_pts + self.flow_pts))

    @property
    def crash(self) -> bool:
        return self.change_pct <= PANIC_DROP_PCT

    @property
    def state(self) -> str:
        if self.score <= PANIC_MAX or self.crash:
            return "Panic"
        if self.score >= STRONG_BULL_MIN:
            return "Strong Bull"
        return "Neutral" if self.score >= 0 else "Bear"

    @property
    def icon(self) -> str:
        return _ICONS.get(self.state, "")

    @property
    def panic(self) -> bool:
        return self.state == "Panic"

    @property
    def risky(self) -> bool:
        return self.state in ("Bear", "Panic")

    @property
    def above_ma20(self) -> bool:
        return self.close >= self.ma20

    @property
    def gap_pct(self) -> float:
        """종가의 MA20 이격도(%)."""
        return (self.close / self.ma20 - 1) * 100 if self.ma20 else 0.0

    @property
    def flow_text(self) -> str:
        """가중 넷매수 요약 — 괄호 중첩 최소화."""
        if self.foreign is None or self.institution is None:
            return "수급 조회 실패"
        if self.net_supply is not None:
            return (
                f"가중 넷매수 {self.net_supply:+,.0f}억 "
                f"(외인 {self.foreign:+,} / 기관 {self.institution:+,})"
            )
        return f"외인 {self.foreign:+,}억 / 기관 {self.institution:+,}억"

    @property
    def trend_brief(self) -> str:
        """추세 근거 — 점수 화살표(→ +N) 제거, MA5 하회 보강."""
        import re

        raw = self.trend_note or (
            "지수 MA20 지지" if self.above_ma20 else "지수 MA20 이탈"
        )
        text = re.sub(r"\s*→\s*[+\-]?\d+", "", raw).strip(" ·")
        text = text.replace(" · ", ", ")
        if self.close and self.ma5 and self.close < self.ma5 and "MA5" not in text:
            text = f"{text}, 단기 MA5 하회" if text else "단기 MA5 하회"
        if self.crash:
            text = f"{text}, 당일 {self.change_pct:+.1f}% 급락"
        return text or f"추세 {self.trend_pts:+d}"

    @property
    def brief(self) -> str:
        """한 줄 요약: '과매도 반등, 가중 넷매수 -2,474억'."""
        return f"{self.trend_brief}, {self.flow_text}"


# ---------------------------------------------------------------------------
# 수집·채점
# ---------------------------------------------------------------------------


def weighted_net_supply(foreign: int | float, institution: int | float) -> float:
    """외인×1.2 + 기관×1.0 (억원)."""
    return float(foreign) * FOREIGN_FLOW_WEIGHT + float(institution) * INST_FLOW_WEIGHT


def score_supply(foreign: int | float, institution: int | float) -> tuple[int, float, str]:
    """가중 합산 수급 → (점수, Net_Supply, 근거)."""
    net = weighted_net_supply(foreign, institution)
    strong = f"{SUPPLY_STRONG_ABS:,}"
    mild = f"{SUPPLY_MILD_ABS:,}"
    if net > SUPPLY_STRONG_ABS:
        pts = FLOW_STRONG_BUY_PTS
        band = f">+{strong}"
    elif net > SUPPLY_MILD_ABS:
        pts = FLOW_MILD_BUY_PTS
        band = f"+{mild}~+{strong}"
    elif net >= -SUPPLY_MILD_ABS:
        pts = 0
        band = f"±{mild}"
    elif net >= -SUPPLY_STRONG_ABS:
        pts = FLOW_MILD_SELL_PTS
        band = f"-{strong}~-{mild}"
    else:
        pts = FLOW_STRONG_SELL_PTS
        band = f"<-{strong}"
    note = (
        f"가중 넷매수 {net:+,.0f}억 (외인 {foreign:+,} / 기관 {institution:+,})"
        f", 구간 {band} → {pts:+d}"
    )
    return pts, net, note


def score_trend(
    close: float,
    ma5: float,
    ma20: float,
    change_pct: float,
    *,
    prev_ma5: float | None = None,
) -> tuple[int, str]:
    """MA20·이격·당일 등락·MA5 골든크로스 임박 → (추세 점수, 근거)."""
    if ma20 <= 0:
        return 0, "MA20 없음 → 추세 0"
    gap = (close / ma20 - 1) * 100
    parts: list[str] = []
    if close >= ma20:
        base = TREND_UP_PTS
        parts.append(f"지수 ≥ MA20 (이격 {gap:+.1f}%) → {base:+d}")
    elif gap <= OVERSOLD_GAP_PCT and change_pct >= STRONG_REBOUND_PCT:
        base = TREND_REBOUND_STRONG_PTS
        parts.append(
            f"과매도 강한 반등 (이격 {gap:+.1f}% ≤ {OVERSOLD_GAP_PCT:g}% · 당일 {change_pct:+.2f}% ≥ {STRONG_REBOUND_PCT:g}%) → {base:+d}"
        )
    elif gap <= OVERSOLD_GAP_PCT and change_pct >= REBOUND_PCT:
        base = TREND_REBOUND_MILD_PTS
        parts.append(
            f"과매도 반등 (이격 {gap:+.1f}% ≤ {OVERSOLD_GAP_PCT:g}% · 당일 {change_pct:+.2f}% ≥ {REBOUND_PCT:g}%) → {base:+d}"
        )
    else:
        base = TREND_DOWN_PTS
        parts.append(f"하락 추세 지속 (이격 {gap:+.1f}% · 당일 {change_pct:+.2f}%) → {base:+d}")

    bonus = 0
    if close < ma20 and ma5 > 0 and ma5 < ma20:
        near = (ma20 - ma5) / ma20 * 100
        rising = prev_ma5 is None or ma5 > prev_ma5
        if near <= GC_NEAR_PCT and rising:
            bonus = TREND_GC_NEAR_PTS
            parts.append(f"MA5→MA20 골든크로스 임박 (이격 {near:.1f}% · MA5 상승) → {bonus:+d}")
    total = base + bonus
    return total, " · ".join(parts)


def index_frame(host: str, inds_cd: str, min_rows: int = _FETCH_ROWS) -> pd.DataFrame:
    """ka20006 지수 일봉 → date·close·high·low·value(거래대금 백만원), 과거→최신."""
    rows = fetch_index_daily(host, inds_cd, min_rows)
    frame = pd.DataFrame(
        [
            {
                "date": str(r.get("dt", "")),
                "close": abs(to_float(r.get("cur_prc"))) / 100,
                "high": abs(to_float(r.get("high_pric"))) / 100,
                "low": abs(to_float(r.get("low_pric"))) / 100,
                "value": abs(to_float(r.get("trde_prica"))),
            }
            for r in rows
            if r.get("dt")
        ]
    )
    if frame.empty:
        return frame
    return frame.drop_duplicates("date").sort_values("date").reset_index(drop=True)


def _prev_ma5(closes: pd.Series) -> float | None:
    """직전 거래일 기준 MA5 (골든크로스 임박·상승 판정용)."""
    if len(closes) < 6:
        return None
    return float(closes.iloc[-6:-1].mean())


def _load_index(host: str, st: MarketStatus, inds_cd: str) -> None:
    frame = index_frame(host, inds_cd)
    closes = frame["close"] if not frame.empty else pd.Series(dtype=float)
    if len(closes) < 21:
        raise RuntimeError(f"지수 일봉 {len(closes)}개 (21개 이상 필요)")
    st.frame = frame
    st.close = float(closes.iloc[-1])
    st.ma5 = float(closes.tail(5).mean())
    st.ma20 = float(closes.tail(20).mean())
    st.change_pct = (st.close / float(closes.iloc[-2]) - 1) * 100
    st.trend_pts, st.trend_note = score_trend(
        st.close, st.ma5, st.ma20, st.change_pct, prev_ma5=_prev_ma5(closes)
    )


def _market_flow(host: str, mrkt_tp: str, inds_cd: str, base_dt: str = "") -> tuple[int, int]:
    """시장 종합 행 (외국인, 기관) 순매수 억원. base_dt 비우면 당일."""
    body = fn_ka10051(host, mrkt_tp, base_dt=base_dt)
    if body.get("return_code") not in (0, "0", None):
        raise RuntimeError(body.get("return_msg") or "ka10051 조회 실패")
    row = next((r for r in body.get("inds_netprps") or [] if str(r.get("inds_cd", "")).split("_")[0] == inds_cd), None)
    if row is None:
        raise RuntimeError(f"업종 {inds_cd} 종합 행 없음")
    return int(to_float(row.get("frgnr_netprps"))), int(to_float(row.get("orgn_netprps")))


_past_flows: dict[tuple[str, str], tuple[int, int]] = {}
_past_lock = threading.Lock()


def past_market_flow(host: str, mrkt_tp: str, inds_cd: str, base_dt: str) -> tuple[int, int]:
    """마감된 과거일 시장 수급 — 값이 바뀌지 않으므로 프로세스 동안 캐시."""
    key = (inds_cd, base_dt)
    with _past_lock:
        if key in _past_flows:
            return _past_flows[key]
    flow = _market_flow(host, mrkt_tp, inds_cd, base_dt)
    with _past_lock:
        _past_flows[key] = flow
    return flow


def _load_flow(host: str, st: MarketStatus, mrkt_tp: str, inds_cd: str) -> None:
    st.foreign, st.institution = _market_flow(host, mrkt_tp, inds_cd)
    st.flow_pts, st.net_supply, st.flow_note = score_supply(st.foreign, st.institution)


def week_pattern(close: pd.Series, value_climax: bool) -> tuple[str, str, int, float | None]:
    """
    최근 5거래일 흐름 → (pattern, 설명, 반등 점수 가감, 5일 누적 %).
      repeat  : 5일 중 -3% 이하 급락 2회↑ — 연쇄 폭락 진행 (-10)
      shock   : 직전 4일 누적 ≥ -2% 에서 당일 급락 — 하루짜리 패닉 (+10)
      cascade : 며칠 하락 끝에 당일 폭락 — 5일 누적 ≤ -8% + 거래대금 폭증이면 투매 클라이맥스 (+10)
      grind   : 당일 급락 없이 5일 중 4일↑ 하락 — 투매 미완료, 하락 지속 (-10)
    """
    if len(close) < WEEK_DAYS + 1:
        return "none", "", 0, None
    tail = close.iloc[-(WEEK_DAYS + 1):].astype(float)
    chg = (tail.pct_change() * 100).iloc[1:]
    week = (float(tail.iloc[-1]) / float(tail.iloc[0]) - 1) * 100
    prior = (float(tail.iloc[-2]) / float(tail.iloc[0]) - 1) * 100
    today = float(chg.iloc[-1])
    crashes = int((chg <= PANIC_DROP_PCT).sum())
    downs = int((chg < 0).sum())
    run = 0
    for c in reversed(chg.iloc[:-1].tolist()):
        if c >= 0:
            break
        run += 1
    if crashes >= WEEK_REPEAT_DAYS:
        return "repeat", f"연쇄 폭락 (5일 중 {PANIC_DROP_PCT:g}% 이하 {crashes}회 · 누적 {week:+.1f}%)", WEEK_REPEAT_PTS, week
    if today <= PANIC_DROP_PCT and prior >= WEEK_SHOCK_PRIOR_PCT:
        return "shock", f"단발성 급락 (직전 4일 {prior:+.1f}% → 당일 {today:+.1f}%)", WEEK_SHOCK_PTS, week
    if today <= PANIC_DROP_PCT:
        climax = week <= WEEK_CASCADE_PCT and value_climax
        text = f"{run}일 하락 후 폭락 (직전 4일 {prior:+.1f}% · 5일 누적 {week:+.1f}%)"
        return "cascade", text + (" · 투매 클라이맥스" if climax else ""), WEEK_CLIMAX_PTS if climax else 0, week
    if downs >= WEEK_GRIND_DAYS:
        return "grind", f"급락 없는 연속 하락 ({downs}/{WEEK_DAYS}일 하락 · 누적 {week:+.1f}%)", WEEK_GRIND_PTS, week
    return "none", f"5일 누적 {week:+.1f}%", 0, week


def build_panic_profile(
    frame: pd.DataFrame | None,
    flows: list[tuple[int, int]] | None,
    *,
    live: bool = False,
    today_flow: tuple[int, int] | None = None,
) -> PanicProfile:
    """
    frame: 지수 일봉(과거→최신, 마지막 행 = 판정일). flows: 판정일 포함 최근 FLOW_LOOKBACK_DAYS 거래일
    (외인, 기관) 순매수 — None 이면 조회 실패로 보고 '동반 매도'로 보수적으로 간주한다.
    live: 장중이면 거래대금을 마감 기준으로 환산하고 진정 신호(저가 대비 반등·당일 순매수 전환)를 반영.
    """
    if frame is None or len(frame) < _PROFILE_MIN_ROWS:
        rows = 0 if frame is None else len(frame)
        return PanicProfile("unknown", checks=[f"지수 일봉 {rows}개 (MA60·20일 거래대금에 {_PROFILE_MIN_ROWS}개 필요)"])
    from trading.recm_scoring import intraday_volume_factor

    close = frame["close"].astype(float)
    value = frame["value"].astype(float)
    last, prev = float(close.iloc[-1]), float(close.iloc[-2])
    ma20 = float(close.rolling(20).mean().iloc[-1])
    ma60 = float(close.rolling(60).mean().iloc[-1])
    change = (last / prev - 1) * 100 if prev else 0.0
    today_value = float(value.iloc[-1])
    if live:
        today_value /= intraday_volume_factor(str(frame["date"].iloc[-1]))
    avg_value = float(value.iloc[-21:-1].mean())
    ratio = today_value / avg_value if avg_value > 0 else 0.0
    gap = (last / ma20 - 1) * 100 if ma20 else 0.0
    rsi_val = rsi(close, 14).iloc[-1]
    rsi_ok = not pd.isna(rsi_val)
    pattern, pattern_text, week_pts, week = week_pattern(close, ratio >= CAP_VALUE_RATIO)

    caps = [
        (change <= PANIC_DROP_PCT, f"지수 {change:+.1f}%", f"지수 당일 {change:+.2f}% (≤ {PANIC_DROP_PCT:g}%)"),
        (
            ratio >= CAP_VALUE_RATIO,
            f"거래대금 20일 평균 {ratio:.1f}배",
            f"거래대금 20일 평균 대비 {ratio:.2f}배{' (장중 환산)' if live else ''} (≥ {CAP_VALUE_RATIO:g}배)",
        ),
        (gap <= CAP_GAP_PCT, f"MA20 이격 {gap:+.1f}%", f"MA20 이격 {gap:+.1f}% (≤ {CAP_GAP_PCT:g}%)"),
        (
            rsi_ok and float(rsi_val) <= CAP_RSI,
            f"RSI {float(rsi_val):.0f}" if rsi_ok else "RSI -",
            f"RSI(14) {float(rsi_val):.1f} (≤ {CAP_RSI:g})" if rsi_ok else "RSI(14) 계산 불가",
        ),
        (
            week is not None and week <= WEEK_CASCADE_PCT,
            f"5일 누적 {week:+.1f}%" if week is not None else "5일 누적 -",
            f"{WEEK_DAYS}거래일 누적 {week:+.2f}% (≤ {WEEK_CASCADE_PCT:g}%)" if week is not None else "5일 누적 계산 불가",
        ),
    ]
    hits = sum(1 for ok, _, _ in caps if ok)

    broken = last < ma60 and ma20 < ma60
    sell_days = None if flows is None or len(flows) < FLOW_LOOKBACK_DAYS else sum(
        1 for f, o in flows[-FLOW_LOOKBACK_DAYS:] if f < 0 and o < 0
    )
    sell_streak = sell_days is None or sell_days >= STRUCT_SELL_DAYS
    flow_check = (
        "외인·기관 수급 이력 조회 실패 → 동반 매도로 간주"
        if sell_days is None
        else f"외인·기관 동반 순매도 {sell_days}/{FLOW_LOOKBACK_DAYS}일 (≥ {STRUCT_SELL_DAYS}일)"
    )

    calms: list[tuple[bool, str, str]] = []
    if live:
        low = float(frame["low"].iloc[-1])
        rebound = (last / low - 1) * 100 if low > 0 else 0.0
        calms.append(
            (rebound >= CALM_REBOUND_PCT, f"저가 대비 {rebound:+.1f}% 반등", f"당일 저가 대비 {rebound:+.2f}% (≥ +{CALM_REBOUND_PCT:g}%)")
        )
        if today_flow is not None:
            f, o = today_flow
            turn = f > 0 or o > 0
            who = "외인" if f > 0 else "기관"
            calms.append(
                (turn, f"{who} 당일 순매수 전환", f"당일 외인 {f:+,}억 · 기관 {o:+,}억 (한쪽 이상 순매수)")
            )
    calm_hits = sum(1 for ok, _, _ in calms if ok)

    score = hits * REBOUND_HIT_PTS + calm_hits * REBOUND_CALM_PTS + week_pts
    score += REBOUND_BROKEN_PTS * (int(broken) + int(sell_streak))
    score = max(0, min(100, score))
    if broken and sell_streak:
        kind = "structural"
    elif hits >= CAP_MIN_HITS:
        kind = "capitulation"
    else:
        kind = "mixed"

    evidence = [short for ok, short, _ in caps + calms if ok]
    if broken:
        evidence.append("지수 < MA60 · MA20 < MA60")
    if sell_streak:
        evidence.append("수급 이력 없음(동반 매도 간주)" if sell_days is None else f"외인·기관 {sell_days}/{FLOW_LOOKBACK_DAYS}일 동반 매도")
    mark = lambda ok: "[OK]" if ok else "[--]"  # noqa: E731
    checks = [f"{mark(ok)} 투매: {long}" for ok, _, long in caps]
    checks.append(f"{mark(broken)} 추세: 지수 {last:,.2f} · MA20 {ma20:,.2f} · MA60 {ma60:,.2f} (지수·MA20 < MA60)")
    checks.append(f"{mark(sell_streak)} 수급: {flow_check}")
    checks += [f"{mark(ok)} 진정: {long}" for ok, _, long in calms]
    if not live:
        checks.append("[--] 진정 신호: 장중에만 판정")
    if pattern_text:
        checks.append(f"{mark(week_pts > 0)} 1주일 흐름: {pattern_text} → {week_pts:+d}")
    checks.append(
        f"반등 점수 = 투매 {hits}×{REBOUND_HIT_PTS} + 진정 {calm_hits}×{REBOUND_CALM_PTS}"
        f" {week_pts:+d}(1주일) {REBOUND_BROKEN_PTS * (int(broken) + int(sell_streak)):+d} → {score}"
    )
    return PanicProfile(kind, score, evidence, checks, pattern, pattern_text, week)


def _recent_flows(host: str, st: MarketStatus, mrkt_tp: str, inds_cd: str, today: str) -> list[tuple[int, int]]:
    dates = st.frame["date"].tail(FLOW_LOOKBACK_DAYS).tolist()
    flows: list[tuple[int, int]] = []
    for dt in dates:
        if dt == today:
            if st.flow_error or st.foreign is None or st.institution is None:
                raise RuntimeError(f"당일 수급 조회 실패 ({st.flow_error})")
            flows.append((st.foreign, st.institution))
        else:
            flows.append(past_market_flow(host, mrkt_tp, inds_cd, dt))
    return flows


def _panic_profile(host: str, st: MarketStatus, mrkt_tp: str, inds_cd: str) -> PanicProfile:
    from utils.market_hours import is_market_open

    today = time.strftime("%Y%m%d")
    try:
        flows = _recent_flows(host, st, mrkt_tp, inds_cd, today)
    except Exception as exc:
        print(f"[market] {st.name} 최근 {FLOW_LOOKBACK_DAYS}일 수급 조회 실패: {exc}", flush=True)
        flows = None
    live = is_market_open() and str(st.frame["date"].iloc[-1]) == today
    today_flow = None if st.flow_error or st.foreign is None else (st.foreign, st.institution or 0)
    try:
        return build_panic_profile(st.frame, flows, live=live, today_flow=today_flow)
    except Exception as exc:
        return PanicProfile("unknown", checks=[f"패닉 성격 계산 실패: {exc}"])


def _detail(st: MarketStatus) -> list[str]:
    lines = [
        f"[{st.name}] {st.state} · Market Score {st.score:+d}",
        f"- 지수 {st.close:,.2f} ({st.change_pct:+.2f}%) · MA5 {st.ma5:,.2f} · MA20 {st.ma20:,.2f}"
        f" (이격 {st.gap_pct:+.1f}%)",
        f"- 추세: {st.trend_note or f'{st.trend_pts:+d}'}"
        + (" · 지수 < MA5 단기 이탈" if st.close < st.ma5 else ""),
    ]
    if st.flow_error:
        lines.append(f"- 수급: 조회 실패 ({st.flow_error}) → 0")
    else:
        lines.append(f"- 수급: {st.flow_note or st.flow_text + f' → {st.flow_pts:+d}'}")
    raw = st.trend_pts + st.flow_pts
    clip = f" → ±{SCORE_LIMIT} 제한 {st.score:+d}" if raw != st.score else ""
    crash = f" · 당일 {st.change_pct:+.2f}% ≤ {PANIC_DROP_PCT:g}% 급락 → Panic" if st.crash else ""
    lines.append(f"- 합계 {raw:+d}{clip} → {st.state}{crash}")
    if st.panic_profile:
        lines.append(f"- 패닉 성격: {st.panic_profile.headline}")
        lines += [f"  {c}" for c in st.panic_profile.checks]
    return lines


class MarketAnalyzer:
    """KOSPI·KOSDAQ 시황 수집기. analyze() 는 CACHE_SEC 안에서는 마지막 결과를 재사용한다.

    임계값은 scoring_params.json 의 market_analyzer / market_analysis 에서 로드
    (utils.settings.get_market_analysis_params · 누락 시 모듈 상수 fallback).
    """

    def __init__(self, cache_sec: float = CACHE_SEC) -> None:
        self.cache_sec = cache_sec
        self._lock = threading.Lock()
        self._cached: dict[str, MarketStatus] = {}
        self._at = 0.0
        self.params = self._load_params()

    @staticmethod
    def _load_params() -> dict:
        try:
            from utils.settings import get_market_analysis_params

            return get_market_analysis_params()
        except Exception as exc:
            print(f"[market] params load fallback: {exc}", flush=True)
            return {k: globals()[k] for k in PARAM_KEYS if k in globals()}

    def refresh_params(self) -> dict:
        """Hot-reload 후 캐시된 params 스냅샷 갱신."""
        self.params = self._load_params()
        return self.params

    def analyze(self, host: str, *, refresh: bool = False) -> dict[str, MarketStatus]:
        """{"0": KOSPI, "10": KOSDAQ}. 지수 조회에 실패한 시장은 빠진다 (보정 없음)."""
        with self._lock:
            if not refresh and self._cached and time.monotonic() - self._at < self.cache_sec:
                return dict(self._cached)
            out: dict[str, MarketStatus] = {}
            for market, (name, kr_name, inds_cd, mrkt_tp) in _MARKETS.items():
                st = MarketStatus(market, name, kr_name)
                try:
                    _load_index(host, st, inds_cd)
                except Exception as exc:
                    print(f"[market] {name} 지수 조회 실패: {exc}", flush=True)
                    continue
                try:
                    _load_flow(host, st, mrkt_tp, inds_cd)
                except Exception as exc:
                    st.flow_error = str(exc) or exc.__class__.__name__
                if st.panic:
                    st.panic_profile = _panic_profile(host, st, mrkt_tp, inds_cd)
                st.lines = _detail(st)
                out[market] = st
            self._cached, self._at = out, time.monotonic()
            return dict(out)


_analyzer = MarketAnalyzer()
_params_version = [config_loader.version()]


def get_market_status(host: str, *, refresh: bool = False) -> dict[str, MarketStatus]:
    """임계값이 바뀌었으면(scoring_params.json 수정·setparam) 60초 캐시를 버리고 새 기준으로 다시 채점."""
    config_loader.maybe_reload()
    if config_loader.version() != _params_version[0]:
        _params_version[0] = config_loader.version()
        _analyzer.refresh_params()
        refresh = True
    return _analyzer.analyze(host, refresh=refresh)


def apply_market(total: int, score: int, panic: bool) -> int:
    """종목 총점 + Market Score (상·하한 없음), Panic 이면 PANIC_TOTAL_CAP 상한."""
    adjusted = total + score
    return min(adjusted, PANIC_TOTAL_CAP) if panic else adjusted


def stock_market(host: str, code: str) -> str:
    """종목 소속 시장: "0" 코스피 / "10" 코스닥 / "" 알 수 없음 (ka10099 marketCode)."""
    return str(lookup_stock_meta(code, host=host).get("market", ""))


# ---------------------------------------------------------------------------
# 리포트
# ---------------------------------------------------------------------------


def _effect(st: MarketStatus, context: str) -> str:
    if context == "info":
        return f"Market Score {st.score:+d} (recmtotal·auto buy 반영)"
    if context == "sell":
        if st.panic:
            return f"{st.kr_name} 보유 위험 +{SELL_RISK_PTS}점 · 최소 {SELL_PANIC_FLOOR}점"
        if st.risky:
            return f"{st.kr_name} 보유 위험 +{SELL_RISK_PTS}점 가산"
        return "위험 가산 없음"
    kind = "페널티" if st.score < 0 else "가점"
    text = (
        f"{st.kr_name} 종목 {st.score:+d}점 {kind}"
        if st.score
        else f"{st.kr_name} 종목 보정 없음"
    )
    if st.panic:
        text += f" · 총점 {PANIC_TOTAL_CAP}점 상한"
    if context == "buy":
        if st.panic:
            from utils.settings import get_panic_mode

            text += {
                "block": " · 매수 차단",
                "review": " · 일반 매수 차단 · 패닉 추매 검토만(주문 없음)",
                "approve": " · 일반 매수 차단 · 패닉 추매는 승인(y) 후 주문",
            }.get(get_panic_mode(), " · 매수 차단")
        elif st.risky:
            text += f" · 매수 배정 {BUY_BEAR_RATIO:.0%}"
    return text


def market_status_lines(st: MarketStatus) -> list[str]:
    """시장 1곳의 근거 데이터 (지수·추세·수급·패닉 성격) — 머리표 없이. 브리핑·종목 리포트 시황 항목 공용."""
    lines = [
        f"지수: {st.close:,.2f} ({st.change_pct:+.2f}%) / MA20 이격 {st.gap_pct:+.1f}%",
        f"추세 ({st.trend_pts:+d}점): {st.trend_brief}",
        f"수급 (+0점): 조회 실패 ({st.flow_error})" if st.flow_error else f"수급 ({st.flow_pts:+d}점): {st.flow_text}",
    ]
    if st.panic_profile:
        lines.append(f"패닉 성격: {st.panic_profile.headline}")
    return lines


def market_briefing_lines(
    statuses: dict[str, MarketStatus],
    context: str = "recm",
    *,
    numbered: bool = True,
) -> list[str]:
    """[시황 브리핑] 핵심 데이터만 — 판정 규칙은 포함하지 않음."""
    title = "[1] 시황 브리핑 (Market Status)" if numbered else "[시황 브리핑 (Market Status)]"
    lines = [title, ""]
    for market, (name, _, _, _) in _MARKETS.items():
        st = statuses.get(market)
        if st is None:
            lines.append(f"[{name}: 조회 실패 / 시황 보정 없음]")
            lines.append("")
            continue
        lines.append(f"[{name}: {st.state} / 총점 {st.score:+d}점]")
        detail = market_status_lines(st)
        lines += [f"* {x}" for x in detail[:3]]
        if context in ("buy", "sell", "info") and context != "recm":
            lines.append(f"* 적용: {_effect(st, context)}")
        lines += [f"* {x}" for x in detail[3:]]
        lines.append("")
    # trailing blank trim
    while lines and lines[-1] == "":
        lines.pop()
    return lines


_PANEL_SEP = "===================="


def market_panel_lines(statuses: dict[str, MarketStatus], context: str = "recm") -> list[str]:
    """하위 호환: 시황 브리핑 줄 목록 (구분선 포함)."""
    return [_PANEL_SEP, *market_briefing_lines(statuses, context), _PANEL_SEP]


def market_detail_lines(statuses: dict[str, MarketStatus]) -> list[str]:
    """상세 근거 (접기용) — 이모지 없는 규칙 + 시장별 lines."""
    lines = [
        "시황 판정 상세 (ka20006 · ka10051)",
        f"- 추세: >=MA20 {TREND_UP_PTS:+d} · 과매도(이격<={OVERSOLD_GAP_PCT:g}%)+당일>={STRONG_REBOUND_PCT:g}% "
        f"{TREND_REBOUND_STRONG_PTS:+d} · +당일>={REBOUND_PCT:g}% {TREND_REBOUND_MILD_PTS:+d}"
        f" · 그 외 <MA20 {TREND_DOWN_PTS:+d} · MA5→MA20 임박 {TREND_GC_NEAR_PTS:+d}",
        f"- 수급: Net=외인x{FOREIGN_FLOW_WEIGHT:g}+기관 · 강매수/매도 임계 ±{SUPPLY_STRONG_ABS:,}억"
        f" · 약매수/매도 ±{SUPPLY_MILD_ABS:,}억",
        f"- Market Score = 추세 + 수급 (±{SCORE_LIMIT})"
        f" · Strong Bull>={STRONG_BULL_MIN} · Neutral 0~ · Bear · Panic<={PANIC_MAX}"
        f" 또는 당일 {PANIC_DROP_PCT:g}% 이하",
        f"- 패닉 성격: 투매형 / 추세 붕괴 / 혼합 · 1주일 흐름 가감"
        f" (단발 {WEEK_SHOCK_PTS:+d} · 클라이맥스 {WEEK_CLIMAX_PTS:+d}"
        f" · 연쇄 {WEEK_REPEAT_PTS:+d} · 연속하락 {WEEK_GRIND_PTS:+d})",
    ]
    for market, (name, _, _, _) in _MARKETS.items():
        lines.append("")
        st = statuses.get(market)
        lines += st.lines if st else [f"[{name}] 지수 조회 실패 → 보정 0"]
    return lines


def market_panel_html(
    statuses: dict[str, MarketStatus],
    context: str = "recm",
    *,
    include_detail: bool = False,
) -> str:
    """HTML 시황 브리핑. 판정 규칙 접기는 기본 비표시(데이터 우선)."""
    body = esc(chr(10).join(market_briefing_lines(statuses, context)))
    text = f"{_PANEL_SEP}\n{body}\n{_PANEL_SEP}"
    if include_detail:
        text += f"\n{fold(market_detail_lines(statuses))}"
    return text


def market_status_text(statuses: dict[str, MarketStatus]) -> str:
    """진행 알림용 한 줄."""
    if not statuses:
        return "시황: 조회 실패 (보정 없음)"
    return "시황: " + " · ".join(f"{s.name} {s.state}({s.score:+d})" for s in statuses.values())
