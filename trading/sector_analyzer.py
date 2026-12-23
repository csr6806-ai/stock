"""
섹터/테마 다차원 스코어링 — 거래대금 · 가중 수급 · 대장주 · 가짜 반등.

업종 식별: ka10099 업종명 → ka10051, sector_map.json overrides
데이터: ka10051(등락·외인·기관) + ka20006(업종·시장 일봉 대금)

Rule Matrix (calculate_sector_score / buy_fit)
  🚀 Mega Theme   +15 · 예산 100~120%  종목강도(대금1.5×) + 업종≥+1.5% + 가중수급 강함 + 섹터대금집중↑
  📈 Normal Theme +5  · 예산 100%      종목상승 + 업종≥+0.5% + 일반 양매수
  👑 Market Leader 0~+5 · 예산 100%   업종≤−1% 이나 종목 MA20↑·당일≥+5%·대금≥20일×3
  ⚠️ Fake Rise   −10 · 예산 ≤50%     업종 하락 중 종목 상승이나 대금 없음/윗꼬리
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from api.ka10051 import fn_ka10051
from api.ka20006 import INDS_KOSDAQ, INDS_KOSPI, fetch_index_daily
from utils.formatters import to_float
from utils.indicators import (
    sector_focus_ratio,
    upper_wick_ratio,
    volume_spike_ratio,
    weighted_net_supply,
)
from utils.stock_lookup import lookup_stock_meta

CACHE_MIN = 15

# 업종 5일 추세
TREND_PCT = 1.0  # ±1% 유지 (down/up)
TREND_MILD_PCT = 0.5  # Normal Theme 업종 상승 하한
TREND_STRONG_PCT = 1.5  # Mega Theme 업종 강력 상승
TODAY_PCT = 0.5

# 종목 강도·대장주·가짜 반등
STOCK_VOL_SPIKE = 1.5  # 당일 대금 > 5일 평균 ×1.5
LEADER_DAY_PCT = 5.0  # 대장주 당일 상승
LEADER_VOL_SPIKE = 3.0  # 대장주 당일 대금 ≥ 20일 평균 ×3
FAKE_UPPER_WICK = 0.55  # 윗꼬리 비율 (고가−종가)/(고가−저가)

# 업종 가중 수급 · 대금 집중
FOREIGN_W = 1.2
INST_W = 1.0
NET_SUPPLY_STRONG = 500  # 억원 — Mega 가중 양매수 임계
NET_SUPPLY_MILD = 0  # 일반 양매수(가중 합 > 0)와 병행
SECTOR_FOCUS_RATIO = 1.2  # 섹터 대금/시장 대금 비중이 20일 평균 대비 ×1.2↑
SECTOR_VALUE_HOT = 1.3  # 또는 섹터 자체 대금이 20일 평균 ×1.3↑

# 점수·예산
MEGA_PTS = 15
MEGA_BUDGET = 1.2
NORMAL_PTS = 5
NORMAL_BUDGET = 1.0
LEADER_PTS_STRONG = 5  # 대금 폭발 대장주
LEADER_PTS_MILD = 0
LEADER_BUDGET = 1.0
FAKE_PTS = -10
FAKE_BUDGET = 0.5

# 하위 호환 (리포트 문구·import)
TAILWIND_PTS = MEGA_PTS
SOLO_PTS = FAKE_PTS
SOLO_BUDGET_RATIO = FAKE_BUDGET

LARGE_FLOW_PCT = 5.0
COMPANY_SECTOR_MIN = -0.5
COMPANY_DROP_PCT = -4.0
COMPANY_GAP_PCT = 4.0
DRAG_SECTOR_PCT = -1.0

_INDEX_ROWS = 30
_SECTOR_CODE = re.compile(r"\d{3}")
_TR_MARKET = {"0": "0", "10": "1"}
_MARKET_INDS = {"0": INDS_KOSPI, "10": INDS_KOSDAQ}
_MAP_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "sector_map.json"
_MAX_CACHE_ENTRIES = 64
_INFLIGHT_WAIT_SEC = 10.0
_overrides_lock = threading.Lock()
_overrides_cache: tuple[str, int, dict[str, str]] | None = None
_overrides_warned = False


def weighted_sector_net(foreign: int | float, institution: int | float) -> float:
    """외인×1.2 + 기관×1.0 (억원)."""
    return weighted_net_supply(foreign, institution, foreign_w=FOREIGN_W, inst_w=INST_W)


# ---------------------------------------------------------------------------
# 업종 상태
# ---------------------------------------------------------------------------


@dataclass
class SectorStatus:
    market: str
    code: str
    name: str
    change_pct: float = 0.0
    ret5: float | None = None
    foreign: int | None = None
    institution: int | None = None
    value: float = 0.0  # 당일 대금 억원
    value_avg20: float = 0.0
    value_ratio: float = 1.0  # 당일/20일평균
    market_value: float = 0.0  # 소속 시장 당일 대금 억원
    market_value_avg20: float = 0.0
    focus_ratio: float = 1.0  # (섹터/시장 당일비중) / (20일 평균 비중)
    net_supply: float = 0.0  # 가중 합산
    error: str = ""

    @property
    def market_name(self) -> str:
        return "코스피" if self.market == "0" else "코스닥"

    @property
    def trend(self) -> str:
        ref, cut = (self.ret5, TREND_PCT) if self.ret5 is not None else (self.change_pct, TODAY_PCT)
        return "up" if ref >= cut else "down" if ref <= -cut else "flat"

    @property
    def mild_up(self) -> bool:
        ref = self.ret5 if self.ret5 is not None else self.change_pct
        return ref >= TREND_MILD_PCT

    @property
    def strong_up(self) -> bool:
        ref = self.ret5 if self.ret5 is not None else self.change_pct
        return ref >= TREND_STRONG_PCT

    @property
    def today(self) -> str:
        return "up" if self.change_pct >= TODAY_PCT else "down" if self.change_pct <= -TODAY_PCT else "flat"

    @property
    def both_buy(self) -> bool:
        return (self.foreign or 0) > 0 and (self.institution or 0) > 0

    @property
    def supply_strong(self) -> bool:
        return self.net_supply > NET_SUPPLY_STRONG and self.both_buy

    @property
    def supply_mild(self) -> bool:
        return self.both_buy and self.net_supply > NET_SUPPLY_MILD

    @property
    def focus_up(self) -> bool:
        """섹터 거래대금 집중도 증가 (시장 대비 또는 자체 대금 급증)."""
        return self.focus_ratio >= SECTOR_FOCUS_RATIO or self.value_ratio >= SECTOR_VALUE_HOT

    def _large(self, amount: int) -> bool:
        return self.value > 0 and abs(amount) >= self.value * LARGE_FLOW_PCT / 100

    @property
    def flow_text(self) -> str:
        if self.foreign is None or self.institution is None:
            return "수급 조회 실패"
        f, o = self.foreign, self.institution
        big = [f"{n} 대량 {'매수' if v > 0 else '매도'}" for n, v in (("외인", f), ("기관", o)) if self._large(v)]
        head = "·".join(big) if big else (
            f"외인·기관 양매수 {f + o:+,}억" if f > 0 and o > 0
            else f"외인·기관 양매도 {f + o:+,}억" if f < 0 and o < 0
            else f"외인 {f:+,}억 · 기관 {o:+,}억"
        )
        return f"{head} · 가중Net {self.net_supply:+,.0f}억"

    @property
    def volume_text(self) -> str:
        focus = f" · 집중도 {self.focus_ratio:.1f}×" if self.market_value_avg20 > 0 else ""
        return f"대금 {self.value:,.0f}억({self.value_ratio:.1f}×20일){focus}"

    @property
    def brief(self) -> str:
        ret5 = f" · 5일 {self.ret5:+.1f}%" if self.ret5 is not None else ""
        return f"섹터 금일 {self.change_pct:+.2f}%{ret5} / {self.flow_text} / {self.volume_text}"

    @property
    def detail(self) -> str:
        ret5 = f"{self.ret5:+.2f}%" if self.ret5 is not None else "없음"
        return f"{self.market_name} {self.name}({self.code}) 금일 {self.change_pct:+.2f}% · 5일 {ret5} · {self.flow_text} · {self.volume_text}"


# ---------------------------------------------------------------------------
# 수집 + 캐시
# ---------------------------------------------------------------------------


def _load_overrides() -> dict[str, str]:
    """sector_map.json overrides. mtime_ns 가 같으면 디스크를 다시 읽지 않는다."""
    global _overrides_cache, _overrides_warned
    path = str(_MAP_FILE)
    try:
        mtime = _MAP_FILE.stat().st_mtime_ns
    except OSError:
        with _overrides_lock:
            _overrides_cache = None
        return {}
    with _overrides_lock:
        hit = _overrides_cache
        if hit is not None and hit[0] == path and hit[1] == mtime:
            return dict(hit[2])
    parsed: dict[str, str] = {}
    try:
        data = json.loads(_MAP_FILE.read_text(encoding="utf-8"))
        raw = data.get("overrides", {}) if isinstance(data, dict) else {}
        if isinstance(raw, dict):
            parsed = {str(k).zfill(6): str(v).strip() for k, v in raw.items() if str(v).strip()}
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        if not _overrides_warned:
            print(f"[sector] sector_map.json 읽기 실패: {exc}", flush=True)
            _overrides_warned = True
        parsed = {}
    with _overrides_lock:
        _overrides_cache = (path, mtime, parsed)
    return dict(parsed)


def _index_value_frame(host: str, inds_cd: str) -> pd.DataFrame:
    rows = fetch_index_daily(host, inds_cd, _INDEX_ROWS)
    frame = pd.DataFrame(
        [
            {
                "date": str(r.get("dt", "")),
                "close": abs(to_float(r.get("cur_prc"))),
                "value": to_float(r.get("trde_prica")) / 100.0,  # 백만 → 억
            }
            for r in rows
            if r.get("dt")
        ]
    )
    if frame.empty:
        return frame
    return frame.drop_duplicates("date").sort_values("date").reset_index(drop=True)


class SectorAnalyzer:
    def __init__(self, cache_min: float = CACHE_MIN) -> None:
        self.ttl_sec = float(cache_min) * 60.0
        self._lock = threading.Lock()
        self._flows: dict[tuple[str, str], tuple[float, dict[str, dict]]] = {}
        self._index: dict[tuple[str, str], tuple[float, dict]] = {}
        self._inflight: dict[tuple, threading.Event] = {}

    def _fresh(self, at: float) -> bool:
        return (time.monotonic() - float(at)) < self.ttl_sec

    def _evict_if_needed(self, cache: dict) -> None:
        if len(cache) <= _MAX_CACHE_ENTRIES:
            return
        expired = [key for key, (at, _val) in cache.items() if not self._fresh(at)]
        for key in expired:
            cache.pop(key, None)
        while len(cache) > _MAX_CACHE_ENTRIES:
            oldest = min(cache.items(), key=lambda item: item[1][0])[0]
            cache.pop(oldest, None)

    def _get_or_fetch(self, cache: dict, key: tuple, fetcher):
        """캐시 hit 는 즉시 반환. miss 는 키별 singleflight 로 락 밖에서 조회한다."""
        while True:
            with self._lock:
                hit = cache.get(key)
                if hit and self._fresh(hit[0]):
                    return hit[1]
                event = self._inflight.get(key)
                owner = event is None
                if owner:
                    event = threading.Event()
                    self._inflight[key] = event
            if not owner:
                event.wait(timeout=_INFLIGHT_WAIT_SEC)
                continue
            try:
                value = fetcher()
            except Exception:
                with self._lock:
                    stale = cache.get(key)
                    self._inflight.pop(key, None)
                event.set()
                if stale is not None:
                    return stale[1]
                raise
            with self._lock:
                cache[key] = (time.monotonic(), value)
                self._evict_if_needed(cache)
                self._inflight.pop(key, None)
            event.set()
            return value

    def _fetch_sector_rows(self, host: str, mrkt_tp: str) -> dict[str, dict]:
        body = fn_ka10051(host, mrkt_tp)
        if body.get("return_code") not in (0, "0", None):
            raise RuntimeError(body.get("return_msg") or "ka10051 조회 실패")
        return {
            str(r.get("inds_nm", "")).strip(): r
            for r in body.get("inds_netprps") or []
            if _SECTOR_CODE.fullmatch(str(r.get("inds_cd", "")).split("_")[0])
        }

    def _sector_rows(self, host: str, mrkt_tp: str) -> dict[str, dict]:
        key = (str(host or ""), str(mrkt_tp))
        return self._get_or_fetch(self._flows, key, lambda: self._fetch_sector_rows(host, mrkt_tp))

    def _fetch_index_bundle(self, host: str, inds_cd: str) -> dict:
        frame = _index_value_frame(host, inds_cd)
        if frame.empty or len(frame) < 2:
            raise RuntimeError(f"업종/지수 {inds_cd} 일봉 부족")
        close = frame["close"]
        val = frame["value"].astype(float)
        ret5 = float(close.iloc[-1] / close.iloc[-6] - 1) * 100 if len(close) >= 6 and close.iloc[-6] else None
        change = float(close.iloc[-1] / close.iloc[-2] - 1) * 100 if close.iloc[-2] else 0.0
        today_v = float(val.iloc[-1])
        avg20 = float(val.iloc[-21:-1].mean()) if len(val) >= 21 else today_v
        return {
            "ret5": ret5,
            "change": change,
            "value": today_v,
            "value_avg20": avg20,
            "value_ratio": today_v / avg20 if avg20 > 0 else 1.0,
        }

    def _index_bundle(self, host: str, inds_cd: str) -> dict:
        key = (str(host or ""), str(inds_cd))
        return self._get_or_fetch(self._index, key, lambda: self._fetch_index_bundle(host, inds_cd))

    def status(self, host: str, market: str, sector_name: str) -> SectorStatus | None:
        mrkt_tp = _TR_MARKET.get(str(market))
        if mrkt_tp is None or not sector_name:
            return None
        row = self._sector_rows(host, mrkt_tp).get(sector_name)
        if row is None:
            return None
        code = str(row.get("inds_cd", "")).split("_")[0]
        foreign = int(to_float(row.get("frgnr_netprps")))
        institution = int(to_float(row.get("orgn_netprps")))
        st = SectorStatus(
            market,
            code,
            sector_name,
            change_pct=to_float(row.get("flu_rt")) / 100,
            foreign=foreign,
            institution=institution,
            net_supply=weighted_sector_net(foreign, institution),
        )
        try:
            sec = self._index_bundle(host, code)
            st.ret5 = sec["ret5"]
            st.change_pct = sec["change"]
            st.value = sec["value"]
            st.value_avg20 = sec["value_avg20"]
            st.value_ratio = sec["value_ratio"]
            m_inds = _MARKET_INDS.get(str(market))
            if m_inds:
                mkt = self._index_bundle(host, m_inds)
                st.market_value = mkt["value"]
                st.market_value_avg20 = mkt["value_avg20"]
                st.focus_ratio = sector_focus_ratio(
                    st.value, st.market_value, st.value_avg20, st.market_value_avg20
                )
        except Exception as exc:
            st.error = f"업종 일봉 조회 실패: {exc}"
        return st

    def for_stock(self, host: str, code: str) -> SectorStatus | None:
        try:
            meta = lookup_stock_meta(code, host=host)
        except Exception as exc:
            print(f"[sector] {code} 종목 메타 조회 실패: {exc}", flush=True)
            return None
        if not isinstance(meta, dict):
            return None
        market = meta.get("market", "")
        override = _load_overrides().get(str(code).zfill(6))
        st = self.status(host, market, override) if override else None
        return st or self.status(host, market, meta.get("sector", ""))


_analyzer = SectorAnalyzer()


def get_stock_sector(host: str, code: str) -> SectorStatus | None:
    try:
        return _analyzer.for_stock(host, code)
    except Exception as exc:
        print(f"[sector] {code} 업종 조회 실패: {exc}", flush=True)
        return None


# ---------------------------------------------------------------------------
# 종목 지표 + Rule Matrix
# ---------------------------------------------------------------------------


@dataclass
class StockSectorMetrics:
    change_pct: float
    ret5: float
    above_ma20: bool
    value_eok: float  # 당일 대금 억원
    avg5_eok: float
    avg20_eok: float
    vol_spike_5: float  # 당일/5일평균
    vol_spike_20: float
    upper_wick: float
    stock_strong: bool  # 상승 + MA20 + 대금 1.5×5일


def _finite_positive(value) -> float | None:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num <= 0:
        return None
    return num


def stock_sector_metrics(daily: pd.DataFrame) -> StockSectorMetrics | None:
    if daily is None or getattr(daily, "empty", True) or "close" not in getattr(daily, "columns", []):
        return None
    if len(daily) < 6:
        return None
    close = pd.to_numeric(daily["close"], errors="coerce")
    last = _finite_positive(close.iloc[-1])
    if last is None:
        return None
    high = pd.to_numeric(daily["high"], errors="coerce") if "high" in daily.columns else close
    low = pd.to_numeric(daily["low"], errors="coerce") if "low" in daily.columns else close
    open_ = pd.to_numeric(daily["open"], errors="coerce") if "open" in daily.columns else close
    # ka10081 trde_prica = 백만원 → 억
    tv = (
        pd.to_numeric(daily["trade_value"], errors="coerce").fillna(0.0) / 100.0
        if "trade_value" in daily.columns
        else pd.Series([0.0] * len(daily))
    )
    prev = _finite_positive(close.iloc[-2])
    base5 = _finite_positive(close.iloc[-6])
    change = (last / prev - 1) * 100 if prev else 0.0
    ret5 = (last / base5 - 1) * 100 if base5 else 0.0
    ma = float(close.tail(20).mean())
    above = bool(math.isfinite(ma) and last >= ma)
    try:
        today_v = float(tv.iloc[-1])
    except (TypeError, ValueError):
        today_v = 0.0
    if not math.isfinite(today_v):
        today_v = 0.0
    avg5 = float(tv.iloc[-6:-1].mean()) if len(tv) >= 6 else today_v
    avg20 = float(tv.iloc[-21:-1].mean()) if len(tv) >= 21 else avg5
    if not math.isfinite(avg5):
        avg5 = today_v
    if not math.isfinite(avg20):
        avg20 = avg5
    spike5 = volume_spike_ratio(today_v, avg5)
    spike20 = volume_spike_ratio(today_v, avg20)

    def _px(series) -> float:
        try:
            num = float(series.iloc[-1])
        except (TypeError, ValueError, IndexError):
            return last
        return num if math.isfinite(num) else last

    wick = upper_wick_ratio(_px(open_), _px(high), _px(low), last)
    if not math.isfinite(change):
        change = 0.0
    if not math.isfinite(ret5):
        ret5 = 0.0
    if not math.isfinite(wick):
        wick = 0.0
    strong = ret5 > 0 and above and spike5 >= STOCK_VOL_SPIKE
    return StockSectorMetrics(
        float(change), float(ret5), above, today_v, avg5, avg20, spike5, spike20, wick, strong
    )


@dataclass
class SectorScoreResult:
    kind: str  # mega / normal / leader / fake / ''
    score_adj: int
    budget_ratio: float
    reasons: list[str] = field(default_factory=list)

    @property
    def adjust(self) -> int:
        return self.score_adj


def calculate_sector_score(
    metrics: StockSectorMetrics,
    sector: SectorStatus,
) -> SectorScoreResult:
    """Rule Matrix → (kind, score_adj, budget_ratio, reasons)."""
    reasons: list[str] = []
    stock_up = metrics.ret5 > 0 and metrics.above_ma20
    sector_down = sector.trend == "down"

    # 1) Mega Theme
    if (
        metrics.stock_strong
        and sector.strong_up
        and sector.supply_strong
        and sector.focus_up
    ):
        budget = MEGA_BUDGET if sector.value_ratio >= SECTOR_VALUE_HOT else 1.0
        reasons = [
            f"종목강도(5일+·MA20·대금{metrics.vol_spike_5:.1f}×5일)",
            f"업종강력≥{TREND_STRONG_PCT:g}%",
            f"가중수급 {sector.net_supply:+,.0f}억>{NET_SUPPLY_STRONG}",
            f"대금집중 {sector.focus_ratio:.1f}×",
        ]
        return SectorScoreResult("mega", MEGA_PTS, budget, reasons)

    # 2) Normal Theme
    if stock_up and sector.mild_up and sector.supply_mild:
        reasons = [
            "종목상승(5일+·MA20)",
            f"업종≥{TREND_MILD_PCT:g}%",
            f"양매수·가중Net {sector.net_supply:+,.0f}억",
        ]
        return SectorScoreResult("normal", NORMAL_PTS, NORMAL_BUDGET, reasons)

    # 3) Market Leader (업종 하락 중 개별 폭등)
    if sector_down and metrics.above_ma20 and metrics.change_pct >= LEADER_DAY_PCT:
        if metrics.vol_spike_20 >= LEADER_VOL_SPIKE:
            reasons = [
                f"업종하락 중 당일 {metrics.change_pct:+.1f}%",
                f"대금폭발 {metrics.vol_spike_20:.1f}×20일 (≥{LEADER_VOL_SPIKE:g}×)",
                "개별호재·대장주 간주 → 페널티 면제",
            ]
            return SectorScoreResult("leader", LEADER_PTS_STRONG, LEADER_BUDGET, reasons)
        if metrics.vol_spike_5 >= STOCK_VOL_SPIKE:
            reasons = [
                f"업종하락 중 당일 {metrics.change_pct:+.1f}%",
                f"대금 {metrics.vol_spike_5:.1f}×5일 · 대장주 후보",
            ]
            return SectorScoreResult("leader", LEADER_PTS_MILD, LEADER_BUDGET, reasons)

    # 4) Fake Rise (업종 하락 + 종목 상승이나 대금/윗꼬리 취약)
    if sector_down and stock_up:
        dry = metrics.vol_spike_5 < STOCK_VOL_SPIKE
        wick = metrics.upper_wick >= FAKE_UPPER_WICK
        if dry or wick:
            reasons = [
                "업종하락·종목상승 엇박자",
                f"대금 {metrics.vol_spike_5:.1f}×5일" + (" 부족" if dry else ""),
                f"윗꼬리 {metrics.upper_wick:.0%}" + (" 과다" if wick else ""),
            ]
            return SectorScoreResult("fake", FAKE_PTS, FAKE_BUDGET, reasons)
        # 상승·대금은 있으나 대장주 미달 → 약한 페널티 대신 구 solo 느낌으로 fake 약화? 스펙상 Fake만 −10
        reasons = ["업종하락·종목상승 · 대장주 미달 → 엇박자"]
        return SectorScoreResult("fake", FAKE_PTS, FAKE_BUDGET, reasons)

    if not stock_up:
        reasons.append("종목 상승 추세 아님")
    elif not sector.mild_up and not sector_down:
        reasons.append("업종 보합·모멘텀 부족")
    elif not sector.supply_mild:
        reasons.append("업종 양매수/가중수급 부족")
    return SectorScoreResult("", 0, 1.0, reasons or ["조건 미충족"])


@dataclass
class SectorFit:
    """매수 측 종목 vs 업종 (기존 API 유지: adjust / budget_ratio / label / line / score_text)."""

    sector: SectorStatus
    stock_ret5: float
    stock_up: bool
    result: SectorScoreResult
    metrics: StockSectorMetrics | None = None

    @property
    def kind(self) -> str:
        return self.result.kind

    @property
    def adjust(self) -> int:
        return self.result.score_adj

    @property
    def budget_ratio(self) -> float:
        return self.result.budget_ratio

    @property
    def label(self) -> str:
        return {
            "mega": "주도 테마 랠리 (Mega)",
            "normal": "일반 테마 동조",
            "leader": "나홀로 대장주",
            "fake": "거래량 없는 엇박자 (Fake)",
            "": {"up": "업종 상승", "down": "업종 하락", "flat": "업종 보합"}[self.sector.trend],
        }[self.kind]

    @property
    def line(self) -> str:
        why = " · ".join(self.result.reasons[:3]) if self.result.reasons else ""
        extra = f" · {why}" if why else ""
        return f"[{self.sector.name}] {self.label} ({self.sector.brief}{extra})"

    @property
    def score_text(self) -> str:
        name = self.sector.name
        bud = f", 예산 {self.budget_ratio:.0%}"
        if self.kind == "mega":
            return f"섹터 {self.adjust:+d} ({name} Mega 테마: 종목강도·업종≥{TREND_STRONG_PCT:g}%·가중수급·대금집중{bud})"
        if self.kind == "normal":
            return f"섹터 {self.adjust:+d} ({name} 일반 테마 동조{bud})"
        if self.kind == "leader":
            return f"섹터 {self.adjust:+d} ({name} 나홀로 대장주 · 페널티 면제{bud})"
        if self.kind == "fake":
            return f"섹터 {self.adjust:+d} ({name} 가짜/엇박자 상승 · 비중 축소{bud})"
        why = self.result.reasons[0] if self.result.reasons else "조건 미충족"
        return f"섹터 보정 없음 ({name}, {why})"


def buy_fit(sector: SectorStatus | None, daily: pd.DataFrame | None) -> SectorFit | None:
    if sector is None or daily is None:
        return None
    metrics = stock_sector_metrics(daily)
    if metrics is None:
        return None
    result = calculate_sector_score(metrics, sector)
    return SectorFit(
        sector,
        metrics.ret5,
        metrics.ret5 > 0 and metrics.above_ma20,
        result,
        metrics=metrics,
    )


def _stock_moves(daily: pd.DataFrame) -> tuple[float, float, bool]:
    m = stock_sector_metrics(daily)
    if m is None:
        return 0.0, 0.0, False
    return m.change_pct, m.ret5, m.above_ma20


def stock_change(daily: pd.DataFrame | None) -> float | None:
    if daily is None or len(daily) < 2:
        return None
    return _stock_moves(daily)[0]


def sell_relation(sector: SectorStatus, change: float) -> str:
    gap = change - sector.change_pct
    if sector.change_pct >= COMPANY_SECTOR_MIN and change <= COMPANY_DROP_PCT and gap <= -COMPANY_GAP_PCT:
        return "company"
    if sector.change_pct <= DRAG_SECTOR_PCT and change < 0 and gap > -COMPANY_GAP_PCT:
        return "drag"
    return ""


def sell_line(sector: SectorStatus, relation: str) -> str:
    if relation == "drag":
        label = "업종 동반 하락"
    else:
        label = {"up": "업종 상승", "down": "업종 하락", "flat": "업종 보합"}[sector.today]
        if relation == "company":
            label += " · 종목만 급락"
    return f"[{sector.name}] {label} ({sector.brief})"
