"""
recm 채점 규칙 (순수 함수) — 실시간 추천(stock_recommender)과 백테스트(recm_backtest)가 공유한다.

입력 DataFrame 은 과거→최신 순.
  daily : date, open, high, low, close, volume, trade_value(거래대금, 백만원)
  supply: date, foreign, institution (순매수 금액, 백만원)

전략(strategy):
  pullback(눌림목) — 상승 추세 속 과매도 반등·저점 골든크로스를 높게 평가 (기본)
  trend(추세추종)  — 강세 구간(RSI 50↑, %K 50↑)을 유지하며 오르는 종목을 높게 평가
  수급·거래량·차트 채점은 두 전략 공통, RSI·스토캐스틱 기준만 다르다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

import pandas as pd

from utils import config_loader
from utils.indicators import atr, bollinger, macd, obv, rsi, stochastic, volume_profile
from utils.krx_tick import align_krx_price, align_krx_price_up

if TYPE_CHECKING:
    from trading.market_analyzer import MarketStatus
    from trading.portfolio_manager import Portfolio
    from trading.sector_analyzer import SectorStatus
    from trading.supply_analyzer import SupplyWindows

LOOKBACK_DAYS = 60
MA_PERIODS = (5, 10, 20, 60, 120)
SPIKE_WINDOW_DAYS = 10
SPIKE_RATIO = 3.0
UP_VOLUME_SHARE_MIN = 40.0
OVERHEAT_GAP_PCT = (15.0, 25.0)
MIN_AVG_TRADE_VALUE_MIL = 500  # 하위 호환·백테스트; 런타임 제외선은 entry_guard.min_exclude_avg_value_mil


def min_avg_trade_exclude_mil() -> float:
    """채점 전 유동성 제외 — 20일 평균 거래대금 하한 (백만원). settings entry_guard 와 동기."""
    from utils.settings import get_entry_guard

    return float(get_entry_guard().get("min_exclude_avg_value_mil", MIN_AVG_TRADE_VALUE_MIL))


def propose_score_swaps(holdings, buys, **kwargs):
    """교체 매매 후보 — swap_rebalance.propose_rebalance_swaps 재노출 (recm 경로 통합)."""
    from trading.swap_rebalance import propose_rebalance_swaps

    return propose_rebalance_swaps(holdings, buys, **kwargs)
EXCLUDE_AUDIT = frozenset({"관리종목", "거래정지", "투자경고", "투자위험"})
EXCLUDE_WARNING = {"2": "정리매매", "4": "투자위험", "5": "투자경고"}
# 차트(눌림목 분석)
LONG_REVERSE_MARGIN_PCT = 1.0  # MA120 이 현재가·MA20·MA60 보다 이만큼(%) 이상 위 = 장기 역배열
LONG_REVERSE_PENALTY = 2
PULLBACK_BAND_PCT = 1.5  # 현재가가 MA20/MA60 ±1.5% 이내 = 지지선 터치
TRUE_PULLBACK_BONUS = 1
RSI_TURN_LOOKBACK = 5  # RSI 상승 반전 = 오늘 상승 & 최근 5일 안에 하락 구간 존재

# 볼린저 밴드(20, 2) 변동성 축소 셋업
BB_SQUEEZE_RATIO = 1.1  # 밴드폭 ≤ 최근 20일 최저 × 1.1 = 스퀴즈
BB_TOUCH_DAYS = 3  # 최근 3일 저가가 중심선·하단선 +0.5% 안까지 내려옴
BB_TOUCH_PCT = 0.5
BB_SETUP_BONUS = 1

# 거래량 건조(Volume Dry-up) — 좁은 변동폭 횡보·조정 + 거래량 급감
DRYUP_PRICE_DAYS = 5  # 최근 5영업일 일평균 변동폭 < ATR AND 5일 상승폭 < ATR
DRYUP_VOL_DAYS = 3
DRYUP_PEAK_RATIO = 0.4  # 최근 3일 평균 거래량 < 20일 최대 거래량 × 0.4
# OBV 다이버전스 — 주가 눌림 중 OBV 유지 = 세력 이탈 없음
OBV_MA_DAYS = 20
OBV_SLOPE_DAYS = 5
OBV_PULLBACK_ATR = 1.0  # 20일 최고 종가 대비 ATR×1 이상 하락 = 눌림
# MACD(12, 26, 9) 보조 가점
MACD_TURN_DAYS = 3  # 최근 3일 안에 히스토그램 양전환

# 매물대(Volume Profile)
VP_DAYS = 60
VP_BINS = 20
VP_HVN_RATIO = 1.5  # 구간 거래량 ≥ 평균 구간 × 1.5 = 두터운 매물대(HVN)

# 동적 타점 (이평·매물대 지지·저항 + ATR)
PLAN_MERGE_PCT = 1.5  # 고른 지지·저항과 1.5% 안에 겹친 다른 근거는 라벨에 함께 표시
PLAN_STOP_BUFFER = 0.01  # 지지선 −1% 이탈가
PLAN_MAX_STOP_ATR = 2.5  # 손절폭 상한 (넘으면 ATR×2.5 로 좁힘)
PLAN_MIN_STOP_ATR = 1.0  # 손절폭 하한 — 하루 평균 변동폭 안의 손절은 잡음에 걸리므로 ATR×1 로 넓힘
PLAN_MIN_TARGET_ATR = 1.5  # 목표 여력 하한 (미만이면 감점)
PLAN_FALLBACK_STOP_ATR = 2.0
PLAN_FALLBACK_TARGET_ATR = 3.0
LOW_REWARD_PENALTY = -10  # 총점(100점 만점) 감점

STRATEGIES = {"pullback": "눌림목", "trend": "추세추종"}
DEFAULT_STRATEGY = "pullback"
_STRATEGY_ALIASES = {
    "pullback": "pullback",
    "눌림": "pullback",
    "눌림목": "pullback",
    "trend": "trend",
    "추세": "trend",
    "추세추종": "trend",
}


def parse_strategy(raw: str | None) -> str | None:
    """전략 인자 → 'pullback' | 'trend'. 알 수 없으면 None."""
    if not raw:
        return None
    return _STRATEGY_ALIASES.get(raw.strip().lower())


def _clamp(score: int) -> int:
    return max(1, min(5, score))


# ---------------------------------------------------------------------------
# 장중 거래량 환산·제외 필터
# ---------------------------------------------------------------------------


def intraday_volume_factor(last_date: str, now: datetime | None = None) -> float:
    from trading.recm_technical import default_technical

    return default_technical().intraday_volume_factor(last_date, now)


def adjusted_volume(daily: pd.DataFrame) -> tuple[pd.Series, float]:
    from trading.recm_technical import default_technical

    return default_technical().adjusted_volume(daily)


def exclusion_reason(daily: pd.DataFrame, meta: dict, name: str) -> str:
    """추천 대상에서 뺄 사유. 해당 없으면 빈 문자열."""
    if "스팩" in name:
        return "스팩(SPAC) 종목"
    audit = meta.get("audit", "")
    if audit in EXCLUDE_AUDIT:
        return f"감리구분 {audit}"
    warning = EXCLUDE_WARNING.get(meta.get("warning", ""))
    if warning:
        return f"투자유의 {warning}"
    if "trade_value" in daily:
        values = daily["trade_value"].astype(float)
        if intraday_volume_factor(str(daily["date"].iloc[-1])) < 1.0:
            values = values.iloc[:-1]
        avg = float(values.tail(20).mean() or 0)
        floor = min_avg_trade_exclude_mil()
        if avg < floor:
            return (
                f"유동성 부족 (20일 평균 거래대금 {avg / 100:,.1f}억 < "
                f"{floor / 100:,.0f}억)"
            )
    return ""


# ---------------------------------------------------------------------------
# ① 수급
# ---------------------------------------------------------------------------


def score_supply(supply: pd.DataFrame, daily: pd.DataFrame) -> tuple[int, str]:
    """
    3달 수급 — 외국인·기관이 각각 얼마나 많은 금액을 순매수했는지.
    종목마다 거래 규모가 달라 순매수 금액을 '평균 일거래대금 몇 일치'로 환산해 비교한다.
      frgn = 외국인 60일 누적 순매수 금액 ÷ 60일 평균 일거래대금
      orgn = 기관   60일 누적 순매수 금액 ÷ 60일 평균 일거래대금

      5점: frgn ≥ 1.5 AND orgn ≥ 1.5                 (외국인·기관 모두 대량 순매수, 쌍끌이)
      4점: (frgn > 0 AND orgn > 0 AND frgn+orgn ≥ 1.5)
           OR frgn+orgn ≥ 3.0                        (둘 다 순매수 / 한쪽이 압도적 대량 매수)
      3점: frgn+orgn > 0                             (합산 순매수 우위)
      2점: frgn+orgn ≤ 0 AND (frgn > 0 OR orgn > 0)  (합산 순매도, 한쪽만 매수)
      1점: 그 외                                     (외국인·기관 모두 순매도)

    연속 매수 가산점 (최대 5점):
      +1점: 외국인·기관 모두 3일 이상 연속 순매수
      +1점: 외국인 또는 기관이 5일 이상 연속 순매수

    금일 잠정치(provisional)는 누적·연속 모두 포함하되, 잠정치 순매수가 0이면
    아직 집계 전으로 보고 그 투자자의 연속 계산에서만 제외한다.
    """
    if supply.empty or daily.empty:
        return 1, "수급 데이터 없음"
    frgn_sum = int(supply["foreign"].sum())
    orgn_sum = int(supply["institution"].sum())
    avg_value = _avg_trade_value(supply, daily)
    if avg_value <= 0:
        return 1, "거래대금 0"
    frgn = frgn_sum / avg_value
    orgn = orgn_sum / avg_value
    both = frgn + orgn

    if frgn >= 1.5 and orgn >= 1.5:
        base = 5
    elif (frgn > 0 and orgn > 0 and both >= 1.5) or both >= 3.0:
        base = 4
    elif both > 0:
        base = 3
    elif frgn > 0 or orgn > 0:
        base = 2
    else:
        base = 1

    provisional = bool("provisional" in supply and supply["provisional"].iloc[-1])
    frgn_streak, frgn_skip = _buy_streak(supply["foreign"], provisional)
    orgn_streak, orgn_skip = _buy_streak(supply["institution"], provisional)
    bonus_reasons: list[str] = []
    if frgn_streak >= 3 and orgn_streak >= 3:
        bonus_reasons.append("쌍끌이 3일↑ 연속 +1")
    if max(frgn_streak, orgn_streak) >= 5:
        bonus_reasons.append("5일↑ 연속 매집 +1")
    score = min(base + len(bonus_reasons), 5)

    bonus = f"가산 {', '.join(bonus_reasons)}" if bonus_reasons else "연속 가산 없음"
    capped = " (최대 5점)" if base + len(bonus_reasons) > 5 else ""
    skip_note = " (금일 잠정치 제외)"
    provisional_note = ""
    if provisional:
        last = supply.iloc[-1]
        f_now, o_now = int(last["foreign"]), int(last["institution"])
        provisional_note = (
            f"\n금일 잠정치(누적에 포함): 외국인 {_fmt_eok(f_now) if f_now else '0(집계 전)'}"
            f" · 기관 {_fmt_eok(o_now) if o_now else '0(집계 전)'}"
        )
    return score, (
        f"외국인 {_fmt_eok(frgn_sum)}({frgn:+.2f}일치), 기관 {_fmt_eok(orgn_sum)}({orgn:+.2f}일치)"
        f" · 평균 거래대금 {_fmt_eok(avg_value, signed=False)}"
        f"{provisional_note}\n"
        f"연속 순매수 외국인 {frgn_streak}일{skip_note if frgn_skip else ''}"
        f" · 기관 {orgn_streak}일{skip_note if orgn_skip else ''}\n"
        f"→ 기본 {base}점, {bonus}{capped}"
    )


def _avg_trade_value(supply: pd.DataFrame, daily: pd.DataFrame) -> float:
    """평균 일거래대금(백만원). 순매수와 같은 통합(KRX+NXT) 기준인 수급 행 거래대금을 우선 쓰고,
    장중 누적치인 오늘 잠정치 행은 뺀다. 없으면 일봉 거래대금."""
    if "trade_value" in supply:
        rows = supply[~supply["provisional"]] if "provisional" in supply else supply
        value = float(rows["trade_value"].tail(LOOKBACK_DAYS).mean() or 0)
        if value > 0:
            return value
    return float(daily["trade_value"].tail(LOOKBACK_DAYS).mean() or 0)


def _fmt_eok(million: float, signed: bool = True) -> str:
    """백만원 → '+12.3억' / '-2.31조'."""
    sign = "+" if signed else ""
    eok = million / 100
    if abs(eok) >= 10_000:
        return f"{eok / 10_000:{sign},.2f}조"
    return f"{eok:{sign},.1f}억"


def _buy_streak(net: pd.Series, last_provisional: bool = False) -> tuple[int, bool]:
    """(최근일부터 연속으로 순매수(> 0)한 거래일 수, 오늘 잠정치 0을 건너뛰었는지)."""
    values = net.tolist()
    skipped = last_provisional and bool(values) and values[-1] == 0
    if skipped:
        values = values[:-1]
    streak = 0
    for value in reversed(values):
        if value <= 0:
            break
        streak += 1
    return streak, skipped


# ---------------------------------------------------------------------------
# ② 거래량
# ---------------------------------------------------------------------------


def score_volume(daily: pd.DataFrame, strategy: str = DEFAULT_STRATEGY) -> tuple[int, str]:
    """
    3달 거래량 — 최근 거래량이 3달 평균 대비 얼마나 늘었는지 + 거래의 방향.
      avg60 = 60일 평균, avg20 = 최근 20일 평균, today = 최근 1일 거래량
      (장중 실행 시 today 는 경과 시간으로 장 마감 기준 환산)

      기본 5점: today ≥ 2.0×avg60 AND avg20 ≥ 1.2×avg60
      기본 4점: today ≥ 1.5×avg60 OR avg20 ≥ 1.3×avg60
      기본 3점: avg20 ≥ avg60
      기본 2점: avg20 ≥ 0.7×avg60
      기본 1점: 그 외

    대량 거래 (최근 2주 = 10거래일, 오늘 포함):
      배수 = 그날 거래량 ÷ 그날을 뺀 나머지 59일 평균 (대량 거래일이 평균을 끌어올리지 않게)
      최대 배수 ≥ 3.0 인 날이 상승일(종가 ≥ 전일 종가)  → +1 (매수세 유입)
      최대 배수 ≥ 3.0 인 날이 하락일(종가 <  전일 종가) → -1 (투매·매도 우위)

    거래 방향 (최근 20일):
      상승일 거래량 비중 = 상승일 거래량 합 ÷ 20일 거래량 합
      비중 < 40% → -1 (하락하는 날 거래가 몰림)

    거래량 건조 (눌림목 전략만, 장중이면 오늘 제외):
      최근 5영업일 일평균 변동폭(고가−저가) < ATR AND 5일 상승폭 < ATR (횡보·조정, ATR 은 구간 시작 전 값)
      AND 최근 3일 평균 거래량 < 최근 20일 최대 거래량 × 0.4 → +1

    OBV 다이버전스 (눌림목 전략만):
      종가가 20일 최고 종가보다 ATR×1 이상 아래(눌림) AND OBV MA20 이 5일 전보다 같거나 높음
      AND OBV ≥ OBV MA20 → 세력 이탈 없음 +1

    최종 = 기본 + 대량 거래 + 거래 방향 + 거래량 건조 + OBV, 1~5점으로 제한
    """
    if len(daily) < 21:
        return 1, "거래량 데이터 부족"
    vol_all, factor = adjusted_volume(daily)
    close_all = daily["close"].astype(float).reset_index(drop=True)
    vol = vol_all.tail(LOOKBACK_DAYS)
    avg60 = float(vol.mean())
    if avg60 <= 0:
        return 1, "거래량 0"
    avg20 = float(vol.tail(20).mean())
    today = float(vol.iloc[-1])
    t_ratio = today / avg60
    trend = avg20 / avg60

    if t_ratio >= 2.0 and trend >= 1.2:
        base, base_rule = 5, "당일 ≥ 60일 평균×2 & 20일 ≥ 60일×1.2 → 거래 급증"
    elif t_ratio >= 1.5 or trend >= 1.3:
        base, base_rule = 4, "당일 ≥ 60일 평균×1.5 또는 20일 ≥ 60일×1.3 → 거래 증가"
    elif trend >= 1.0:
        base, base_rule = 3, "20일 평균 ≥ 60일 평균 → 거래 유지"
    elif trend >= 0.7:
        base, base_rule = 2, "20일 평균이 60일의 0.7~1배 → 거래 감소"
    else:
        base, base_rule = 1, "20일 평균 < 60일×0.7 → 거래 급감"

    total60 = float(vol.sum())
    n60 = len(vol)
    window = vol.tail(SPIKE_WINDOW_DAYS)
    others = (total60 - window) / (n60 - 1)
    ratios = (window / others.where(others > 0)).fillna(0.0)
    best_ratio = float(ratios.max())
    best_idx = int(ratios.idxmax()) if best_ratio > 0 else int(vol.index[-1])
    spike_ago = int(vol.index[-1]) - best_idx
    spike_when = "오늘" if spike_ago == 0 else f"{spike_ago}거래일 전"
    spike_chg = (
        (float(close_all.iloc[best_idx]) / float(close_all.iloc[best_idx - 1]) - 1) * 100
        if best_idx > 0
        else 0.0
    )
    spike_adj = 0
    if best_ratio >= SPIKE_RATIO:
        spike_adj = 1 if spike_chg >= 0 else -1

    chg = close_all.diff()
    last20 = vol_all.index[-20:]
    up_vol = float(vol_all.iloc[last20][chg.iloc[last20] > 0].sum())
    all_vol = float(vol_all.iloc[last20].sum())
    up_share = up_vol / all_vol * 100 if all_vol > 0 else 50.0
    share_adj = -1 if up_share < UP_VOLUME_SHARE_MIN else 0

    dry_text, dry_hit = _volume_dryup(daily, factor)
    obv_text, obv_hit = _obv_divergence(daily)
    pullback = strategy == "pullback"
    dry_adj = 1 if pullback and dry_hit else 0
    obv_adj = 1 if pullback and obv_hit else 0
    if not pullback:
        dry_text += " (추세추종 가점 미적용)"
        obv_text += " (추세추종 가점 미적용)"

    score = _clamp(base + spike_adj + share_adj + dry_adj + obv_adj)
    if best_ratio >= SPIKE_RATIO:
        spike_verdict = "상승일 → 매수세 유입 +1" if spike_adj > 0 else "하락일 → 투매·매도 우위 -1"
    else:
        spike_verdict = f"기준 {SPIKE_RATIO:g}배 미만, 가감 없음"
    share_verdict = (
        f"기준 {UP_VOLUME_SHARE_MIN:.0f}% 미만, 내리는 날 거래 집중 -1"
        if share_adj
        else f"기준 {UP_VOLUME_SHARE_MIN:.0f}% 이상, 가감 없음"
    )
    intraday = f" (장중 {factor * 100:.0f}% 경과 → 마감 기준 환산)" if factor < 1.0 else ""
    calc = _calc_text(
        base,
        [("대량 거래", spike_adj), ("거래 방향", share_adj), ("거래량 건조", dry_adj), ("OBV", obv_adj)],
        score,
    )
    return score, "\n".join(
        [
            f"- 거래량 건조: {dry_text}",
            f"- OBV 분석: {obv_text}",
            f"- 거래 추세: 20일 평균 {_fmt_shares(avg20)} ÷ 60일 평균 {_fmt_shares(avg60)} = {trend:.2f}배",
            f"- 당일 거래: {_fmt_shares(today)} = 60일 평균의 {t_ratio:.2f}배{intraday}",
            f"- 기본 {base}점: {base_rule}",
            f"- 대량 거래: 최근 2주 최대 {best_ratio:.2f}배 ({spike_when}, 등락 {spike_chg:+.1f}%) → {spike_verdict}",
            f"- 거래 방향: 20일 상승일 거래 비중 {up_share:.0f}% → {share_verdict}",
            f"→ {calc}",
        ]
    )


def _fmt_shares(qty: float) -> str:
    return f"{qty / 10_000:,.1f}만주" if qty >= 10_000 else f"{qty:,.0f}주"


def _calc_text(base: int, adjusts: list[tuple[str, int]], score: int, limit: str = "1~5점 제한") -> str:
    """'기본 4 + 대량 거래 1 − 거래 방향 1 = 4점 (1~5점 제한)'."""
    parts = [f"기본 {base}"]
    parts += [f"{'+' if v > 0 else '−'} {name} {abs(v)}" for name, v in adjusts if v]
    raw = base + sum(v for _, v in adjusts)
    clamp = f" ({limit})" if raw != score else ""
    return f"{' '.join(parts)} = {score}점{clamp}"


def _volume_dryup(daily: pd.DataFrame, factor: float) -> tuple[str, bool]:
    """좁은 변동폭 횡보·조정(5일) + 거래량 급감(3일 평균 < 20일 최대의 40%) → (근거, 충족)."""
    frame = daily[["high", "low", "close", "volume"]].astype(float).reset_index(drop=True)
    if factor < 1.0:
        frame = frame.iloc[:-1]
    if len(frame) < 20 + DRYUP_PRICE_DAYS:
        return "데이터 부족 → 미적용", False
    atr_s = atr(frame["high"], frame["low"], frame["close"], 14)
    a = float(atr_s.iloc[-1 - DRYUP_PRICE_DAYS])
    win = frame.tail(DRYUP_PRICE_DAYS)
    rng = float((win["high"] - win["low"]).mean())
    move = float(frame["close"].iloc[-1] - frame["close"].iloc[-1 - DRYUP_PRICE_DAYS])
    narrow = rng < a
    not_rally = move < a
    vol20 = frame["volume"].tail(20)
    peak = float(vol20.max())
    peak_ago = len(frame) - 1 - int(vol20.idxmax())
    avg3 = float(frame["volume"].tail(DRYUP_VOL_DAYS).mean())
    ratio = avg3 / peak if peak > 0 else 1.0
    hit = narrow and not_rally and ratio < DRYUP_PEAK_RATIO
    if hit:
        verdict = "충족 +1 (매도 물량이 마른 눌림목)"
    else:
        misses = []
        if not narrow:
            misses.append("변동폭 ATR 이상")
        if not not_rally:
            misses.append("5일 상승폭 ATR 이상(조정 아님)")
        if ratio >= DRYUP_PEAK_RATIO:
            misses.append(f"거래량 {DRYUP_PEAK_RATIO * 100:.0f}% 이상")
        verdict = f"미충족 ({', '.join(misses)})"
    scope = "장중이라 오늘 제외, " if factor < 1.0 else ""
    peak_when = "당일" if peak_ago == 0 else f"{peak_ago}일 전"
    return (
        f"{scope}5일 일평균 변동폭 {rng:,.0f}원 vs ATR {a:,.0f}원 · 5일 등락 {move:+,.0f}원 / "
        f"최근 3일 평균 {_fmt_shares(avg3)} = 20일 최대 거래일({peak_when} {_fmt_shares(peak)}) 대비 "
        f"{ratio * 100:.0f}% → {verdict}"
    ), hit


def _obv_divergence(daily: pd.DataFrame) -> tuple[str, bool]:
    """주가 눌림(20일 최고 종가 대비 ATR×1↓) 중 OBV 우상향·횡보 유지 → (근거, 충족)."""
    frame = daily[["high", "low", "close", "volume"]].astype(float).reset_index(drop=True)
    if len(frame) < OBV_MA_DAYS + OBV_SLOPE_DAYS + 1:
        return "데이터 부족 → 미적용", False
    close = frame["close"]
    o = obv(close, frame["volume"])
    o_ma = o.rolling(OBV_MA_DAYS).mean()
    a = float(atr(frame["high"], frame["low"], close, 14).iloc[-1])
    c = float(close.iloc[-1])
    high20 = float(close.tail(20).max())
    drop_pct = (c / high20 - 1) * 100
    pulling = high20 - c >= a * OBV_PULLBACK_ATR
    slope = float(o_ma.iloc[-1] - o_ma.iloc[-1 - OBV_SLOPE_DAYS])
    above = float(o.iloc[-1]) >= float(o_ma.iloc[-1])
    holding = slope >= 0 and above
    hit = pulling and holding
    obv_trend = "우상향" if slope > 0 else "횡보" if slope == 0 else "하락"
    state = (
        f"20일 최고 종가 대비 {drop_pct:+.1f}% ({'눌림' if pulling else f'눌림 아님, ATR×{OBV_PULLBACK_ATR:g} 미만'}) / "
        f"OBV MA20 {OBV_SLOPE_DAYS}일 변화 {slope / 10_000:+,.1f}만주({obv_trend}) · "
        f"OBV {'≥' if above else '<'} MA20"
    )
    if hit:
        verdict = "주가 조정 중 OBV 유지(다이버전스) → 세력 이탈 없음 +1"
    elif pulling and not holding:
        verdict = "눌림과 함께 OBV 도 하락 → 세력 이탈 의심 (가점 없음)"
    elif holding:
        verdict = "OBV 는 유지되나 눌림 구간 아님 (가점 없음)"
    else:
        verdict = "가점 없음"
    return f"{state} → {verdict}", hit


# ---------------------------------------------------------------------------
# ③ 차트
# ---------------------------------------------------------------------------


def moving_averages(daily: pd.DataFrame) -> dict[int, float]:
    from trading.recm_technical import default_technical

    return default_technical().moving_averages(daily)


def is_uptrend(daily: pd.DataFrame) -> bool:
    from trading.recm_technical import default_technical

    return default_technical().is_uptrend(daily)


def rsi_turn(daily: pd.DataFrame) -> tuple[bool, str]:
    """RSI 상승 반전 = 오늘 RSI > 전일 AND 최근 5일 안에 RSI 가 내려온 구간이 있음 → (여부, 근거)."""
    series = rsi(daily["close"].astype(float), 14).dropna()
    if len(series) < RSI_TURN_LOOKBACK + 1:
        return False, "RSI 계산 불가"
    now, prev = float(series.iloc[-1]), float(series.iloc[-2])
    peak = float(series.iloc[-(RSI_TURN_LOOKBACK + 1) : -1].max())
    turning = now > prev and peak > prev
    move = f"전일 {prev:.2f} → 오늘 {now:.2f} ({now - prev:+.2f})"
    if turning:
        verdict = f"최근 {RSI_TURN_LOOKBACK}일 최고 {peak:.2f}에서 내려온 뒤 {move} 반등 → 상승 반전"
    elif now <= prev:
        verdict = f"{move} 하락 중 → 반전 전"
    else:
        verdict = f"{move} 상승 지속 (직전 하락 구간 없음)"
    return turning, verdict


def rsi_turning_up(daily: pd.DataFrame) -> bool:
    return rsi_turn(daily)[0]


def volume_zones(daily: pd.DataFrame) -> dict:
    """최근 60일 매물대. {'poc': 최대 거래 가격대 중앙, 'zones': 두터운 매물대(HVN) 연속 구간 lo/hi/share(%)}."""
    frame = daily.tail(VP_DAYS)
    vp = volume_profile(frame["high"].astype(float), frame["low"].astype(float), frame["volume"].astype(float), VP_BINS)
    total = float(vp["volume"].sum()) if not vp.empty else 0.0
    if total <= 0:
        return {}
    hvn = vp["volume"] >= vp["volume"].mean() * VP_HVN_RATIO
    group = (hvn != hvn.shift()).cumsum()[hvn]
    zones = (
        vp[hvn]
        .groupby(group)
        .agg(lo=("lo", "min"), hi=("hi", "max"), volume=("volume", "sum"))
        .reset_index(drop=True)
    )
    zones["share"] = zones["volume"] / total * 100
    poc = vp.loc[vp["volume"].idxmax()]
    return {"poc": float((poc["lo"] + poc["hi"]) / 2), "zones": zones}


def zone_levels(profile: dict, price: float) -> tuple[pd.Series | None, pd.Series | None]:
    """(현재가 아래·현재가를 품은 가장 가까운 매물대, 현재가 위 가장 가까운 매물대)."""
    zones = profile.get("zones") if profile else None
    if zones is None or zones.empty:
        return None, None
    below = zones[zones["lo"] < price]
    above = zones[zones["lo"] > price]
    support = below.loc[below["lo"].idxmax()] if not below.empty else None
    resist = above.loc[above["lo"].idxmin()] if not above.empty else None
    return support, resist


def _zone_text(zone: pd.Series, price: float) -> str:
    inside = zone["lo"] < price <= zone["hi"]
    where = "현재가 포함" if inside else f"{(zone['lo'] / price - 1) * 100:+.1f}%"
    return f"{zone['lo']:,.0f}~{zone['hi']:,.0f}원 ({where}, 60일 거래 {zone['share']:.0f}%)"


def _profile_text(profile: dict, price: float) -> str:
    if not profile:
        return "계산 불가"
    support, resist = zone_levels(profile, price)
    parts = [f"지지 매물대 {_zone_text(support, price)}" if support is not None else "아래 두터운 매물대 없음"]
    parts.append(f"저항 매물대 {_zone_text(resist, price)}" if resist is not None else "위 두터운 매물대 없음")
    parts.append(f"POC {profile['poc']:,.0f}원")
    return " · ".join(parts)


def _price_text(value: float, currency: str = "KRW") -> str:
    return f"${value:,.2f}" if currency == "USD" else f"{value:,.0f}원"


def _zone_view(zone: pd.Series, price: float, currency: str = "KRW") -> str:
    """'386,200 ~ 404,650원 (-5.9%, 60일 거래량의 34% 응집)'."""
    inside = zone["lo"] < price <= zone["hi"]
    where = "현재가 포함" if inside else f"{(zone['lo'] / price - 1) * 100:+.1f}%"
    lo, hi = _price_text(zone["lo"], currency), _price_text(zone["hi"], currency)
    if currency != "USD":
        lo = lo.removesuffix("원")
    return f"{lo} ~ {hi} ({where}, {VP_DAYS}일 거래량의 {zone['share']:.0f}% 응집)"


def _profile_lines(profile: dict, price: float, currency: str = "KRW") -> list[str]:
    if not profile:
        return ["계산 불가 (거래량 데이터 부족)"]
    support, resist = zone_levels(profile, price)
    return [
        "지지 매물대: "
        + (_zone_view(support, price, currency) if support is not None else "하단 두터운 매물대 없음"),
        "저항 매물대: "
        + (_zone_view(resist, price, currency) if resist is not None else "상단 두터운 매물대 없음"),
        f"POC (최대 거래가): {_price_text(profile['poc'], currency)}",
    ]


def _bollinger_state(daily: pd.DataFrame) -> dict | None:
    """볼린저(20,2) 밴드폭·스퀴즈·최근 지지선·반등 여부. 일봉 부족이면 None."""
    close = daily["close"].astype(float).reset_index(drop=True)
    low = daily["low"].astype(float).reset_index(drop=True)
    _, mid, lower, bw = bollinger(close, 20, 2.0)
    if len(bw.dropna()) < 20:
        return None
    bw_now, bw_min = float(bw.iloc[-1]), float(bw.tail(20).min())
    squeeze = bw_now <= bw_min * BB_SQUEEZE_RATIO
    reach = 1 + BB_TOUCH_PCT / 100
    recent = slice(len(close) - BB_TOUCH_DAYS, len(close))
    c = float(close.iloc[-1])
    rebound = c > float(close.iloc[-2])
    band = ""
    if bool((low.iloc[recent] <= lower.iloc[recent] * reach).any()) and c > float(lower.iloc[-1]):
        band = "하단선"
    elif bool((low.iloc[recent] <= mid.iloc[recent] * reach).any()) and c > float(mid.iloc[-1]):
        band = "중심선(MA20)"
    return {
        "bw_now": bw_now,
        "bw_min": bw_min,
        "squeeze": squeeze,
        "band": band,
        "rebound": rebound,
        "hit": squeeze and bool(band) and rebound,
    }


def _bollinger_setup(daily: pd.DataFrame) -> tuple[bool, str]:
    """밴드폭 스퀴즈(20일 최저 근처) + 최근 3일 중심선·하단선 터치 후 반등 → (충족, 근거)."""
    st = _bollinger_state(daily)
    if st is None:
        return False, "계산 불가 (일봉 부족)"
    band, squeeze = st["band"], st["squeeze"]
    state = (
        f"밴드폭 {st['bw_now'] * 100:.1f}% (20일 최저 {st['bw_min'] * 100:.1f}%, "
        f"{'스퀴즈 O' if squeeze else f'스퀴즈 X: 최저×{BB_SQUEEZE_RATIO:g} 초과'}) / "
        + (f"최근 {BB_TOUCH_DAYS}일 {band} 지지 O" if band else f"최근 {BB_TOUCH_DAYS}일 중심선·하단선 지지 X")
        + f" / 오늘 {'반등 O' if st['rebound'] else '반등 X'}"
    )
    return st["hit"], state


def _bollinger_lines(daily: pd.DataFrame, strategy: str) -> list[str]:
    st = _bollinger_state(daily)
    if st is None:
        return ["계산 불가 (일봉 부족)"]
    squeeze = "스퀴즈 발생 O" if st["squeeze"] else f"스퀴즈 X, 최저×{BB_SQUEEZE_RATIO:g} 초과"
    width = f"밴드폭: {st['bw_now'] * 100:.1f}% (20일 최저 {st['bw_min'] * 100:.1f}%, {squeeze})"
    band, rebound = st["band"], st["rebound"]
    if band:
        action = f"최근 {BB_TOUCH_DAYS}일 {band} 지지" + (" 및 금일 반등 확인" if rebound else ", 금일 반등 없음")
    else:
        action = "중심선·하단선 지지 없음" + (", 금일 반등" if rebound else ", 금일 반등 없음")
    if strategy != "pullback":
        verdict = "변동성 축소 셋업 (눌림목 전략 전용, 점수 미반영)" if st["hit"] else "셋업 미충족"
    elif st["hit"]:
        verdict = f"변동성 축소 셋업 (+{BB_SETUP_BONUS}점)"
    else:
        verdict = "셋업 미충족"
    return [width, f"차트 액션: {action} -> {verdict}"]


def score_chart(daily: pd.DataFrame, strategy: str = DEFAULT_STRATEGY) -> tuple[int, str]:
    """
    차트(눌림목 분석) — 이동평균선 정배열 개수 − 이격 과열 − 장기 역배열 + True Pullback.
      ① MA5 > MA10  ② MA10 > MA20  ③ MA20 > MA60  ④ MA60 > MA120
      기본 점수 = 만족한 쌍 수 + 1 (0쌍 1점 ~ 4쌍 5점)

    이격도 과열 감점 (이격 = 종가 ÷ MA20 − 1): 이격 ≥ +25% → -2,  ≥ +15% → -1  (추격 매수 위험)
    장기 역배열: MA120 이 현재가·MA20·MA60 모두보다 1% 이상 위 → -2 (데드캣 바운스·상단 매물대)
    True Pullback (눌림목 전략만): 현재가가 MA20 또는 MA60 ±1.5% 이내 AND RSI 상승 반전 → +1
    변동성 축소 셋업 (눌림목 전략만): 볼린저(20,2) 밴드폭 ≤ 20일 최저×1.1 (스퀴즈)
      AND 최근 3일 저가가 중심선·하단선 +0.5% 안 터치 후 그 위 마감 AND 오늘 상승 → +1
    매물대(60일 Volume Profile): 지지·저항 매물대 위치 표시 (점수 없음, 매매 계획에 반영)
    최종 1~5점. MA120 을 계산할 수 없으면 ④는 불만족.
    """
    s = _ma_state(daily, strategy)
    close, mas, ma = s.close, s.mas, s.ma
    satisfied, pairs, gaps, near, turning = s.satisfied, s.pairs, s.gaps, s.near, s.turning
    overheat, long_reverse, true_pullback = s.overheat, s.long_reverse, s.true_pullback
    base = 1 + satisfied
    ref = ma[[20, 60]]
    bb_hit, bb_text = _bollinger_setup(daily)
    bb_setup = strategy == "pullback" and bb_hit

    score = _clamp(
        base
        - overheat
        - (LONG_REVERSE_PENALTY if long_reverse else 0)
        + (TRUE_PULLBACK_BONUS if true_pullback else 0)
        + (BB_SETUP_BONUS if bb_setup else 0)
    )

    support_text = _support_text(s)
    if not near.empty and strategy == "pullback":
        support_text += " · RSI 상승 반전 → True Pullback" if turning else " · RSI 상승 반전 대기"

    ma_text = " / ".join(f"MA{p} {v:,.0f}" if pd.notna(v) else f"MA{p} -" for p, v in mas.items())
    pair_text = " · ".join(
        f"MA{a}>MA{b} {'O' if ok else 'X'}"
        for a, b, ok in zip(MA_PERIODS[:-1], MA_PERIODS[1:], s.above)
    )
    gap_text = " / ".join(f"MA{p} {g:+.1f}%" for p, g in gaps.dropna().items()) or "계산 불가"
    if overheat:
        heat_verdict = f"+{OVERHEAT_GAP_PCT[overheat - 1]:g}% 이상, 추격 매수 위험 -{overheat}"
    else:
        heat_verdict = f"+{OVERHEAT_GAP_PCT[0]:g}% 미만, 해당 없음"
    if pd.notna(ma[120]) and ref.notna().all():
        line = max(close, float(ref.max())) * (1 + LONG_REVERSE_MARGIN_PCT / 100)
        reverse_text = (
            f"MA120 {ma[120]:,.0f} vs 현재가·MA20·MA60 최고값×{1 + LONG_REVERSE_MARGIN_PCT / 100:g} = {line:,.0f}"
            + (
                f" → MA120 이 위에서 누름 (데드캣 바운스 위험) -{LONG_REVERSE_PENALTY}"
                if long_reverse
                else " → 해당 없음"
            )
        )
    else:
        reverse_text = "MA120 계산 불가 → 미적용"
    if strategy != "pullback":
        pullback_text = "눌림목 전략 전용 (추세추종 미적용)"
    else:
        band = (
            " · ".join(f"MA{p} {g:+.1f}%" for p, g in near.items()) + " 이내 O"
            if not near.empty
            else f"MA20·MA60 ±{PULLBACK_BAND_PCT:g}% 밖 X"
        )
        pullback_text = (
            f"지지선 터치 {band} / RSI {'O' if turning else 'X'} → "
            + (f"충족 +{TRUE_PULLBACK_BONUS}" if true_pullback else "미충족")
        )
    adjusts = [
        ("이격 과열", -overheat),
        ("장기 역배열", -LONG_REVERSE_PENALTY if long_reverse else 0),
        ("True Pullback", TRUE_PULLBACK_BONUS if true_pullback else 0),
        ("볼린저 셋업", BB_SETUP_BONUS if bb_setup else 0),
    ]
    if strategy != "pullback":
        bb_verdict = "눌림목 전략 전용 (추세추종 미적용)"
    elif bb_setup:
        bb_verdict = f"변동성 축소 셋업 +{BB_SETUP_BONUS}"
    else:
        bb_verdict = "미충족"
    return score, "\n".join(
        [
            f"- 배열 상태: {_array_text(s)}",
            f"- 지지 여부: {support_text}",
            f"- 매물대(VP): {_profile_text(volume_zones(daily), close)}",
            f"- 볼린저밴드: {bb_text} → {bb_verdict}",
            f"- 이평선: 현재가 {close:,.0f} / {ma_text}",
            f"- 정배열 체크: {pair_text} → {satisfied}/{pairs}쌍, 기본 {base}점",
            f"- 이격 과열: {gap_text} (MA20 기준 +{OVERHEAT_GAP_PCT[0]:g}% -1, +{OVERHEAT_GAP_PCT[1]:g}% -2) → {heat_verdict}",
            f"- 장기 역배열: {reverse_text}",
            f"- RSI 반전: {s.turn_text}",
            f"- True Pullback: {pullback_text}",
            f"→ {_calc_text(base, adjusts, score)}",
        ]
    )


@dataclass
class _MaState:
    """score_chart · chart_sections 공용 이평 상태."""

    close: float
    mas: dict[int, float]
    ma: pd.Series
    above: list[bool]  # MA_PERIODS 인접 쌍별 단기 > 장기
    satisfied: int
    pairs: int
    gaps: pd.Series  # MA20·MA60 이격(%)
    gap20: float
    overheat: int
    long_reverse: bool
    near: pd.Series  # ±PULLBACK_BAND_PCT 안의 지지 이평
    turning: bool
    turn_text: str
    true_pullback: bool


def _ma_state(daily: pd.DataFrame, strategy: str) -> _MaState:
    close = float(daily["close"].iloc[-1])
    mas = moving_averages(daily)
    ma = pd.Series(mas, dtype=float)
    above = [bool(x) for x in ma.iloc[:-1].to_numpy() > ma.iloc[1:].to_numpy()]  # NaN 비교는 False
    gaps = ((close / ma[[20, 60]] - 1) * 100).where(ma[[20, 60]] > 0)
    gap20 = float(gaps[20]) if pd.notna(gaps[20]) else 0.0
    ref = ma[[20, 60]]
    near = gaps[gaps.abs() <= PULLBACK_BAND_PCT].dropna()
    turning, turn_text = rsi_turn(daily)
    return _MaState(
        close=close,
        mas=mas,
        ma=ma,
        above=above,
        satisfied=sum(above),
        pairs=len(MA_PERIODS) - 1,
        gaps=gaps,
        gap20=gap20,
        overheat=2 if gap20 >= OVERHEAT_GAP_PCT[1] else 1 if gap20 >= OVERHEAT_GAP_PCT[0] else 0,
        long_reverse=bool(
            pd.notna(ma[120])
            and ref.notna().all()
            and ma[120] >= max(close, float(ref.max())) * (1 + LONG_REVERSE_MARGIN_PCT / 100)
        ),
        near=near,
        turning=turning,
        turn_text=turn_text,
        true_pullback=strategy == "pullback" and not near.empty and turning,
    )


def _array_text(s: _MaState) -> str:
    if s.long_reverse:
        return f"장기 역배열 (MA120 {s.ma[120]:,.0f}이 MA20·MA60·현재가 위에 위치하여 상승 저항 예상)"
    if s.satisfied == s.pairs:
        return "완전 정배열 (MA5 > MA10 > MA20 > MA60 > MA120)"
    if s.satisfied == 0:
        return "역배열 (단기 이평이 장기 이평 아래)"
    return f"부분 정배열 ({s.satisfied}/{s.pairs}쌍)"


def _support_text(s: _MaState) -> str:
    if not s.near.empty:
        p = int(s.near.abs().idxmin())
        return f"MA{p} 이격 {s.near[p]:+.1f}% (지지선 근접)"
    if s.gap20 < 0:
        return f"MA20 이격 {s.gap20:+.1f}% (MA20 하회, 지지 이탈)"
    return f"MA20 이격 {s.gap20:+.1f}% (주요 지지선과 이격 발생)"


def _recent_cross(diff: pd.Series, days: int | None = None) -> int:
    """최근 days(기본 MACD_TURN_DAYS) 거래일 안 0선 교차: +1 상향(현재 양수 유지) · -1 하향(현재 음수 유지) · 0 없음."""
    days = MACD_TURN_DAYS if days is None else days
    tail = diff.dropna().tail(days + 1).to_numpy()
    if len(tail) < 2:
        return 0
    pairs = list(zip(tail[:-1], tail[1:]))
    if tail[-1] > 0 and any(a <= 0 < b for a, b in pairs):
        return 1
    if tail[-1] < 0 and any(a >= 0 > b for a, b in pairs):
        return -1
    return 0


def _signal_lines(daily: pd.DataFrame) -> list[str]:
    """보조 지표 중 '지금 발생한 신호'만 (없으면 빈 목록)."""
    close = daily["close"].astype(float).reset_index(drop=True)
    high = daily["high"].astype(float).reset_index(drop=True)
    low = daily["low"].astype(float).reset_index(drop=True)
    out: list[str] = []

    r = rsi(close, 14).dropna()
    if len(r) >= RSI_TURN_LOOKBACK + 2:
        now, prev = float(r.iloc[-1]), float(r.iloc[-2])
        floor = float(r.iloc[-(RSI_TURN_LOOKBACK + 1) : -1].min())
        if floor < 30 <= now:
            out.append(f"RSI: 30 이하 침체권 탈출 ({floor:.1f} -> {now:.1f})")
        elif now < 30:
            out.append(f"RSI: {now:.1f} 침체권 (반등 대기)")
        elif now >= 70:
            out.append(f"RSI: {now:.1f} 과열권 (추격 매수 주의)")
        elif prev < 50 <= now:
            out.append(f"RSI: 50선 상향 돌파 ({prev:.1f} -> {now:.1f})")

    if len(close) >= 35:
        _, _, hist = macd(close)
        cross = _recent_cross(hist)
        if cross > 0:
            out.append(f"MACD: 최근 {MACD_TURN_DAYS}일 내 시그널선 상향 돌파 (골든크로스)")
        elif cross < 0:
            out.append(f"MACD: 최근 {MACD_TURN_DAYS}일 내 시그널선 하향 이탈 (데드크로스)")

    k, d = stochastic(high, low, close)
    k, d = k.reset_index(drop=True).astype(float), d.reset_index(drop=True).astype(float)
    if d.notna().sum() > MACD_TURN_DAYS:
        cross = _recent_cross(k - d)
        k_now, d_now = float(k.iloc[-1]), float(d.iloc[-1])
        if cross > 0 and d_now <= 30:
            out.append(f"스토캐스틱: 침체권 골든크로스 (%K {k_now:.0f} > %D {d_now:.0f})")
        elif cross < 0 and d_now >= 80:
            out.append(f"스토캐스틱: 과열권 데드크로스 (%K {k_now:.0f} < %D {d_now:.0f})")

    vol, factor = adjusted_volume(daily)
    if len(vol) >= 21:
        base = float(vol.iloc[-21:-1].mean())
        ratio = float(vol.iloc[-1]) / base if base > 0 else 0.0
        if ratio >= 2.0:
            out.append(f"거래량: 20일 평균 대비 {ratio:.1f}배 급증" + (" (장중 환산)" if factor < 1.0 else ""))
    return out


CHART_ITEMS = (("volume", "거래량"), ("chart", "이평·추세"), ("rsi", "RSI·MACD"), ("stoch", "스토캐스틱"))
_SIGNAL_ITEM = {"거래량": "volume", "RSI": "rsi", "MACD": "rsi", "스토캐스틱": "stoch"}


def _detail_rows(detail: str) -> tuple[dict[str, str], str]:
    """채점 근거 문자열 → ({'라벨': 내용}, 계산식). 근거는 '- 라벨: 내용' 줄과 '→ 계산식' 줄로 이뤄진다."""
    rows: dict[str, str] = {}
    calc = ""
    for line in detail.splitlines():
        text = line.strip()
        if text.startswith("→"):
            calc = text.lstrip("→").strip()
        elif text.startswith("- ") and ":" in text:
            key, value = text[2:].split(":", 1)
            rows[key.strip()] = value.strip()
    return rows, calc


def _pick_rows(rows: dict[str, str], keys: tuple[str, ...]) -> list[str]:
    return [f"{k}: {rows[k]}" for k in keys if rows.get(k)]


def _base_row(rows: dict[str, str]) -> list[str]:
    """'기본 4점: 사유' 줄 (라벨에 점수가 들어 있어 접두어로 찾는다)."""
    return [f"{k}: {v}" for k, v in rows.items() if k.startswith("기본")][:1]


def chart_sections(
    daily: pd.DataFrame,
    strategy: str = DEFAULT_STRATEGY,
    *,
    currency: str = "KRW",
    items: dict[str, tuple[int, str]] | None = None,
) -> dict[str, list[str]]:
    """리포트용 차트 근거 — 차트 점수를 이루는 4개 채점 항목별 {항목 키: 하위 줄}.
    items 는 score_chart_items 결과 (없으면 다시 채점). 각 항목 마지막 줄은 '점수 산출: …' 계산식.
    볼린저(이평·추세 가점)·매물대(점수 미반영, 손절·목표 산출용)는 이평·추세에, MACD 는 RSI 에,
    보조 지표 '지금 발생한 신호'는 해당 항목에 붙인다."""
    items = items or score_chart_items(daily, strategy)
    rows = {key: _detail_rows(items[key][1]) if key in items else ({}, "") for key, _ in CHART_ITEMS}
    signals: dict[str, list[str]] = {key: [] for key, _ in CHART_ITEMS}
    for line in _signal_lines(daily):
        signals[_SIGNAL_ITEM.get(line.split(":", 1)[0], "rsi")].append(f"신호 {line}")

    vol_rows, vol_calc = rows["volume"]
    volume = _pick_rows(vol_rows, ("당일 거래", "거래 추세")) + _base_row(vol_rows)
    volume += _pick_rows(vol_rows, ("대량 거래", "거래 방향"))
    if "거래량 건조" in vol_calc:
        volume += _pick_rows(vol_rows, ("거래량 건조",))
    if "OBV" in vol_calc:
        volume += _pick_rows(vol_rows, ("OBV 분석",))

    s = _ma_state(daily, strategy)
    chart_rows, chart_calc = rows["chart"]
    trend = [f"이평 배열: {_array_text(s)}", f"지지 여부: {_support_text(s)}"]
    if s.overheat:
        trend.append(f"이격 과열: MA20 {s.gap20:+.1f}% -> 추격 매수 위험 (-{s.overheat}점)")
    if s.long_reverse:
        trend += _pick_rows(chart_rows, ("장기 역배열",))
    if strategy == "pullback" and not s.near.empty:
        trend.append(
            f"눌림 판정: True Pullback 충족 (+{TRUE_PULLBACK_BONUS}점)"
            if s.true_pullback
            else "눌림 판정: 지지선 근접, RSI 상승 반전 대기"
        )
    trend += [f"볼린저 {line}" for line in _bollinger_lines(daily, strategy)]
    profile = [
        line.replace("지지 매물대", "매물대 지지").replace("저항 매물대", "매물대 저항").replace("POC (최대 거래가)", "매물대 POC")
        for line in _profile_lines(volume_zones(daily), s.close, currency)
    ]
    if profile:
        profile[-1] += " (매물대는 점수 미반영 · 손절·목표가 산출용)"
    trend += profile

    rsi_rows, rsi_calc = rows["rsi"]
    rsi_lines = _pick_rows(rsi_rows, ("현재", "MACD(12,26,9)")) + _base_row(rsi_rows)
    stoch_rows, stoch_calc = rows["stoch"]
    stoch_lines = _pick_rows(stoch_rows, ("현재", "교차"))

    out = {"volume": volume, "chart": trend, "rsi": rsi_lines, "stoch": stoch_lines}
    calcs = {"volume": vol_calc, "chart": chart_calc, "rsi": rsi_calc, "stoch": stoch_calc}
    for key, _ in CHART_ITEMS:
        out[key] += signals[key]
        if calcs[key]:
            out[key].append(f"점수 산출: {calcs[key]}")
    return out


# ---------------------------------------------------------------------------
# ④ RSI
# ---------------------------------------------------------------------------


def score_rsi(daily: pd.DataFrame, strategy: str = DEFAULT_STRATEGY, uptrend: bool = True) -> tuple[int, str]:
    """
    RSI(14). now/prev = 오늘·전일, rising = now > prev

    [pullback 눌림목]
      5점: rising AND now ≤ 70 AND (10일 최저 < 30 ≤ now 과매도 탈출 OR prev < 50 ≤ now 50선 돌파)
      4점: rising AND 40 ≤ now ≤ 60
      3점: 50 ≤ now ≤ 70 OR (rising AND 30 ≤ now < 40)
      2점: now > 70 OR 30 ≤ now < 50
      1점: 그 외 (now < 30)
      MACD 보조 가점 +1: 단기 반등(RSI 상승 또는 %K > %D) AND MACD(12,26,9) 히스토그램이
        최근 3일 안에 양전환 OR 음수 폭 2일 연속 축소
      하락·횡보 추세(MA20 ≤ MA60)이면 가점 포함 최대 3점 (추세 없는 반등은 신뢰도 낮음)

    [trend 추세추종]
      5점: rising AND 55 ≤ now ≤ 75 AND 20일 최저 ≥ 40  (강세 유지하며 상승, 눌림도 얕음)
      4점: rising AND 50 ≤ now ≤ 80
      3점: 50 ≤ now ≤ 80
      2점: now > 80 (극단 과열) OR 40 ≤ now < 50 (모멘텀 약화)
      1점: now < 40
    """
    series = rsi(daily["close"].astype(float), 14).dropna()
    if len(series) < 20:
        return 1, "RSI 계산 불가 (일봉 부족)"
    now, prev = float(series.iloc[-1]), float(series.iloc[-2])
    low10 = float(series.tail(10).min())
    low20 = float(series.tail(20).min())
    rising = now > prev

    if strategy == "trend":
        if rising and 55 <= now <= 75 and low20 >= 40:
            score, reason = 5, f"강세 구간 상승 중, 20일 최저 {low20:.1f} ≥ 40 → 추세 견조"
        elif rising and 50 <= now <= 80:
            score, reason = 4, "50~80 강세 구간에서 상승 중"
        elif 50 <= now <= 80:
            score, reason = 3, "50~80 강세 구간 유지 (상승 둔화)"
        elif now > 80:
            score, reason = 2, "80 초과 극단 과열"
        elif now >= 40:
            score, reason = 2, "40~50 모멘텀 약화 (50 하회)"
        else:
            score, reason = 1, "40 미만 약세 → 추세추종 부적합"
        extra = f"20일 최저 {low20:.1f}"
    else:
        oversold_escape = low10 < 30 <= now
        cross50 = prev < 50 <= now
        if rising and now <= 70 and oversold_escape:
            score, reason = 5, f"최근 10일 과매도(최저 {low10:.1f} < 30) 후 30 회복·상승 중 → 반등 초입"
        elif rising and now <= 70 and cross50:
            score, reason = 5, f"전일 {prev:.1f} → 오늘 {now:.1f}, 50선 상향 돌파 → 상승 추세 전환"
        elif rising and 40 <= now <= 60:
            score, reason = 4, "40~60 중립 구간에서 상승 중 → 과열 전 상승 여력"
        elif 50 <= now <= 70:
            score, reason = 3, "50~70 강세 구간 유지 (과열 70 전)"
        elif rising and 30 <= now < 40:
            score, reason = 3, "30~40 바닥권에서 반등 중"
        elif now > 70:
            score, reason = 2, "70 초과 과매수 → 단기 조정 위험"
        elif 30 <= now < 50:
            score, reason = 2, "30~50 약세 구간에서 하락·횡보 중"
        else:
            score, reason = 1, "30 미만 과매도 진행 중, 반등 신호 없음"
        extra = f"10일 최저 {low10:.1f}"

    macd_hit, macd_text = _macd_confirm(daily, rising)
    pullback = strategy == "pullback"
    macd_adj = 1 if pullback and macd_hit else 0
    base = score
    cap = 5 if uptrend or not pullback else 3
    score = _clamp(min(base + macd_adj, cap))
    if not pullback:
        macd_verdict = "눌림목 전략 전용 (추세추종 미적용)"
    else:
        macd_verdict = "보조 가점 +1" if macd_hit else "가점 없음"
    limit = "하락·횡보 추세 최대 3점" if cap == 3 and base + macd_adj > 3 else "1~5점 제한"
    arrow = "↑상승" if rising else "↓하락"
    return score, "\n".join(
        [
            f"- 현재: RSI {now:.1f} (전일 {prev:.1f}, {arrow} {now - prev:+.2f}), {extra}",
            f"- MACD(12,26,9): {macd_text} → {macd_verdict}",
            f"- 추세: {_trend_cap_text(strategy, uptrend)}",
            f"- 판정 기준: {_RSI_RULES[strategy]}",
            f"- 기본 {base}점: {reason}",
            f"→ {_calc_text(base, [('MACD', macd_adj)], score, limit)}",
        ]
    )


def _macd_confirm(daily: pd.DataFrame, rsi_rising: bool) -> tuple[bool, str]:
    """단기 반등(RSI 상승 또는 스토캐스틱 %K>%D) 중 MACD 히스토그램 양전환(3일 내) 또는 음수 폭 2일 연속 축소."""
    close = daily["close"].astype(float).reset_index(drop=True)
    _, _, hist = macd(close)
    hist = hist.iloc[26:]  # EMA 워밍업 구간 제외
    if len(hist) < MACD_TURN_DAYS + 2:
        return False, "계산 불가 (일봉 부족)"
    k, d = stochastic(daily["high"], daily["low"], daily["close"], 14, 3, 3)
    stoch_up = bool(pd.notna(k.iloc[-1]) and pd.notna(d.iloc[-1]) and k.iloc[-1] > d.iloc[-1])
    short_rebound = rsi_rising or stoch_up
    h = hist.to_numpy()
    turned_pos = h[-1] > 0 and bool((h[-1 - MACD_TURN_DAYS : -1] <= 0).any())
    shrinking = h[-1] < 0 and h[-1] > h[-2] > h[-3]
    if turned_pos:
        state = f"최근 {MACD_TURN_DAYS}일 안에 양(+) 전환"
    elif shrinking:
        state = "음수 폭 2일 연속 축소, 하락 모멘텀 약화"
    elif h[-1] > 0:
        state = "양(+) 유지" + (" · 확대" if h[-1] > h[-2] else " · 축소")
    else:
        state = "음수 폭 확대·정체 (하락 모멘텀 지속)"
    flow = " → ".join(f"{v:+,.1f}" for v in h[-3:])
    rebound = (
        "단기 반등 O (" + " · ".join(n for n, ok in (("RSI↑", rsi_rising), ("%K>%D", stoch_up)) if ok) + ")"
        if short_rebound
        else "단기 반등 X (RSI 하락 · %K<%D)"
    )
    return short_rebound and (turned_pos or shrinking), f"히스토그램 {flow} ({state}) / {rebound}"


_RSI_RULES = {
    "pullback": "5점 과매도(30↓) 탈출·50선 돌파 / 4점 40~60 상승 / 3점 50~70 유지·30~40 반등 / 2점 70↑·30~50 약세 / 1점 30↓",
    "trend": "5점 55~75 상승 & 20일 최저 40↑ / 4점 50~80 상승 / 3점 50~80 유지 / 2점 80↑·40~50 / 1점 40↓",
}
_STOCH_RULES = {
    "pullback": "5점 과매도(%D 30↓) 골든크로스 / 4점 골든크로스 & %K 80↓ / 3점 %K>%D / 2점 %K 80↑·20↓ / 1점 데드크로스",
    "trend": "5점 골든크로스 & %K 50↑ / 4점 %K>%D & 50↑ / 3점 %K>%D & 50↓ / 2점 %K<%D & 50↑ / 1점 %K<%D & 50↓",
}


def _trend_cap_text(strategy: str, uptrend: bool) -> str:
    if strategy == "trend":
        return "추세추종은 추세 상한 없음"
    if uptrend:
        return "상승 추세 (MA20 > MA60) → 반등 신뢰, 최대 5점"
    return "하락·횡보 추세 (MA20 ≤ MA60) → 추세 없는 반등은 신뢰도 낮아 최대 3점"


# ---------------------------------------------------------------------------
# ⑤ 스토캐스틱
# ---------------------------------------------------------------------------


def score_stochastic(
    daily: pd.DataFrame, strategy: str = DEFAULT_STRATEGY, uptrend: bool = True
) -> tuple[int, str]:
    """
    Stochastic Slow(14,3,3). 골든크로스 = 전일 %K ≤ %D → 당일 %K > %D, 최근 3거래일 이내

    [pullback 눌림목]
      5점: 골든크로스 AND 그날 %D ≤ 30 AND 현재 %K > %D   (과매도권 골든크로스)
      4점: 골든크로스 AND 현재 %K > %D AND %K < 80
      3점: %K > %D AND %K < 80
      2점: %K ≥ 80 OR (%K ≤ %D AND %K < 20)
      1점: 그 외 (데드크로스 흐름)
      하락·횡보 추세(MA20 ≤ MA60)이면 최대 3점

    [trend 추세추종]  (과열 80↑을 감점하지 않음 — 강한 추세는 고점권에 오래 머묾)
      5점: 골든크로스 AND 현재 %K ≥ 50        (강세권 재가속)
      4점: %K > %D AND %K ≥ 50               (강세권 유지)
      3점: %K > %D AND %K < 50               (상승 전환 중)
      2점: %K ≤ %D AND %K ≥ 50               (강세권 내 단기 조정)
      1점: %K ≤ %D AND %K < 50               (약세권 하락)
    """
    k, d = stochastic(daily["high"], daily["low"], daily["close"], 14, 3, 3)
    frame = pd.DataFrame({"k": k, "d": d}).dropna()
    if len(frame) < 5:
        return 1, "스토캐스틱 계산 불가 (일봉 부족)"
    k_now, d_now = float(frame["k"].iloc[-1]), float(frame["d"].iloc[-1])
    cross = (frame["k"].shift(1) <= frame["d"].shift(1)) & (frame["k"] > frame["d"])
    recent = cross.iloc[-3:].to_numpy()
    gc_d: float | None = None
    gc_ago = 0
    if recent.any():
        gc_ago = 2 - int(recent.nonzero()[0][-1])
        gc_d = float(frame["d"].iloc[-1 - gc_ago])
    up = k_now > d_now
    when = "오늘" if gc_ago == 0 else f"{gc_ago}일 전"

    if strategy == "trend":
        if gc_d is not None and up and k_now >= 50:
            score, reason = 5, f"{when} 골든크로스 + %K 50 이상 → 강세권 재가속"
        elif up and k_now >= 50:
            score, reason = 4, "%K > %D, 50 이상 강세권 유지"
        elif up:
            score, reason = 3, "%K > %D 상승 전환 중 (아직 50 미만)"
        elif k_now >= 50:
            score, reason = 2, "강세권 내 단기 조정 (%K < %D)"
        else:
            score, reason = 1, "%K < %D, 50 미만 약세권 하락"
    else:
        if gc_d is not None and gc_d <= 30 and up:
            score, reason = 5, f"{when} 과매도권(%D {gc_d:.1f} ≤ 30)에서 골든크로스 → 강한 반등 신호"
        elif gc_d is not None and up and k_now < 80:
            score, reason = 4, f"{when} 골든크로스(%D {gc_d:.1f}), %K 80 미만 → 상승 전환"
        elif up and k_now < 80:
            score, reason = 3, "%K > %D 상승 흐름 유지 (최근 3일 골든크로스 없음, 과열 80 전)"
        elif k_now >= 80:
            score, reason = 2, "%K 80 이상 과열 구간 → 단기 조정 위험"
        elif not up and k_now < 20:
            score, reason = 2, "%K 20 미만 과매도권, 골든크로스 전 → 반등 대기"
        else:
            score, reason = 1, "%K < %D 데드크로스 흐름 → 하락 모멘텀"
        if not uptrend and score > 3:
            reason += " / 하락·횡보 추세(MA20 ≤ MA60)라 최대 3점"
            score = 3
    pos = "%K > %D" if up else "%K < %D"
    gc = f"{when} 골든크로스 (그날 %D {gc_d:.1f})" if gc_d is not None else "최근 3일 골든크로스 없음"
    k_prev, d_prev = float(frame["k"].iloc[-2]), float(frame["d"].iloc[-2])
    return score, "\n".join(
        [
            f"- 현재: %K {k_now:.1f} / %D {d_now:.1f} ({pos}), 전일 %K {k_prev:.1f} / %D {d_prev:.1f}",
            f"- 교차: {gc}",
            f"- 추세: {_trend_cap_text(strategy, uptrend)}",
            f"- 판정 기준: {_STOCH_RULES[strategy]}",
            f"→ {score}점: {reason}",
        ]
    )


# ---------------------------------------------------------------------------
# 가격 지표·매매 계획
# ---------------------------------------------------------------------------


def price_metrics(daily: pd.DataFrame) -> dict[str, float]:
    """수익률·60일 범위 내 위치·20일 변동성·MA20 이격·ATR (단위 %는 %값)."""
    from utils.formatters import to_float

    close = daily["close"].astype(float)
    c = to_float(close.iloc[-1], None)
    if c is None or c <= 0:
        return {}
    out: dict[str, float] = {"close": c}
    for days in (5, 20, 60):
        if len(close) > days:
            prev = to_float(close.iloc[-1 - days], None)
            if prev and prev > 0:
                out[f"ret{days}"] = (c / prev - 1) * 100
    hi = to_float(daily["high"].tail(LOOKBACK_DAYS).max(), None)
    lo = to_float(daily["low"].tail(LOOKBACK_DAYS).min(), None)
    if hi is not None and lo is not None and hi > lo:
        out["pos60"] = (c - lo) / (hi - lo) * 100
    if len(close) > 20:
        vol = to_float(close.pct_change().tail(20).std() * 100, None)
        if vol is not None:
            out["vol20"] = vol
        ma20 = to_float(close.tail(20).mean(), None)
        if ma20 and ma20 > 0:
            out["gap_ma20"] = (c / ma20 - 1) * 100
    atr_series = atr(daily["high"].astype(float), daily["low"].astype(float), close, 14).dropna()
    if len(atr_series):
        atr14 = to_float(atr_series.iloc[-1], None)
        if atr14 is not None and atr14 > 0:
            out["atr14"] = atr14
            out["atr_pct"] = atr14 / c * 100
    for p, value in moving_averages(daily).items():
        if p in (20, 60, 120) and pd.notna(value):
            mv = to_float(value, None)
            if mv is not None:
                out[f"ma{p}"] = mv
    low20 = to_float(daily["low"].tail(20).min(), None)
    if low20 is not None:
        out["low20"] = low20
    if hi is not None:
        out["high60"] = hi
    return out


def _merged_label(levels: dict[str, float], key: str) -> str:
    """고른 근거 + 1.5% 안에 겹친 다른 근거 ('매물대/MA20'), 매물대를 앞에."""
    ref = levels[key]
    names = [key] + [k for k, v in levels.items() if k != key and abs(v / ref - 1) * 100 <= PLAN_MERGE_PCT]
    return "/".join(sorted(names, key=lambda n: n != "매물대"))


def trade_plan(metrics: dict[str, float], profile: dict | None = None) -> dict[str, float | str | bool]:
    """
    이평·매물대 지지·저항 + ATR(14) 동적 매매 계획 (호가 단위 정렬).
      진입 = 현재가
      지지 후보 = 현재가 아래 MA20·MA60·MA120 (현재가 +1.5% 이내에서 시험 중인 MA20 포함)
                + 현재가 아래(또는 현재가를 품은) 가장 가까운 두터운 매물대(HVN) 하단
      손절 = 가장 가까운 지지 × 0.99 (없으면 20일 저점 × 0.99, 그것도 없으면 현재가 − ATR×2)
             손절폭이 ATR×2.5 를 넘으면 현재가 − ATR×2.5 로 좁히고, ATR×1 미만이면 ATR×1 로 넓힘
      저항 후보 = 현재가 위 MA60·MA120 + 현재가 위 가장 가까운 두터운 매물대 하단
      목표 = 가장 가까운 저항 (없으면 60일 고점, 그것도 없으면 현재가 + ATR×3)
             목표 여력이 ATR×1.5 미만이면 low_reward = True (총점 감점)
      고른 지지·저항과 1.5% 안에 겹친 근거는 라벨에 함께 표시 (예: 매물대/MA20 하향이탈)
      손익비(R/R) = (목표 − 진입) ÷ (진입 − 손절)
    """
    c = metrics.get("close")
    a = metrics.get("atr14")
    if not c or not a:
        return {}

    supports = {f"MA{p}": metrics[f"ma{p}"] for p in (20, 60, 120) if 0 < metrics.get(f"ma{p}", 0) < c}
    # MA20 은 현재가 +1.5% 이내면 시험 중인 지지선 (MA60·MA120 은 목표 저항으로 쓰므로 제외)
    ma20 = metrics.get("ma20", 0)
    if c <= ma20 < c * (1 + PULLBACK_BAND_PCT / 100) and ma20 * (1 - PLAN_STOP_BUFFER) < c:
        supports["MA20"] = ma20
    zone_sup, zone_res = zone_levels(profile or {}, c)
    if zone_sup is not None:
        supports["매물대"] = float(zone_sup["lo"])

    def pct(v: float) -> str:
        return f"{v:,.0f}({(v / c - 1) * 100:+.1f}%)"

    def name(key: str) -> str:
        return "매물대 하단" if key == "매물대" else key

    basis = [
        f"- ATR(14): {a:,.0f}원 (현재가의 {a / c * 100:.1f}%) = 하루 평균 변동폭",
        f"- 매물대(60일 {VP_BINS}구간, 평균×{VP_HVN_RATIO:g}↑ = 두터운 매물대): {_profile_text(profile or {}, c)}",
        "- 지지 후보: "
        + (
            " · ".join(f"{name(k)} {pct(v)}" for k, v in sorted(supports.items(), key=lambda kv: -kv[1]))
            or "현재가 아래 이평·매물대 없음"
        ),
    ]
    if supports:
        support_key = max(supports, key=supports.get)
        stop_raw = supports[support_key] * (1 - PLAN_STOP_BUFFER)
        stop_label = f"{_merged_label(supports, support_key)} 하향이탈"
        basis.append(
            f"- 손절 기준: 가장 가까운 {name(support_key)} {supports[support_key]:,.0f} × 0.99 = {stop_raw:,.0f}"
        )
    elif 0 < metrics.get("low20", 0) < c:
        stop_raw = metrics["low20"] * (1 - PLAN_STOP_BUFFER)
        stop_label = "20일 저점 이탈"
        basis.append(f"- 손절 기준: 지지 이평·매물대 없음 → 20일 저점 {metrics['low20']:,.0f} × 0.99 = {stop_raw:,.0f}")
    else:
        stop_raw = c - PLAN_FALLBACK_STOP_ATR * a
        stop_label = f"지지 이평 없음 · ATR×{PLAN_FALLBACK_STOP_ATR:g}"
        basis.append(f"- 손절 기준: 지지선 없음 → 현재가 − ATR×{PLAN_FALLBACK_STOP_ATR:g} = {stop_raw:,.0f}")
    stop_atr = (c - stop_raw) / a
    narrowed = c - stop_raw > PLAN_MAX_STOP_ATR * a
    if narrowed:
        stop_label = f"{stop_label}가 ATR×{PLAN_MAX_STOP_ATR:g} 초과 → ATR×{PLAN_MAX_STOP_ATR:g}로 축소"
        stop_raw = c - PLAN_MAX_STOP_ATR * a
        basis.append(
            f"- 손절폭 조정: ATR×{stop_atr:.2f} > ATR×{PLAN_MAX_STOP_ATR:g} → 손실 과다, "
            f"현재가 − ATR×{PLAN_MAX_STOP_ATR:g} = {stop_raw:,.0f} 로 축소"
        )
    elif c - stop_raw < PLAN_MIN_STOP_ATR * a:
        stop_label = f"{stop_label}가 ATR×{PLAN_MIN_STOP_ATR:g} 미만 → ATR×{PLAN_MIN_STOP_ATR:g}로 확대"
        stop_raw = c - PLAN_MIN_STOP_ATR * a
        basis.append(
            f"- 손절폭 조정: ATR×{stop_atr:.2f} < ATR×{PLAN_MIN_STOP_ATR:g} → 하루 흔들림에 걸림, "
            f"현재가 − ATR×{PLAN_MIN_STOP_ATR:g} = {stop_raw:,.0f} 로 확대"
        )
    else:
        basis.append(
            f"- 손절폭: ATR×{stop_atr:.2f} (허용 ATR×{PLAN_MIN_STOP_ATR:g}~{PLAN_MAX_STOP_ATR:g}) → 그대로 사용"
        )

    resists = {f"MA{p}": metrics[f"ma{p}"] for p in (60, 120) if metrics.get(f"ma{p}", 0) > c}
    if zone_res is not None:
        resists["매물대"] = float(zone_res["lo"])
    basis.append(
        "- 저항 후보: "
        + (
            " · ".join(f"{name(k)} {pct(v)}" for k, v in sorted(resists.items(), key=lambda kv: kv[1]))
            or "현재가 위 MA60·MA120·매물대 없음"
        )
    )
    if resists:
        target_key = min(resists, key=resists.get)
        target_raw = resists[target_key]
        basis.append(f"- 목표 기준: 가장 가까운 저항 {name(target_key)} {target_raw:,.0f} (1차 목표)")
        target_label = _merged_label(resists, target_key).replace("매물대", "상단 매물대") + " 저항"
    elif metrics.get("high60", 0) > c:
        target_raw = metrics["high60"]
        target_label = "60일 고점 저항"
        basis.append(f"- 목표 기준: 위 장기 이평·매물대 없음 → 60일 고점 {target_raw:,.0f}")
    else:
        target_raw = c + PLAN_FALLBACK_TARGET_ATR * a
        target_label = f"위 저항 없음 · ATR×{PLAN_FALLBACK_TARGET_ATR:g}"
        basis.append(f"- 목표 기준: 위 저항 없음(신고가권) → 현재가 + ATR×{PLAN_FALLBACK_TARGET_ATR:g} = {target_raw:,.0f}")
    low_reward = target_raw - c < PLAN_MIN_TARGET_ATR * a
    reward_atr = (target_raw - c) / a
    basis.append(
        f"- 목표 여력: ATR×{reward_atr:.2f} "
        + (
            f"< ATR×{PLAN_MIN_TARGET_ATR:g} → 기대 수익 부족, 총점 {LOW_REWARD_PENALTY}"
            if low_reward
            else f"≥ ATR×{PLAN_MIN_TARGET_ATR:g} → 감점 없음"
        )
    )

    stop = float(align_krx_price(int(stop_raw)))
    target = float(max(align_krx_price_up(math.ceil(target_raw)), align_krx_price_up(int(c) + 1)))
    risk = c - stop
    rr = (target - c) / risk if risk > 0 else 0.0
    basis.append(
        f"- 손익비: (목표 {target:,.0f} − 진입 {c:,.0f}) ÷ (진입 − 손절 {stop:,.0f}) = {rr:.1f}배 (호가 단위 정렬 후)"
    )
    return {
        "entry": c,
        "stop": stop,
        "target": target,
        "stop_pct": (stop / c - 1) * 100,
        "target_pct": (target / c - 1) * 100,
        "stop_label": stop_label,
        "target_label": target_label,
        "rr": rr,
        "narrowed": narrowed,
        "low_reward": low_reward,
        "atr": a,
        "basis": basis,
    }


def plan_text(plan: dict) -> tuple[str, str]:
    """(🎯 타점 한 줄 본문, 손익비 한 줄) — 텔레그램·터미널 공용 일반 텍스트."""
    head = (
        f"진입 {plan['entry']:,.0f} · 손절 {plan['stop']:,.0f} ({plan['stop_label']}, {plan['stop_pct']:+.1f}%)"
        f" · 목표 {plan['target']:,.0f} ({plan['target_label']}, {plan['target_pct']:+.1f}%)"
    )
    rr = f"손익비(R/R Ratio): {plan['rr']:.1f}배"
    if plan.get("low_reward"):
        rr += f" · 목표 여력 ATR×{PLAN_MIN_TARGET_ATR:g} 미만 → 총점 {LOW_REWARD_PENALTY}"
    return head, rr


def score_chart_items(daily: pd.DataFrame, strategy: str = DEFAULT_STRATEGY) -> dict[str, tuple[int, str]]:
    """일봉만으로 채점하는 기술적 4개 항목 {attr: (점수, 근거)} — recmchart."""
    config_loader.maybe_reload()
    uptrend = is_uptrend(daily)
    return {
        "volume": score_volume(daily, strategy),
        "chart": score_chart(daily, strategy),
        "rsi": score_rsi(daily, strategy, uptrend),
        "stoch": score_stochastic(daily, strategy, uptrend),
    }


def score_all(
    daily: pd.DataFrame, supply: pd.DataFrame, strategy: str = DEFAULT_STRATEGY
) -> dict[str, tuple[int, str]]:
    """규칙 기반 5개 항목 {attr: (점수, 근거)}."""
    return {"supply": score_supply(supply, daily), **score_chart_items(daily, strategy)}


# ---------------------------------------------------------------------------
# 보유 종목 추가 매수(Scaling In) 판정
# ---------------------------------------------------------------------------

AVG_DOWN_BP = -500  # 수익률 ≤ -5% = 물타기 구간
PYRAMID_BP = 300  # 수익률 ≥ +3% = 불타기 구간
AVG_DOWN_OK_PTS = 5
AVG_DOWN_BLOCK_PTS = -30
PYRAMID_PTS = 10
BREAKOUT_VOL_RATIO = 1.5  # 돌파·신고가 거래량 ≥ 직전 20일 평균 × 1.5
BREAKOUT_CROSS_DAYS = 3  # 최근 3일 안에 POC 아래 → 위로 돌파
HIGH_LOOKBACK_DAYS = 60
LEADER_20D_PCT = 20.0  # 주포 강한 순매수: 20일 누적 ≥ 평균 거래대금의 20%
LEADER_60D_PCT = 30.0  # 60일 누적 ≥ 30%


def breakout_signal(daily: pd.DataFrame) -> tuple[bool, str]:
    """(POC 돌파 또는 60일 신고가 + 거래량 동반, 근거)."""
    if len(daily) < VP_DAYS // 2:
        return False, "일봉 부족"
    past = daily.iloc[:-1]
    close = daily["close"].astype(float)
    volume = daily["volume"].astype(float)
    avg_vol = float(volume.iloc[-21:-1].mean() or 0)
    ratio = float(volume.iloc[-1]) / avg_vol if avg_vol > 0 else 0.0
    vol_ok = ratio >= BREAKOUT_VOL_RATIO
    profile = volume_zones(past)
    poc = profile.get("poc") if profile else None
    recent = close.iloc[-BREAKOUT_CROSS_DAYS - 1 : -1]
    poc_break = poc is not None and close.iloc[-1] > poc and float(recent.min()) <= poc
    high60 = float(past["high"].astype(float).tail(HIGH_LOOKBACK_DAYS).max())
    new_high = float(daily["high"].iloc[-1]) >= high60
    parts = []
    if poc_break:
        parts.append(f"POC {poc:,.0f}원 돌파")
    if new_high:
        parts.append(f"{HIGH_LOOKBACK_DAYS}일 신고가({high60:,.0f}원) 갱신")
    vol = f"거래량 20일 평균 {ratio:.1f}배"
    ok = bool(parts) and vol_ok
    if ok:
        return True, f"{'·'.join(parts)} + {vol}"
    if parts:
        return False, f"{'·'.join(parts)}이나 {vol} (< {BREAKOUT_VOL_RATIO:g}배)"
    where = f"POC {poc:,.0f}원" if poc is not None else "POC 없음"
    return False, f"돌파 없음 ({where} · {HIGH_LOOKBACK_DAYS}일 고가 {high60:,.0f}원 · {vol})"


@dataclass
class ScaleIn:
    """추천 종목의 보유 여부·추매 판정. kind: new / add / average_down / pyramid / blocked / locked."""

    kind: str
    adjust: int = 0
    reason: str = ""
    qty: int = 0
    avg_price: int = 0
    return_bp: int = 0
    weight_bp: int = 0
    room: int = 0  # Max Weight 까지 추가 매수 가능 금액 (원)

    @property
    def held(self) -> bool:
        return self.kind != "new"

    @property
    def can_buy(self) -> bool:
        return self.kind not in ("blocked", "locked")

    @property
    def label(self) -> str:
        return {
            "new": "신규 매수",
            "add": "추매",
            "average_down": "추매 (물타기 승인)",
            "pyramid": "추매 (불타기 · 추세 추종)",
            "blocked": "추매 차단 (물타기 금지)",
            "locked": "추매 차단 (비중 한도)",
        }[self.kind]

    @property
    def holding_text(self) -> str:
        """'보유 12주 · 평단 65,000원 (-8.50%) · 비중 12.34%'."""
        if not self.held:
            return "미보유"
        from trading.portfolio_manager import bp_text

        return f"보유 {self.qty:,}주 · 평단 {self.avg_price:,}원 ({bp_text(self.return_bp)}) · 비중 {bp_text(self.weight_bp)}"

    @property
    def score_text(self) -> str:
        pts = f"{self.adjust:+d}" if self.adjust else "보정 없음"
        return f"추매 {pts} — {self.label}: {self.reason}" if self.held else "신규 매수 (추매 보정 없음)"


def evaluate_additional_buy(
    code: str,
    portfolio: Portfolio,
    daily: pd.DataFrame,
    sector: SectorStatus | None = None,
    windows: SupplyWindows | None = None,
) -> ScaleIn:
    """보유 종목이 다시 추천됐을 때 추매 적합도.

      비중 락   : Max Weight(20%)까지 1주도 못 사면 차단
      물타기    : 수익률 ≤ -5% → 업종 5일 상승 + 주포 20일·60일 강한 순매수 모두 충족 시 +5, 아니면 -30 (차단)
      불타기    : 수익률 ≥ +3% → POC 돌파·60일 신고가 + 거래량 1.5배 동반 시 +10 (추세 추종 추매)
      그 사이   : 일반 추매 (보정 없음)
    """
    from trading.portfolio_manager import MAX_WEIGHT_PCT, bp_text

    pos = portfolio.position(code)
    if pos is None:
        return ScaleIn("new")
    price = int(daily["close"].iloc[-1]) if len(daily) else pos.price
    ret_bp = (price - pos.avg_price) * 10_000 // pos.avg_price if pos.avg_price > 0 else 0
    out = ScaleIn("add", qty=pos.qty, avg_price=pos.avg_price, return_bp=ret_bp,
                  weight_bp=portfolio.weight_bp(code), room=portfolio.room(code))
    ret = bp_text(ret_bp)
    if portfolio.locked(code, price):
        out.kind = "locked"
        out.reason = f"이미 계좌 최대 한도 {MAX_WEIGHT_PCT}% 도달 (비중 {bp_text(out.weight_bp)}) → 비중 초과 방지"
        return out
    if ret_bp <= AVG_DOWN_BP:
        sector_ok = sector is not None and sector.trend == "up"
        p20 = windows.pct(20) if windows else None
        p60 = windows.pct(60) if windows else None
        flow_ok = p20 is not None and p60 is not None and p20 >= LEADER_20D_PCT and p60 >= LEADER_60D_PCT
        sector_text = f"섹터 {sector.name} 5일 {sector.ret5:+.1f}%" if sector and sector.ret5 is not None else "섹터 미확인"
        flow_text = (
            f"주포 20일 {p20:+.0f}%·60일 {p60:+.0f}% (기준 +{LEADER_20D_PCT:g}%·+{LEADER_60D_PCT:g}%)"
            if p20 is not None
            else "주포 수급 미확인"
        )
        if sector_ok and flow_ok:
            out.kind, out.adjust = "average_down", AVG_DOWN_OK_PTS
            out.reason = f"평단 {pos.avg_price:,}원 ({ret} 손실 구간이나 섹터 랠리/주포 유입으로 추매 판정: {sector_text} · {flow_text})"
        else:
            miss = [t for ok, t in ((sector_ok, f"{sector_text} 상승 아님"), (flow_ok, f"{flow_text} 미달")) if not ok]
            out.kind, out.adjust = "blocked", AVG_DOWN_BLOCK_PTS
            out.reason = f"평단 {pos.avg_price:,}원 ({ret}) 떨어지는 칼날 — {' · '.join(miss)}"
        return out
    if ret_bp >= PYRAMID_BP:
        ok, why = breakout_signal(daily)
        if ok:
            out.kind, out.adjust = "pyramid", PYRAMID_PTS
            out.reason = f"평단 {pos.avg_price:,}원 ({ret} 수익 구간) {why}"
        else:
            out.reason = f"평단 {pos.avg_price:,}원 ({ret} 수익 구간) 불타기 모멘텀 미확인: {why}"
        return out
    out.reason = f"평단 {pos.avg_price:,}원 ({ret}) 일반 추매 구간"
    return out


# ---------------------------------------------------------------------------
# Panic 시장 추매(저가 매수) 판정
# ---------------------------------------------------------------------------

PANIC_SUPPORT_LOW_BP = -300  # 지지선 대비 -3% ~ +2% 안이면 '지지 근접'
PANIC_SUPPORT_HIGH_BP = 200
PANIC_SUPPORT_MA = 120
PANIC_BUDGET_PCT = 30  # 일반 배정액 대비 (1/3 분할 첫 진입)
PANIC_BUDGET_STRONG_PCT = 50
PANIC_STRONG_REBOUND = 70  # 반등 점수 ≥ 70 이면 50%
PANIC_LOW_STOP_BP = 100  # 패닉 손절가: 당일 저가 -1%
PANIC_AVG_STOP_PCT = 93  # 또는 (새) 평단 × 93% 중 높은 값
LEADER_AVG_DAYS = 60
PANIC_CONDITIONS = 4
PANIC_WEEK_DAYS = 5
PANIC_WEEK_COMPANY_GAP = 8.0  # 종목 5일 − 업종(없으면 지수) 5일 ≤ -8%p → 💣 주간 개별 급락
PANIC_KNIFE_WEEK_PCT = -10.0  # 종목 5일 내내 하락 + 누적 ≤ -10% + 거래량 폭증 없음 → 🔪 칼날 (관망 상한)
PANIC_KNIFE_VOL_RATIO = 1.5
PANIC_WEAK_PATTERNS = ("repeat", "grind")  # 연쇄 폭락·급락 없는 연속 하락 → 배정 30% 상한


def stock_week(daily: pd.DataFrame) -> tuple[float | None, int, float]:
    """(종목 5거래일 누적 %, 5일 중 하락일 수, 당일 거래량 ÷ 직전 20일 평균)."""
    if daily is None or len(daily) < PANIC_WEEK_DAYS + 1:
        return None, 0, 0.0
    close = daily["close"].astype(float).iloc[-(PANIC_WEEK_DAYS + 1):]
    week = (float(close.iloc[-1]) / float(close.iloc[0]) - 1) * 100
    downs = int((close.diff().iloc[1:] < 0).sum())
    volume = daily["volume"].astype(float)
    avg = float(volume.iloc[-21:-1].mean() or 0)
    return week, downs, float(volume.iloc[-1]) / avg if avg > 0 else 0.0


def leader_avg_price(supply: pd.DataFrame | None, daily: pd.DataFrame) -> tuple[str, int] | None:
    """
    주포(최근 60일 순매수 누적이 큰 쪽: 외국인/기관) 추정 평단 = 순매수일의 순매수 금액 가중 평균 종가.
    순매수 누적이 양수인 주체가 없으면 None. 반환 (주체명, 평단 원).
    """
    if supply is None or supply.empty or daily is None or daily.empty:
        return None
    sup = supply.tail(LEADER_AVG_DAYS)[["date", "foreign", "institution"]]
    merged = sup.merge(daily[["date", "close"]], on="date", how="inner")
    if merged.empty:
        return None
    totals = merged[["foreign", "institution"]].astype("int64").sum()
    col = str(totals.idxmax())
    if int(totals[col]) <= 0:
        return None
    buys = merged[merged[col] > 0]
    amount = buys[col].astype(float)
    shares = (amount / buys["close"].astype(float)).sum()
    if shares <= 0:
        return None
    return ("외국인" if col == "foreign" else "기관"), int(amount.sum() / shares)


@dataclass
class PanicBuy:
    """Panic 시장 추매 판정. kind: panic_add(승인) / panic_watch(관망) / panic_block(금지)."""

    kind: str
    reason: str = ""
    evidence: list[str] = field(default_factory=list)
    budget_pct: int = 0  # 일반 배정액 대비 % (panic_add 만)
    stop: int = 0  # 패닉 손절가 (panic_add 만)
    stop_label: str = ""
    low_stop: int = 0  # 당일 저가 -1% (추매 주문 시 새 평단 × 93% 와 다시 비교)
    held: bool = False
    price: int = 0
    hits: int = 0  # 충족 조건 수 (0~4)

    @property
    def can_buy(self) -> bool:
        return self.kind == "panic_add"

    @property
    def icon(self) -> str:
        return {"panic_add": "[ADD]", "panic_watch": "[WATCH]"}.get(self.kind, "[BLOCK]")

    @property
    def verdict(self) -> str:
        if self.kind == "panic_add":
            return "추매 승인" if self.held else "저가 매수 승인"
        if self.kind == "panic_watch":
            return "관망"
        return "추매 금지" if self.held else "매수 금지"

    @property
    def label(self) -> str:
        return f"{self.icon} {self.verdict}"

    @property
    def headline(self) -> str:
        """'추매 승인 (권장 배정 30%, 1/3 분할)' / '관망 (지지선 미도달: …)'."""
        if self.can_buy:
            return f"{self.verdict} (권장 배정 {self.budget_pct}%, 1/3 분할)"
        return f"{self.verdict} ({self.reason})" if self.reason else self.verdict


def gap_bp(value: int, base: int) -> int:
    """(value - base) / base 를 bp 로 (0 방향 절사, 부호 대칭)."""
    q = abs(value - base) * 10_000 // base
    return q if value >= base else -q


def _support_check(price: int, levels: list[tuple[str, int]]) -> tuple[bool, str]:
    """지지선 후보 중 -3%~+2% 안에 드는 가장 가까운 선. 없으면 가장 가까운 선의 이격 안내."""
    gaps = [(name, lvl, gap_bp(price, lvl)) for name, lvl in levels if lvl > 0]
    if not gaps:
        return False, "지지선 산출 불가"
    from trading.portfolio_manager import bp_text

    def text(name: str, lvl: int, gap: int) -> str:
        return f"{name} {lvl:,}원 {'+' if gap > 0 else ''}{bp_text(gap)}"

    near = [g for g in gaps if PANIC_SUPPORT_LOW_BP <= g[2] <= PANIC_SUPPORT_HIGH_BP]
    if near:
        name, lvl, gap = min(near, key=lambda g: abs(g[2]))
        return True, f"{text(name, lvl, gap)} 근접"
    name, lvl, gap = min(gaps, key=lambda g: abs(g[2]))
    return False, f"지지선 미도달: {text(name, lvl, gap)}"


def evaluate_panic_buy(
    code: str,
    portfolio: Portfolio | None,
    daily: pd.DataFrame,
    sector: SectorStatus | None,
    windows: SupplyWindows | None,
    market: MarketStatus | None,
    *,
    supply: pd.DataFrame | None = None,
    relation: str | None = None,
) -> PanicBuy:
    """
    Panic 시장에서 보유·추천 종목의 추매(저가 매수) 적합도.

      ① 시장  : 🧯 투매형 패닉 (🧱 추세 붕괴형이면 즉시 금지) — 1주일 흐름은 반등 점수에 반영됨
      ② 상대 강도: (종목 당일 > 지수 당일 AND 종목 5일 > 지수 5일), 또는 주포 20일 ≥ +20% & 60일 ≥ +30%
      ③ 지지  : 현재가가 주포 추정 평단·POC·MA120 중 하나의 -3% ~ +2% 안
      ④ 개별 악재 아님: 당일 업종 대비 종목만 급락, 또는 5일 누적이 업종(없으면 지수)보다 8%p 이상 나쁘면(💣) 즉시 금지
    4개 모두 → panic_add · 2~3개 → panic_watch · 그 외/데이터 실패 → panic_block.
    🔪 칼날: 종목이 5일 내내 하락해 -10% 이하인데 거래량 폭증(1.5배)이 없으면 승인 대신 관망.
    배정: 반등 점수 ≥ 70 이면 50%, 단 시장이 연쇄 폭락·급락 없는 연속 하락이면 30% 상한.
    보유 종목은 물타기 금지를 이 판정으로 대체하되 Max Weight(20%) 락은 유지.
    relation: 업종 관계를 직접 주입(백테스트 — 지수로 대체)할 때만 사용.
    """
    from trading.portfolio_manager import MAX_WEIGHT_PCT, bp_text
    from trading.sector_analyzer import sell_relation, stock_change

    if market is None or not market.panic:
        return PanicBuy("panic_block", "시장 Panic 아님 — 패닉 판정 대상 아님")
    if daily is None or len(daily) < 2:
        return PanicBuy("panic_block", "일봉 데이터 없음 → 판정 불가")
    price = int(daily["close"].iloc[-1])
    low = int(daily["low"].iloc[-1]) or price
    pos = portfolio.position(code) if portfolio is not None else None
    out = PanicBuy("panic_block", held=pos is not None, price=price)
    if pos is not None and portfolio.locked(code, price):
        out.reason = f"비중 한도 {MAX_WEIGHT_PCT}% 도달 ({bp_text(portfolio.weight_bp(code))})"
        return out

    profile = market.panic_profile
    kind = profile.kind if profile else "unknown"
    c1 = kind == "capitulation"
    c1_text = profile.headline if profile else "패닉 성격 판정 불가"

    change = stock_change(daily)
    week, week_downs, vol_ratio = stock_week(daily)
    index_week = profile.week_ret if profile else None
    p20 = windows.pct(20) if windows else None
    p60 = windows.pct(60) if windows else None
    leader_flow = p20 is not None and p60 is not None and p20 >= LEADER_20D_PCT and p60 >= LEADER_60D_PCT
    beat = change is not None and change > market.change_pct
    week_beat = week is None or index_week is None or week > index_week
    c2 = (beat and week_beat) or leader_flow
    parts = [f"종목 {change:+.1f}% vs {market.kr_name} {market.change_pct:+.1f}%" if change is not None else "종목 등락률 미확인"]
    if week is not None and index_week is not None:
        parts.append(f"5일 종목 {week:+.1f}% vs 지수 {index_week:+.1f}%")
    if p20 is not None:
        parts.append(f"주포 20일 {p20:+.0f}%·60일 {p60:+.0f}%")
    c2_text = " · ".join(parts)

    leader = leader_avg_price(supply, daily)
    mas = moving_averages(daily) if len(daily) >= PANIC_SUPPORT_MA else {}
    poc = (volume_zones(daily) or {}).get("poc")
    levels: list[tuple[str, int]] = []
    if leader:
        levels.append((f"주포({leader[0]}) 평단", leader[1]))
    if poc:
        levels.append(("POC", int(poc)))
    ma = mas.get(PANIC_SUPPORT_MA)
    if ma is not None and pd.notna(ma):
        levels.append((f"MA{PANIC_SUPPORT_MA}", int(ma)))
    c3, c3_text = _support_check(price, levels)

    sector_ok = sector is not None and not sector.error
    if relation is None:
        relation = sell_relation(sector, change) if sector_ok and change is not None else None
    if relation is None:
        c4_text = "업종 비교 불가"
    elif sector is not None and change is not None:
        c4_text = f"업종 {sector.change_pct:+.1f}% 대비 종목 {change:+.1f}%"
    else:
        c4_text = f"지수 대비 종목 {change:+.1f}%" if change is not None else "업종 비교 불가"
    base_week, base_name = (
        (sector.ret5, "업종") if sector_ok and sector.ret5 is not None else (index_week, "지수")
    )
    week_company = week is not None and base_week is not None and week - base_week <= -PANIC_WEEK_COMPANY_GAP
    if week is not None and base_week is not None:
        c4_text += f" · 5일 {base_name} {base_week:+.1f}% 대비 종목 {week:+.1f}%"
    company = relation == "company" or week_company
    c4 = relation is not None and not company

    checks = [
        (c1, f"시장: {c1_text}", f"투매형 아님: {c1_text}"),
        (c2, f"상대 강도: {c2_text}", f"상대 강도 부족: {c2_text}"),
        (c3, f"지지: {c3_text}", c3_text),
        (c4, f"개별 악재 아님: {c4_text}", c4_text),
    ]
    out.hits = sum(1 for ok, _, _ in checks if ok)
    out.evidence = [f"{'[OK]' if ok else '[.]'} {text}" for ok, text, _ in checks]
    miss = [why for ok, _, why in checks if not ok]

    if change is None and not levels:
        out.reason = "일봉·수급 데이터 부족 → 판정 불가"
        return out
    if kind == "structural":
        out.reason = f"추세 붕괴형 패닉 — 회피 ({profile.evidence_text})"
        return out
    if company:
        out.reason = f"{'주간 ' if week_company and relation != 'company' else ''}개별 악재: {c4_text}"
        return out
    knife = (
        week is not None and week_downs >= PANIC_WEEK_DAYS and week <= PANIC_KNIFE_WEEK_PCT
        and vol_ratio < PANIC_KNIFE_VOL_RATIO
    )
    if knife:
        out.evidence.append(
            f"칼날: {PANIC_WEEK_DAYS}일 연속 하락 {week:+.1f}% · 거래량 {vol_ratio:.1f}배 (투매 거래량 {PANIC_KNIFE_VOL_RATIO:g}배 미만)"
        )
    if out.hits == PANIC_CONDITIONS and knife:
        out.kind = "panic_watch"
        out.reason = f"{PANIC_WEEK_DAYS}일 연속 하락 {week:+.1f}%인데 투매 거래량 없음 → 바닥 확인 전"
        return out
    if out.hits == PANIC_CONDITIONS:
        out.kind = "panic_add"
        rebound = profile.rebound_score if profile else 0
        weak_week = profile is not None and profile.pattern in PANIC_WEAK_PATTERNS
        strong = rebound >= PANIC_STRONG_REBOUND and not weak_week
        out.budget_pct = PANIC_BUDGET_STRONG_PCT if strong else PANIC_BUDGET_PCT
        low_stop = align_krx_price(low * (10_000 - PANIC_LOW_STOP_BP) // 10_000)
        out.low_stop = low_stop
        base = pos.avg_price if pos is not None and pos.avg_price > 0 else price
        avg_stop = align_krx_price(base * PANIC_AVG_STOP_PCT // 100)
        if avg_stop < price and avg_stop > low_stop:
            out.stop, out.stop_label = avg_stop, f"{'평단' if pos else '매수가'} × {PANIC_AVG_STOP_PCT}%"
        else:
            out.stop, out.stop_label = low_stop, f"당일 저가 -{PANIC_LOW_STOP_BP // 100}%"
        out.reason = "4개 조건 모두 충족"
        return out
    if out.hits >= 2:
        out.kind = "panic_watch"
        out.reason = " · ".join(miss)
    else:
        out.reason = f"조건 {out.hits}/{PANIC_CONDITIONS} 충족 — " + " · ".join(miss)
    return out


# ---------------------------------------------------------------------------
# 임계값 외부화 — 위 상수는 코드 기본값, config/data/scoring_params.json 의 recm_scoring 섹션이 덮어쓴다
# (params · setparam 으로 무중단 변경). PANIC_SUPPORT_MA · PANIC_CONDITIONS 는 계산 구조라 제외.
# ---------------------------------------------------------------------------

PARAM_KEYS = (
    "LOOKBACK_DAYS",
    "MA_PERIODS",
    "SPIKE_WINDOW_DAYS", "SPIKE_RATIO", "UP_VOLUME_SHARE_MIN", "OVERHEAT_GAP_PCT", "MIN_AVG_TRADE_VALUE_MIL",
    "LONG_REVERSE_MARGIN_PCT", "LONG_REVERSE_PENALTY", "PULLBACK_BAND_PCT", "TRUE_PULLBACK_BONUS", "RSI_TURN_LOOKBACK",
    "BB_SQUEEZE_RATIO", "BB_TOUCH_DAYS", "BB_TOUCH_PCT", "BB_SETUP_BONUS",
    "DRYUP_PRICE_DAYS", "DRYUP_VOL_DAYS", "DRYUP_PEAK_RATIO", "OBV_MA_DAYS", "OBV_SLOPE_DAYS", "OBV_PULLBACK_ATR",
    "MACD_TURN_DAYS", "VP_DAYS", "VP_BINS", "VP_HVN_RATIO",
    "PLAN_MERGE_PCT", "PLAN_STOP_BUFFER", "PLAN_MAX_STOP_ATR", "PLAN_MIN_STOP_ATR", "PLAN_MIN_TARGET_ATR",
    "PLAN_FALLBACK_STOP_ATR", "PLAN_FALLBACK_TARGET_ATR", "LOW_REWARD_PENALTY",
    "AVG_DOWN_BP", "PYRAMID_BP", "AVG_DOWN_OK_PTS", "AVG_DOWN_BLOCK_PTS", "PYRAMID_PTS",
    "BREAKOUT_VOL_RATIO", "BREAKOUT_CROSS_DAYS", "HIGH_LOOKBACK_DAYS", "LEADER_20D_PCT", "LEADER_60D_PCT",
    "PANIC_SUPPORT_LOW_BP", "PANIC_SUPPORT_HIGH_BP", "PANIC_BUDGET_PCT", "PANIC_BUDGET_STRONG_PCT", "PANIC_STRONG_REBOUND",
    "PANIC_LOW_STOP_BP", "PANIC_AVG_STOP_PCT", "LEADER_AVG_DAYS", "PANIC_WEEK_DAYS", "PANIC_WEEK_COMPANY_GAP",
    "PANIC_KNIFE_WEEK_PCT", "PANIC_KNIFE_VOL_RATIO",
)
PARAMS = config_loader.bind("recm_scoring", globals(), PARAM_KEYS)
