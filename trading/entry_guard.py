"""공통 진입 필터 — 모든 일반 매수 경로(auto buy·watch buy·텔레그램 buy·jggs 조건검색 buy)가 주문 직전에 호출.

판정 (기준값은 settings entry_guard):
  종합 점수     수동 매수만 — auto buy 와 같은 recmtotal 종합 점수(수급55·차트25·환경·재료) ≥ auto_buy.min_score
                (manual_min_score 로 따로 지정 가능 · manual_score_check false 면 생략). 자동 경로는 이미 점수로 걸러짐
  시간         09:10 ≤ 현재 < 15:15
  시황         소속 시장 Panic 이면 금지(패닉 추매 경로만) · Bear 면 당일 신규 진입 1종목까지
  유동성       20일 평균 거래대금 ≥ KOSPI·KOSDAQ 기준(settings entry_guard, 기본 개인형 15억/5억)
               · 당일 환산 거래대금 ≥ 20일 평균 × min_value_pace(기본 0.5)
  거래량       최근 1분봉 5개 거래량 ≥ 당일 5분 평균 × volume_burst_ratio(기본 1.2, ka10080)
  체결강도     최근 체결 3틱 평균 ≥ 100 · 최저 ≥ 90 (ka10003)
  호가         스프레드 ≤ 2틱 · 매도·매수 1~5호가 잔량 금액 각각 ≥ 주문 금액 × 3 (ka10004)
  VWAP         VWAP ≤ 현재가 ≤ VWAP × 1.03 (당일 분봉 누적)
  RSI(14)      눌림목 40~65 · 추세 50~72 · 공통 75 미만 (일봉)
  MACD         눌림목 히스토그램 전일 이상 · 추세 히스토그램 > 0 (12,26,9 일봉)
  추격 금지    당일 +8% 미만 · 시초가 갭 +4%↑ 이면 10:00 이후 시가 위에서만
  계획 정합    현재가 ≤ 추천 진입가 × 1.02 · 목표가 > 현재가 · 손익비 ≥ 1.5 (계획 없으면 일봉으로 즉석 계산)
  (업종 분산은 trading/portfolio_risk 가 맡는다 — 섹터 Hard 기각 · Soft 배정액 축소)
  장 초반      10:30 전 당일 신규 진입 3종목까지
  재진입       손실 매도 후 2영업일 동안 재매수 금지
  상한가       현재가 ≥ 상한가 × 97% 금지

결과: pass(전부 통과) / block(자동 경로에서 실패 또는 조회 오류) / warn(수동 매수 — 경고 후 y/n 확인).
조회는 됐지만 필드가 빈 항목(모의투자 체결강도·호가 등)은 '확인 불가'로 표시만 하고 통과시킨다.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

from utils.krx_tick import krx_tick_size
from utils.settings import get_entry_guard

SOURCE_AUTO = "auto"
SOURCE_MANUAL = "manual"
_BANDS = {"pullback": (40.0, 65.0), "trend": (50.0, 72.0)}
_STATE_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "entry_guard_state.json"
_state_lock = threading.Lock()


@dataclass
class GuardCheck:
    key: str
    label: str
    ok: bool | None  # None = 확인 불가
    detail: str
    hard: bool = False  # 확인 불가 사유가 조회 오류(→ 자동 경로 차단)인지
    soft: bool = False  # 근접완화 통과 (자동 경로 ½배정 힌트)

    @property
    def icon(self) -> str:
        if self.ok and self.soft:
            return "[SOFT]"
        return "[OK]" if self.ok else "[FAIL]" if self.ok is False else "[N/A]"

    @property
    def line(self) -> str:
        return f"{self.icon} {self.label}: {self.detail}"


@dataclass
class GuardResult:
    code: str
    name: str
    price: int
    source: str
    checks: list[GuardCheck] = field(default_factory=list)
    disabled: bool = False

    @property
    def failed(self) -> list[GuardCheck]:
        return [c for c in self.checks if c.ok is False]

    @property
    def errors(self) -> list[GuardCheck]:
        return [c for c in self.checks if c.ok is None and c.hard]

    @property
    def soft_passes(self) -> list[GuardCheck]:
        return [c for c in self.checks if c.ok is True and c.soft]

    @property
    def verdict(self) -> str:
        if self.disabled or (not self.failed and not self.errors):
            return "pass"
        return "warn" if self.source == SOURCE_MANUAL else "block"

    @property
    def brief(self) -> str:
        """텔레그램 한 줄용 — 실패 전부(잘림 없음)."""
        bad = self.failed + self.errors
        if not bad:
            return ""
        return " · ".join(f"{c.label} {c.detail}" for c in bad)

    def lines(self, only_issues: bool = False) -> list[str]:
        rows = [c for c in self.checks if not only_issues or c.ok is not True]
        return [c.line for c in rows]


# ---------------------------------------------------------------------------
# 당일 진입 기록 (Bear·장 초반 진입 수 제한)
# ---------------------------------------------------------------------------


SCORE_CACHE_SEC = 600  # 진입 필터에서 매긴 수동 매수 종합 점수를 주문 근거 기록·y 재전송에 재사용하는 시간
_score_cache: dict[str, tuple[float, object]] = {}
_score_lock = threading.Lock()


def remember_score(code: str, item, *, now: float | None = None) -> None:
    with _score_lock:
        _score_cache[code] = (time.time() if now is None else now, item)


def recent_score(code: str, *, now: float | None = None):
    """최근 SCORE_CACHE_SEC 안에 진입 필터가 매긴 종합 점수(recm_total.TotalItem). 없으면 None."""
    with _score_lock:
        hit = _score_cache.get(code)
    if hit is None or (time.time() if now is None else now) - hit[0] > SCORE_CACHE_SEC:
        return None
    return hit[1]


def _manual_score(host: str, code: str, name: str, markets: dict, cfg: dict) -> GuardCheck:
    """수동 매수용 종합 점수 계산 (캐시 재사용) → GuardCheck. 계산 실패는 확인 불가."""
    from trading.recm_total import score_stock
    from utils.settings import get_auto_buy_settings

    item = recent_score(code)
    if item is None:
        item = score_stock(host, code, name, regimes=markets)
        if not isinstance(item, str):
            remember_score(code, item)
    return check_total_score(item, int(cfg.get("manual_min_score") or get_auto_buy_settings()["min_score"]))


def _load_state() -> dict:
    try:
        data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def entries_today(now: datetime | None = None) -> list[str]:
    today = (now or datetime.now()).strftime("%Y%m%d")
    with _state_lock:
        data = _load_state()
    return list(data.get("codes", [])) if data.get("date") == today else []


def record_entry(code: str) -> None:
    """매수 주문 접수 후 호출 (당일 진입 종목, 중복 제외)."""
    today = datetime.now().strftime("%Y%m%d")
    with _state_lock:
        data = _load_state()
        codes = list(data.get("codes", [])) if data.get("date") == today else []
        if code not in codes:
            codes.append(code)
        _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _STATE_FILE.write_text(json.dumps({"date": today, "codes": codes}, ensure_ascii=False) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# 개별 판정 (순수 함수 — 데이터만 받아 GuardCheck)
# ---------------------------------------------------------------------------


def _hm(text: str) -> tuple[int, int]:
    h, m = str(text).split(":")
    return int(h), int(m)


def _before(now: datetime, hhmm: str) -> bool:
    return (now.hour, now.minute) < _hm(hhmm)


def check_total_score(item, min_score: int) -> GuardCheck:
    """수동 매수 종합 점수 — auto buy 와 같은 recmtotal 점수가 기준(auto_buy.min_score) 이상인지.
    item: recm_total.TotalItem 또는 채점 불가 사유 문자열 (확인 불가로 표시만, 수동 매수는 막지 않음)."""
    if isinstance(item, str) or item is None:
        return GuardCheck("score", "종합 점수", None, f"채점 불가 ({item or '사유 미상'}) — 점수 없이 진행 여부 확인")
    br = item.score_breakdown()
    parts = f"수급 {br.supply_100} · 차트 {br.chart_100} · 환경·재료 {br.aux_100}"
    detail = f"{item.total}점 ({parts}) · 기준 {min_score}점 (auto buy 와 동일)"
    if item.total < min_score:
        detail += f" — {min_score - item.total}점 미달"
    return GuardCheck("score", "종합 점수", item.total >= min_score, detail)


def check_time(now: datetime, cfg: dict) -> GuardCheck:
    ok = not _before(now, cfg["start"]) and _before(now, cfg["end"])
    return GuardCheck("time", "시간", ok, f"{now:%H:%M} (허용 {cfg['start']}~{cfg['end']}, 장 초반·마감 직전 금지)")


def check_market(market, today_codes: list[str], code: str, cfg: dict) -> GuardCheck:
    if market is None:
        return GuardCheck("market", "시황", None, "소속 시장 시황 미확인")
    name = f"{market.kr_name} {market.state}"
    if market.panic:
        return GuardCheck("market", "시황", False, f"{name} — 일반 진입 금지 (panic 추매 검토 경로만)")
    if market.state == "Bear":
        used = [c for c in today_codes if c != code]
        limit = int(cfg["bear_max_entries"])
        return GuardCheck(
            "market", "시황", len(used) < limit, f"{name} — 당일 신규 진입 {len(used)}/{limit}종목"
        )
    return GuardCheck("market", "시황", True, name)


def _split_today(daily: pd.DataFrame, now: datetime) -> tuple[pd.DataFrame, pd.Series | None]:
    """(확정 일봉, 오늘 행 또는 None)."""
    if daily is None or daily.empty:
        return daily, None
    if str(daily["date"].iloc[-1]) == now.strftime("%Y%m%d"):
        return daily.iloc[:-1], daily.iloc[-1]
    return daily, None


def check_liquidity(daily: pd.DataFrame, market_code: str, now: datetime, cfg: dict) -> GuardCheck:
    from trading.recm_scoring import intraday_volume_factor

    hist, today = _split_today(daily, now)
    if hist is None or len(hist) < 5 or "trade_value" not in hist:
        return GuardCheck("liquidity", "유동성", None, "일봉 거래대금 부족", hard=True)
    avg = float(hist["trade_value"].tail(20).mean())
    floor = float(cfg["min_avg_value_kosdaq_mil"] if market_code == "10" else cfg["min_avg_value_kospi_mil"])
    pace_ok = True
    pace = 0.0
    detail = f"20일 평균 {avg / 100:,.0f}억 (기준 {floor / 100:,.0f}억)"
    if today is not None:
        factor = intraday_volume_factor(str(today["date"]), now)
        pace = float(today["trade_value"]) / factor / avg if avg > 0 else 0.0
        pace_ok = pace >= float(cfg["min_value_pace"])
        detail += f" · 당일 환산 {pace:.2f}배 (기준 {float(cfg['min_value_pace']):g}배)"
    if avg >= floor and pace_ok:
        return GuardCheck("liquidity", "유동성", True, detail)
    # A8: 평균대금만 근접(페이스는 충족) → soft 통과
    near = max(0.0, float(cfg.get("liquidity_near_miss_pct", 0.1)))
    if (
        bool(cfg.get("near_miss_soften", True))
        and near > 0
        and pace_ok
        and floor > 0
        and avg >= floor * (1.0 - near)
        and avg < floor
    ):
        return GuardCheck(
            "liquidity",
            "유동성",
            True,
            f"{detail} · 근접완화({near:.0%} 이내 → ½배정)",
            soft=True,
        )
    return GuardCheck("liquidity", "유동성", False, detail)


def check_volume_burst(minutes: list[dict] | None, cfg: dict) -> GuardCheck:
    if minutes is None:
        return GuardCheck("volume", "거래량", None, "분봉 조회 실패", hard=True)
    if len(minutes) < 10:
        return GuardCheck("volume", "거래량", None, f"당일 분봉 {len(minutes)}개 — 판단 보류")
    total = sum(m["volume"] for m in minutes)
    recent = sum(m["volume"] for m in minutes[-5:])
    base = total / len(minutes) * 5
    ratio = recent / base if base > 0 else 0.0
    need = float(cfg["volume_burst_ratio"])
    return GuardCheck("volume", "거래량", ratio >= need, f"최근 5분 {ratio:.2f}배 (당일 5분 평균 대비, 기준 {need:g}배)")


def check_strength(values: list[float] | None, cfg: dict) -> GuardCheck:
    if values is None:
        return GuardCheck("strength", "체결강도", None, "ka10003 조회 실패", hard=True)
    if not values:
        return GuardCheck("strength", "체결강도", None, "체결강도 필드 없음 (모의투자 등) — 판단 보류")
    avg, low = sum(values) / len(values), min(values)
    need, block = float(cfg["min_strength"]), float(cfg["block_strength"])
    text = "/".join(f"{v:.0f}" for v in values)
    return GuardCheck(
        "strength", "체결강도", avg >= need and low >= block, f"{text} (평균 {avg:.0f} ≥ {need:g}, 최저 ≥ {block:g})"
    )


def check_book(book, amount: int, cfg: dict) -> GuardCheck:
    if book is None:
        return GuardCheck("book", "호가", None, "ka10004 조회 실패", hard=True)
    if book.empty:
        return GuardCheck("book", "호가", None, "호가 잔량 없음 (장 외·모의투자 등) — 판단 보류")
    tick = krx_tick_size(book.best_bid)
    spread = (book.best_ask - book.best_bid) // tick if tick else 0
    mult = float(cfg["book_depth_mult"])
    need = int(amount * mult)
    ask, bid = book.ask_amount(5), book.bid_amount(5)
    ok = spread <= int(cfg["max_spread_ticks"]) and ask >= need and bid >= need
    return GuardCheck(
        "book", "호가", ok,
        f"스프레드 {spread}틱 (≤{cfg['max_spread_ticks']}) · 매도 5호가 {ask / 1e6:,.1f}백만 · 매수 5호가 {bid / 1e6:,.1f}백만 "
        f"(주문 {amount / 1e6:,.1f}백만 × {mult:g} 이상)",
    )


def check_vwap(minutes: list[dict] | None, price: int, cfg: dict) -> GuardCheck:
    from utils.indicators import vwap

    if not minutes:
        return GuardCheck("vwap", "VWAP", None, "당일 분봉 없음 — 판단 보류", hard=minutes is None)
    value = vwap(pd.DataFrame(minutes))
    if not value:
        return GuardCheck("vwap", "VWAP", None, "VWAP 계산 불가")
    prem = (price / value - 1) * 100
    cap = float(cfg["vwap_max_premium_pct"])
    return GuardCheck("vwap", "VWAP", 0 <= prem <= cap, f"VWAP {value:,.0f}원 대비 {prem:+.1f}% (0~+{cap:g}%)")


def check_rsi(daily: pd.DataFrame, strategy: str | None, cfg: dict) -> GuardCheck:
    from utils.indicators import rsi

    if daily is None or len(daily) < 20:
        return GuardCheck("rsi", "RSI", None, "일봉 부족", hard=True)
    value = float(rsi(daily["close"].astype(float), 14).iloc[-1])
    cap = float(cfg["rsi_max"])
    lo, hi = _BANDS.get(strategy or "", (0.0, cap))
    hi = min(hi, cap - 0.01)
    band = f"{lo:g}~{hi:g}" if strategy in _BANDS else f"{cap:g} 미만"
    return GuardCheck("rsi", "RSI", lo <= value <= hi, f"RSI14 {value:.1f} (허용 {band})")


def check_macd(daily: pd.DataFrame, strategy: str | None) -> GuardCheck:
    from utils.indicators import macd

    if daily is None or len(daily) < 35:
        return GuardCheck("macd", "MACD", None, "일봉 부족", hard=True)
    _, _, hist = macd(daily["close"].astype(float))
    h1, h0 = float(hist.iloc[-1]), float(hist.iloc[-2])
    rising, positive = h1 >= h0, h1 > 0
    ok = rising if strategy == "pullback" else positive if strategy == "trend" else (rising or positive)
    need = {"pullback": "전일 이상(반등 전환)", "trend": "0 초과"}.get(strategy or "", "전일 이상 또는 0 초과")
    return GuardCheck("macd", "MACD", ok, f"히스토그램 {h0:+.1f} → {h1:+.1f} (기준 {need})")


def check_chase(daily: pd.DataFrame, minutes: list[dict] | None, price: int, now: datetime, cfg: dict) -> GuardCheck:
    hist, today = _split_today(daily, now)
    if hist is None or hist.empty:
        return GuardCheck("chase", "추격", None, "일봉 부족", hard=True)
    prev = float(hist["close"].iloc[-1])
    opened = float(today["open"]) if today is not None else (minutes[0]["open"] if minutes else 0.0)
    change = (price / prev - 1) * 100 if prev else 0.0
    gap = (opened / prev - 1) * 100 if prev and opened else 0.0
    cap, gap_cut = float(cfg["max_change_pct"]), float(cfg["gap_pct"])
    ok = change < cap
    detail = f"당일 {change:+.1f}% (< +{cap:g}%) · 시가 갭 {gap:+.1f}%"
    if gap >= gap_cut:
        held = not _before(now, cfg["gap_wait_until"]) and price >= opened
        ok = ok and held
        detail += f" ≥ +{gap_cut:g}% → {cfg['gap_wait_until']} 이후 시가({opened:,.0f}) 위 {'충족' if held else '미충족'}"
    return GuardCheck("chase", "추격", ok, detail)


def check_plan(plan: dict | None, price: int, cfg: dict) -> GuardCheck:
    if not plan or not plan.get("stop") or not plan.get("target"):
        return GuardCheck("plan", "계획", None, "매매 계획 산출 불가", hard=True)
    entry, stop, target = float(plan.get("entry") or price), float(plan["stop"]), float(plan["target"])
    prem_cap = float(cfg["plan_max_premium_pct"])
    min_rr = float(cfg["min_rr"])
    rr = (target - price) / (price - stop) if price > stop else 0.0
    prem_ok = price <= entry * (1 + prem_cap / 100)
    target_ok = target > price
    detail = (
        f"진입 {entry:,.0f} 대비 {(price / entry - 1) * 100:+.1f}% (≤+{prem_cap:g}%) · 손절 {stop:,.0f} · "
        f"목표 {target:,.0f} · 손익비 {rr:.1f} (≥{min_rr:g})"
    )
    if prem_ok and target_ok and rr >= min_rr:
        return GuardCheck("plan", "계획", True, detail)
    # A8: 프리미엄·목표 OK + RR만 근접 → soft
    rr_slack = max(0.0, float(cfg.get("rr_near_miss", 0.2)))
    if (
        bool(cfg.get("near_miss_soften", True))
        and prem_ok
        and target_ok
        and rr_slack > 0
        and rr >= min_rr - rr_slack
        and rr < min_rr
    ):
        return GuardCheck(
            "plan",
            "계획",
            True,
            f"{detail} · 근접완화(RR −{rr_slack:g} 이내 → ½배정)",
            soft=True,
        )
    return GuardCheck("plan", "계획", False, detail)


def check_early(today_codes: list[str], code: str, now: datetime, cfg: dict) -> GuardCheck:
    used = [c for c in today_codes if c != code]
    limit = int(cfg["early_max_entries"])
    if not _before(now, cfg["early_until"]):
        return GuardCheck("early", "장 초반", True, f"{cfg['early_until']} 이후 (당일 진입 {len(used)}종목)")
    return GuardCheck("early", "장 초반", len(used) < limit, f"{cfg['early_until']} 전 당일 진입 {len(used)}/{limit}종목")


def check_reentry(code: str, now: datetime, cfg: dict) -> GuardCheck:
    from trading.exit_policy import business_days_since
    from utils.sell_cooldown import last_loss_sell_day

    day = last_loss_sell_day(code)
    days = int(cfg["loss_reentry_days"])
    if not day:
        return GuardCheck("reentry", "재진입", True, "최근 손실 매도 없음")
    passed = business_days_since(day, now)
    return GuardCheck(
        "reentry", "재진입", passed >= days, f"{day[4:6]}/{day[6:8]} 손실 매도 후 {passed}영업일 (기준 {days}영업일)"
    )


def check_upper(price: int, upper: int, cfg: dict) -> GuardCheck:
    if upper <= 0:
        return GuardCheck("upper", "상한가", None, "상한가 미확인")
    pct = float(cfg["upper_limit_pct"])
    return GuardCheck("upper", "상한가", price < upper * pct / 100, f"현재가 {price:,} / 상한가 {upper:,} (×{pct:g}% 미만)")


# ---------------------------------------------------------------------------
# 종합
# ---------------------------------------------------------------------------


def _safe(fn, *args, default=None):
    try:
        return fn(*args)
    except Exception as exc:
        print(f"[entry_guard] {getattr(fn, '__name__', fn)} 실패: {exc}", flush=True)
        return default


def _auto_plan(daily: pd.DataFrame | None) -> dict | None:
    from trading.recm_scoring import price_metrics, trade_plan, volume_zones

    if daily is None or len(daily) < 21:
        return None
    return trade_plan(price_metrics(daily), volume_zones(daily)) or None


def check_entry(
    host: str,
    code: str,
    price: int,
    qty: int,
    *,
    source: str,
    name: str = "",
    strategy: str | None = None,
    plan: dict | None = None,
    upper: int = 0,
    portfolio=None,
    markets: dict | None = None,
    now: datetime | None = None,
) -> GuardResult:
    """주문 직전 진입 필터. 어떤 오류도 밖으로 던지지 않는다 (조회 실패는 항목별 '확인 불가')."""
    from api.ka10003 import fetch_trade_strength
    from api.ka10004 import fetch_order_book
    from api.ka10080 import fetch_today_minutes
    from trading.market_analyzer import get_market_status
    from trading.stock_recommender import load_daily_frame
    from utils.stock_lookup import lookup_stock_meta

    cfg = get_entry_guard()
    result = GuardResult(code, name or code, price, source)
    if not cfg.get("enabled", True):
        result.disabled = True
        return result
    now = now or datetime.now()
    meta = _safe(lambda: lookup_stock_meta(code, host=host), default={}) or {}
    market_code = str(meta.get("market", ""))
    daily = _safe(load_daily_frame, host, code, 130)
    minutes = _safe(fetch_today_minutes, host, code)
    strength = _safe(fetch_trade_strength, host, code)
    book = _safe(fetch_order_book, host, code)
    if markets is None:
        markets = _safe(get_market_status, host, default={}) or {}
    today_codes = entries_today(now)
    amount = max(qty, 1) * price
    no_daily = daily is None
    checks = [
        ("time", "시간", lambda: check_time(now, cfg)),
        ("market", "시황", lambda: check_market(markets.get(market_code), today_codes, code, cfg)),
        ("liquidity", "유동성", None if no_daily else lambda: check_liquidity(daily, market_code, now, cfg)),
        ("volume", "거래량", lambda: check_volume_burst(minutes, cfg)),
        ("strength", "체결강도", lambda: check_strength(strength, cfg)),
        ("book", "호가", lambda: check_book(book, amount, cfg)),
        ("vwap", "VWAP", lambda: check_vwap(minutes, price, cfg)),
        ("rsi", "RSI", None if no_daily else lambda: check_rsi(daily, strategy, cfg)),
        ("macd", "MACD", None if no_daily else lambda: check_macd(daily, strategy)),
        ("chase", "추격", None if no_daily else lambda: check_chase(daily, minutes, price, now, cfg)),
        ("plan", "계획", lambda: check_plan(plan or _auto_plan(daily), price, cfg)),
        ("early", "장 초반", lambda: check_early(today_codes, code, now, cfg)),
        ("reentry", "재진입", lambda: check_reentry(code, now, cfg)),
        ("upper", "상한가", lambda: check_upper(price, upper, cfg)),
    ]
    if source == SOURCE_MANUAL and cfg.get("manual_score_check", True):
        # 자동 경로는 이미 종합 점수로 걸러진 후보만 오므로 수동 매수에만 계산 (종목당 약 6초)
        checks.insert(0, ("score", "종합 점수", lambda: _manual_score(host, code, name or code, markets, cfg)))
    for key, label, fn in checks:
        if fn is None:
            result.checks.append(GuardCheck(key, label, None, "일봉 조회 실패", hard=True))
            continue
        try:
            result.checks.append(fn())
        except Exception as exc:
            result.checks.append(GuardCheck(key, label, None, f"계산 오류: {exc}", hard=True))
    return result


def check_preflight(
    host: str,
    code: str,
    guard_price: int,
    qty: int,
    *,
    name: str = "",
    upper: int = 0,
    fresh_price: int | None = None,
    fresh_upper: int | None = None,
    now: datetime | None = None,
) -> GuardResult:
    """A10: 주문 직전 경량 재검증 — 드리프트 + chase/book/vwap/strength.

    API 실패 시 해당 항목만 N/A( soft fail-open: hard=False ) 후 통과 허용.
    """
    cfg = get_entry_guard()
    now = now or datetime.now()
    price = int(fresh_price or 0)
    up = int(fresh_upper or upper or 0)
    result = GuardResult(code, name or code, price or guard_price, SOURCE_AUTO)
    if not bool(cfg.get("preflight_enabled", True)):
        result.disabled = True
        return result

    if price <= 0:
        # 호출측에서 재시세 실패 시 fail-open
        result.checks.append(GuardCheck("preflight", "재시세", None, "현재가 재조회 실패 — fail-open", hard=False))
        return result

    max_drift = float(cfg.get("preflight_max_drift_pct", 1.0))
    if guard_price > 0 and max_drift > 0:
        drift = abs(price - guard_price) / guard_price * 100.0
        if drift > max_drift:
            result.checks.append(
                GuardCheck(
                    "drift",
                    "드리프트",
                    False,
                    f"가드시세 {guard_price:,}→{price:,}원 ({drift:.2f}% > {max_drift:g}%)",
                )
            )
        else:
            result.checks.append(
                GuardCheck("drift", "드리프트", True, f"{drift:.2f}% ≤ {max_drift:g}%")
            )

    keys = cfg.get("preflight_keys") or ["chase", "book", "vwap", "strength"]
    if not isinstance(keys, list):
        keys = ["chase", "book", "vwap", "strength"]
    keyset = {str(k).strip().lower() for k in keys}

    from api.ka10003 import fetch_trade_strength
    from api.ka10004 import fetch_order_book
    from api.ka10080 import fetch_today_minutes
    from trading.stock_recommender import load_daily_frame

    minutes = _safe(fetch_today_minutes, host, code) if keyset & {"chase", "vwap", "volume"} else None
    strength = _safe(fetch_trade_strength, host, code) if "strength" in keyset else None
    book = _safe(fetch_order_book, host, code) if "book" in keyset else None
    daily = _safe(load_daily_frame, host, code, 130) if "chase" in keyset else None
    amount = max(qty, 1) * price

    runners: list[tuple[str, str, object]] = []
    if "strength" in keyset:
        runners.append(("strength", "체결강도", lambda: check_strength(strength, cfg)))
    if "book" in keyset:
        runners.append(("book", "호가", lambda: check_book(book, amount, cfg)))
    if "vwap" in keyset:
        runners.append(("vwap", "VWAP", lambda: check_vwap(minutes, price, cfg)))
    if "chase" in keyset:
        if daily is None:
            runners.append(("chase", "추격", None))
        else:
            runners.append(("chase", "추격", lambda: check_chase(daily, minutes, price, now, cfg)))

    for key, label, fn in runners:
        if fn is None:
            # 일봉 실패 — preflight 는 fail-open
            result.checks.append(GuardCheck(key, label, None, "일봉 조회 실패 — fail-open", hard=False))
            continue
        try:
            chk = fn()
            # preflight 확인불가는 주문 막지 않음
            if chk.ok is None:
                chk = GuardCheck(chk.key, chk.label, None, chk.detail + " — fail-open", hard=False)
            result.checks.append(chk)
        except Exception as exc:
            result.checks.append(GuardCheck(key, label, None, f"오류 fail-open: {exc}", hard=False))

    result.price = price
    return result
