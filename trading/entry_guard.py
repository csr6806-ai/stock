"""공통 진입 필터 — 모든 일반 매수 경로(auto buy·watch buy·텔레그램 buy·jggs 조건검색 buy)가 주문 직전에 호출.

판정 (기준값은 settings entry_guard):
  종합 점수     수동 매수만 — auto buy 와 같은 recmtotal 종합 점수(수급55·차트25·환경·재료) ≥ auto_buy.min_score
                (manual_min_score 로 따로 지정 가능 · manual_score_check false 면 생략). 자동 경로는 이미 점수로 걸러짐
  시간         09:10 ≤ 현재 < 15:30 (장마감까지)
  시황         소속 시장 Panic 이면 금지(패닉 추매 경로만) · Bear 면 당일 신규 진입 1종목까지
  유동성       20일 평균·당일 페이스는 참고 표시만. 매수 SKIP·경고에 쓰지 않음
  거래량       최근 1분봉 5개 거래량 ≥ 당일 5분 평균 × volume_burst_ratio(기본 1.2, ka10080)
  체결강도     최근 체결 3틱 평균 ≥ 100 · 최저 ≥ 90 (ka10003)
  호가         스프레드 ≤ 2틱 · 매도·매수 1~5호가 잔량 금액 각각 ≥ 주문 금액 × 3 (ka10004)
  VWAP         VWAP ≤ 현재가 ≤ VWAP × 1.03 (당일 분봉 누적)
  RSI(14)      눌림목 40~65 · 추세 50~72 · 공통 75 미만 (일봉)
  MACD         눌림목 히스토그램 전일 이상 · 추세 히스토그램 > 0 (12,26,9 일봉)
  추격 금지    당일 +8% 미만 · 시초가 갭 +4%↑ 이면 10:00 이후 시가 위에서만
  계획 정합    수동: 현재가 ≤ 추천 진입가 × 1.02 · 목표가 > 현재가 · 손익비 ≥ min_rr
                자동: 계획 진입가·RR 필터는 **차단하지 않음** — 표시·½ soft만 (SKIP 삭제)
  (업종 분산은 trading/portfolio_risk 가 맡는다 — 섹터 Hard 기각 · Soft 배정액 축소)
  장 초반      10:30 전 당일 신규 진입 5종목까지
  재진입       손실 매도 후 2영업일 동안 재매수 금지
  상한가       현재가 ≥ 상한가 × 97% 금지
  재무/시총    ka10001 PER·PBR·ROE·시총(억원)·250일 고저 위치 (total_score 가중치와 독립)
                적자 ROE는 soft(자동 ½) · 자본잠식·초소형주만 hard
  신용비율     ka10013 잔고율(remn_rt) 과열 — 반대매매 급락 방어 (없으면 ka10001 crd_rt 보조)

결과: pass(전부 통과) / skip(자동 경로에서 **심각** 실패만) / warn(수동 매수 — 경고 후 y/n 확인).
자동 경로(`auto_soften`): 거래량·체결강도·VWAP·RSI·MACD·완만 추격·손익비 근접 미달·재무 soft·적자 ROE·신용 soft·
계획 진입가/RR 미달 등은 ½배정 통과.
심각 차단: 시간·Panic·Bear 한도·호가 스프레드·장 초반 한도·실손실 재진입·상한가·
당일 급등 chase_hard_pct 이상·자본잠식(PBR<0)·초소형주·신용과열(≥hard_credit_ratio_pct).
(자동에서 계획 실현불가·RR 붕괴는 더 이상 SKIP 하지 않음 — ½ soft 표시만)
조회는 됐지만 필드가 빈 항목(모의투자 체결강도·호가·재무 미제공 등)은 '확인 불가'로 표시만 하고 통과시킨다.
분봉·체결강도·호가·재무/신용 조회 실패는 자동 경로에서 fail-open.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

from utils.formatters import to_float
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
    severe: bool = False  # 자동 경로에서도 SKIP 유지하는 심각 실패
    rr_report: object | None = None  # RRLevelReport (계획 항목)
    tag: str = ""  # auto_buy 복합감액 사유 (NEAR_MISS_RR · PREFLIGHT_DRIFT 등)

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
    rr_report: object | None = None  # 마지막 계획 RR 진단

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
        out = [c.line for c in rows]
        report = self.rr_report
        if report is None:
            for c in self.checks:
                if getattr(c, "rr_report", None) is not None:
                    report = c.rr_report
                    break
        show_rr = report is not None and (
            not only_issues
            or any(c.key == "plan" and c.ok is not True for c in self.checks)
            or (getattr(report, "verdict", "") in ("block", "soft"))
        )
        if show_rr:
            out.append(format_rr_detail(report))
        return out


# ---------------------------------------------------------------------------
# 당일 진입 기록 (Bear·장 초반 진입 수 제한)
# ---------------------------------------------------------------------------


SCORE_CACHE_SEC = 600  # 진입 필터에서 매긴 수동 매수 종합 점수를 주문 근거 기록·y 재전송에 재사용하는 시간
_score_cache: dict[str, tuple[float, object]] = {}
_score_lock = threading.Lock()
_fund_cache: dict[str, tuple[float, dict]] = {}
_credit_cache: dict[str, tuple[float, dict | None]] = {}
_fund_lock = threading.Lock()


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


def _norm_code(code: str) -> str:
    from utils.formatters import normalize_stk_cd

    return normalize_stk_cd(code)


def _entry_scope(scope: str | None = None) -> str:
    if scope:
        return scope
    try:
        from utils.session import get_trading_mode

        mode = get_trading_mode() or "paper"
    except Exception:
        mode = "paper"
    return f"kiwoom:{mode}"


def _unique_codes(raw) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in raw or []:
        code = _norm_code(str(item))
        if not code or code in seen:
            continue
        seen.add(code)
        out.append(code)
    return out


def _scope_codes(data: dict, scope: str, today: str) -> list[str]:
    if data.get("date") != today:
        return []
    scopes = data.get("scopes")
    if isinstance(scopes, dict) and scope in scopes:
        return _unique_codes(scopes.get(scope))
    # 예전 파일은 키움 당일 기록만 codes 에 있었다. 한투 한도와는 섞지 않는다.
    if scope.startswith("kiwoom:"):
        return _unique_codes(data.get("codes"))
    return []


def _addon_only_codes(day: str) -> set[str]:
    """오늘 체결이 추매뿐인 종목. 남은 수량이 이번 체결보다 크면 신규 진입이 아니다."""
    import csv

    from utils.trade_log_paths import log_csv_path

    path = log_csv_path(day)
    if not path.is_file():
        return set()
    saw_buy: set[str] = set()
    saw_new: set[str] = set()
    try:
        with path.open(encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                if "매수" not in str(row.get("매수매도") or ""):
                    continue
                code = _norm_code(str(row.get("종목코드") or ""))
                if not code:
                    continue
                saw_buy.add(code)
                try:
                    qty = abs(int(float(str(row.get("수량") or "0").replace(",", ""))))
                    left = abs(int(float(str(row.get("남은주식수량") or "0").replace(",", ""))))
                except ValueError:
                    saw_new.add(code)
                    continue
                if left <= qty:
                    saw_new.add(code)
    except OSError:
        return set()
    return saw_buy - saw_new


def _write_scope(data: dict, scope: str, today: str, codes: list[str]) -> None:
    scopes = data.get("scopes") if data.get("date") == today and isinstance(data.get("scopes"), dict) else {}
    scopes = dict(scopes)
    scopes[scope] = codes
    payload = {"date": today, "scopes": scopes}
    _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    _STATE_FILE.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")


def entries_today(now: datetime | None = None, *, scope: str | None = None) -> list[str]:
    today = (now or datetime.now()).strftime("%Y%m%d")
    key = _entry_scope(scope)
    with _state_lock:
        data = _load_state()
        codes = _scope_codes(data, key, today)
    if key.startswith("kiwoom:"):
        addon_only = _addon_only_codes(today)
        codes = [code for code in codes if code not in addon_only]
    return codes


def record_entry(code: str, *, scope: str | None = None, new_entry: bool = True) -> None:
    """신규 매수 주문 접수 후 호출. 추매는 장 초반·Bear 신규 한도에 넣지 않는다."""
    if not new_entry:
        return
    today = datetime.now().strftime("%Y%m%d")
    key = _entry_scope(scope)
    norm = _norm_code(code)
    if not norm:
        return
    with _state_lock:
        data = _load_state()
        codes = _scope_codes(data, key, today)
        if norm not in codes:
            codes.append(norm)
        _write_scope(data, key, today, codes)


def release_entry(code: str, *, scope: str | None = None) -> None:
    """신규 매수가 한 주도 체결되지 않고 끝났으면 당일 진입 기록에서 뺀다."""
    today = datetime.now().strftime("%Y%m%d")
    key = _entry_scope(scope)
    norm = _norm_code(code)
    with _state_lock:
        data = _load_state()
        codes = [item for item in _scope_codes(data, key, today) if item != norm]
        if data.get("date") == today:
            _write_scope(data, key, today, codes)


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
    return GuardCheck(
        "time",
        "시간",
        ok,
        f"{now:%H:%M} (허용 {cfg['start']}~{cfg['end']}, 장 초반 가드·장마감 이후 금지)",
        severe=not ok,
    )


def check_market(market, today_codes: list[str], code: str, cfg: dict) -> GuardCheck:
    if market is None:
        return GuardCheck("market", "시황", None, "소속 시장 시황 미확인")
    name = f"{market.kr_name} {market.state}"
    if market.panic:
        return GuardCheck("market", "시황", False, f"{name} — 일반 진입 금지 (panic 추매 검토 경로만)", severe=True)
    if market.state == "Bear":
        used = [c for c in today_codes if c != code]
        limit = int(cfg["bear_max_entries"])
        ok = len(used) < limit
        return GuardCheck(
            "market", "시황", ok, f"{name} — 당일 신규 진입 {len(used)}/{limit}종목", severe=not ok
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
        return GuardCheck("liquidity", "유동성", None, "일봉 거래대금 부족 — 참고", hard=False)
    avg = float(hist["trade_value"].tail(20).mean())
    floor = float(cfg["min_avg_value_kosdaq_mil"] if market_code == "10" else cfg["min_avg_value_kospi_mil"])
    detail = f"20일 평균 {avg / 100:,.0f}억 (참고 {floor / 100:,.0f}억)"
    if today is not None:
        factor = intraday_volume_factor(str(today["date"]), now)
        pace = float(today["trade_value"]) / factor / avg if avg > 0 else 0.0
        detail += f" · 당일 환산 {pace:.2f}배 (참고 {float(cfg['min_value_pace']):g}배)"
    return GuardCheck("liquidity", "유동성", True, f"{detail} · 매수 차단 없음")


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
    spread_ok = spread <= int(cfg["max_spread_ticks"])
    ok = spread_ok and ask >= need and bid >= need
    return GuardCheck(
        "book", "호가", ok,
        f"스프레드 {spread}틱 (≤{cfg['max_spread_ticks']}) · 매도 5호가 {ask / 1e6:,.1f}백만 · 매수 5호가 {bid / 1e6:,.1f}백만 "
        f"(주문 {amount / 1e6:,.1f}백만 × {mult:g} 이상)",
        severe=(not ok) and (not spread_ok),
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
    ok = lo <= value <= hi
    hard_max = float(cfg.get("rsi_hard_max", 90.0))
    return GuardCheck(
        "rsi",
        "RSI",
        ok,
        f"RSI14 {value:.1f} (허용 {band})",
        severe=(not ok) and value >= hard_max,
    )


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


def check_chase(
    daily: pd.DataFrame,
    minutes: list[dict] | None,
    price: int,
    now: datetime,
    cfg: dict,
    *,
    host: str = "",
    code: str = "",
) -> GuardCheck:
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
    gap_hard = False
    if gap >= gap_cut:
        tailwind = False
        if host and code:
            try:
                from trading.us_open_bias import gap_allows_for_code

                tailwind = gap_allows_for_code(host, code, gap, now=now)
            except Exception as exc:
                print(f"[entry] 미국 섹터 갭 확인 실패: {exc}", flush=True)
                tailwind = False
        if tailwind:
            detail += f" ≥ +{gap_cut:g}% · 미국 섹터 동조로 시초 대기 생략"
        else:
            held = not _before(now, cfg["gap_wait_until"]) and price >= opened
            ok = ok and held
            gap_hard = (not held) and _before(now, cfg["gap_wait_until"])
            detail += f" ≥ +{gap_cut:g}% → {cfg['gap_wait_until']} 이후 시가({opened:,.0f}) 위 {'충족' if held else '미충족'}"
    hard_pct = float(cfg.get("chase_hard_pct", 25.0))
    severe = (not ok) and (change >= hard_pct or gap_hard)
    return GuardCheck("chase", "추격", ok, detail, severe=severe)


def recheck_gap_queue_item(
    *,
    now: datetime | None = None,
    price: int = 0,
    minutes: list[dict] | None = None,
    strength: list[float] | None = None,
    cfg: dict | None = None,
    host: str = "",
    code: str = "",
) -> tuple[str, str]:
    """갭 대기 큐 종목 재검증 — gap_wait_until 이후 VWAP·체결강도, 만료 시 expired.

    returns (status, detail) status ∈ waiting|ready|expired
    """
    from trading.gap_queue import evaluate_gap_queue_entry

    return evaluate_gap_queue_entry(
        now=now, price=price, minutes=minutes, strength=strength, cfg=cfg or get_entry_guard(), host=host, code=code
    )


@dataclass
class RRLevelReport:
    """손익비 1:N 적합성 진단 — 실질 RR·도달 가능성·역산 가격대."""

    code: str = ""
    name: str = ""
    price: int = 0
    entry: int = 0
    stop: int = 0
    target: int = 0
    min_rr: float = 2.0
    gross_rr: float = 0.0
    net_rr: float = 0.0
    cost_buffer_pct: float = 0.3
    feasible: bool = False
    feasible_note: str = ""
    atr_pct: float | None = None
    target_pct: float = 0.0
    stop_pct: float = 0.0
    atr_cap_pct: float | None = None
    # True: 방향·상한가는 OK 인데 ATR×N 목표폭만 초과 → 자동 soft 후보
    atr_overshoot_only: bool = False
    atr_overshoot_pct: float = 0.0  # target_pct - atr_cap_pct (양수면 초과)
    max_entry_for_rr: int = 0
    target_for_rr: int = 0
    target_for_rr_pct: float = 0.0
    stop_for_rr: int = 0
    stop_for_rr_pct: float = 0.0
    stop_too_tight: bool = False
    verdict: str = ""  # pass | soft | block
    summary: str = ""

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})" if self.name and self.code else (self.name or self.code or "")


def net_rr(
    price: float,
    stop: float,
    target: float,
    *,
    cost_buffer_pct: float = 0.3,
) -> float:
    """비용 보정 실질 손익비. price<=stop 이면 0."""
    p, s, t = float(price), float(stop), float(target)
    if p <= s:
        return 0.0
    b = max(0.0, float(cost_buffer_pct)) / 100.0
    reward = (t - p) - p * b
    risk = (p - s) + p * b
    if risk <= 0 or reward <= 0:
        return 0.0
    return reward / risk


def _max_entry_for_rr(
    stop: float,
    target: float,
    min_rr: float,
    *,
    cost_buffer_pct: float = 0.3,
) -> int:
    """R:R ≥ min_rr 성립 최대 매수가 (KRX 호가 내림)."""
    from utils.krx_tick import align_krx_price, krx_tick_size

    s, t = float(stop), float(target)
    if t <= s or min_rr <= 0:
        return 0
    b = max(0.0, float(cost_buffer_pct)) / 100.0
    denom = (1.0 + b) * (1.0 + float(min_rr))
    raw = (t + float(min_rr) * s) / denom if denom > 0 else 0.0
    if raw <= s:
        return 0
    cand = align_krx_price(int(raw))
    # 호가 단위로 내려가며 net_rr 충족 확인
    for _ in range(40):
        if cand <= s:
            return 0
        if net_rr(cand, s, t, cost_buffer_pct=cost_buffer_pct) >= min_rr - 1e-9:
            return cand
        tick = krx_tick_size(cand)
        nxt = align_krx_price(cand - tick)
        if nxt >= cand:
            break
        cand = nxt
    return 0


def _target_for_rr(
    price: float,
    stop: float,
    min_rr: float,
    *,
    cost_buffer_pct: float = 0.3,
) -> int:
    from utils.krx_tick import align_krx_price_up

    p, s = float(price), float(stop)
    if p <= s or min_rr <= 0:
        return 0
    b = max(0.0, float(cost_buffer_pct)) / 100.0
    raw = p * (1.0 + b + float(min_rr) * b) + float(min_rr) * (p - s)
    return align_krx_price_up(int(raw + 0.999))


def _stop_for_rr(
    price: float,
    target: float,
    min_rr: float,
    *,
    cost_buffer_pct: float = 0.3,
) -> int:
    from utils.krx_tick import align_krx_price

    p, t = float(price), float(target)
    if t <= p or min_rr <= 0:
        return 0
    b = max(0.0, float(cost_buffer_pct)) / 100.0
    reward = (t - p) - p * b
    if reward <= 0:
        return 0
    raw = p * (1.0 + b) - reward / float(min_rr)
    if raw >= p:
        return 0
    return align_krx_price(max(1, int(raw)))


def analyze_rr_levels(
    price: int | float,
    entry: int | float,
    stop: int | float,
    target: int | float,
    *,
    atr_pct: float | None = None,
    upper_limit: int | float = 0,
    cfg: dict | None = None,
    code: str = "",
    name: str = "",
) -> RRLevelReport:
    """실질 손익비·도달 가능성·1:N 성립 가격대 역산."""
    cfg = cfg or get_entry_guard()
    try:
        min_rr = max(0.0, float(cfg.get("min_rr", 2.0)))
    except (TypeError, ValueError):
        min_rr = 2.0
    try:
        try:
            from utils.trade_costs import roundtrip_cost_pct

            _cost_default = roundtrip_cost_pct(include_slippage=True)
        except Exception:
            _cost_default = 0.3
        cost_pct = max(0.0, float(cfg.get("rr_cost_buffer_pct", _cost_default)))
    except (TypeError, ValueError):
        cost_pct = 0.3
    try:
        atr_mult = max(0.0, float(cfg.get("rr_max_atr_mult", 4.0)))
    except (TypeError, ValueError):
        atr_mult = 4.0

    p = int(price or 0)
    e = int(entry or p)
    s = int(stop or 0)
    t = int(target or 0)
    report = RRLevelReport(
        code=code,
        name=name or code,
        price=p,
        entry=e,
        stop=s,
        target=t,
        min_rr=min_rr,
        cost_buffer_pct=cost_pct,
        atr_pct=(lambda v: v if v is not None and v > 0 else None)(to_float(atr_pct, None)),
    )
    if p <= 0 or s <= 0 or t <= 0:
        report.feasible = False
        report.feasible_note = "가격·손절·목표 부족"
        report.verdict = "block"
        report.summary = "계획 데이터 부족으로 손익비 진단 불가"
        return report

    report.gross_rr = (t - p) / (p - s) if p > s else 0.0
    report.net_rr = net_rr(p, s, t, cost_buffer_pct=cost_pct)
    report.target_pct = (t / p - 1.0) * 100.0
    report.stop_pct = (s / p - 1.0) * 100.0

    # 도달 가능성 (방향·상한가 = hard, ATR 목표폭 = soft 후보 가능)
    reasons: list[str] = []
    direction_ok = t > p
    if not direction_ok:
        reasons.append("목표가 ≤ 현재가")
    upper = int(upper_limit or 0)
    upper_ok = True
    if upper > 0 and t > upper:
        upper_ok = False
        reasons.append(f"목표가 {t:,} > 상한가 {upper:,}")
    atr_cap = None
    atr_ok = True
    if report.atr_pct is not None and atr_mult > 0:
        atr_cap = report.atr_pct * atr_mult
        report.atr_cap_pct = atr_cap
        if report.target_pct > atr_cap + 1e-9:
            atr_ok = False
            report.atr_overshoot_pct = report.target_pct - atr_cap
            reasons.append(
                f"목표폭 {report.target_pct:+.1f}% > ATR×{atr_mult:g} 상한 {atr_cap:+.1f}%"
            )
    hard_ok = direction_ok and upper_ok and p > s
    report.atr_overshoot_only = hard_ok and not atr_ok
    report.feasible = hard_ok and atr_ok
    if report.feasible:
        if atr_cap is not None:
            report.feasible_note = f"OK (목표폭 {report.target_pct:+.1f}% <= ATR {atr_mult:g}배 상한 {atr_cap:+.1f}%)"
        else:
            report.feasible_note = "OK (상한가·목표가 방향 정상, ATR 미산출)"
    else:
        report.feasible_note = " · ".join(reasons) if reasons else "실현 가능성 미충족"

    report.max_entry_for_rr = _max_entry_for_rr(s, t, min_rr, cost_buffer_pct=cost_pct)
    report.target_for_rr = _target_for_rr(p, s, min_rr, cost_buffer_pct=cost_pct)
    report.target_for_rr_pct = (report.target_for_rr / p - 1.0) * 100.0 if p and report.target_for_rr else 0.0
    report.stop_for_rr = _stop_for_rr(p, t, min_rr, cost_buffer_pct=cost_pct)
    report.stop_for_rr_pct = (report.stop_for_rr / p - 1.0) * 100.0 if p and report.stop_for_rr else 0.0

    try:
        from utils.settings import get_exit_policy

        stop_min = float(get_exit_policy().get("stop_min_pct", 3.0))
    except Exception:
        stop_min = 3.0
    if report.stop_for_rr and abs(report.stop_for_rr_pct) < stop_min:
        report.stop_too_tight = True

    return report


def format_rr_detail(report: RRLevelReport) -> str:
    """텔레그램 손익비 1:2 상세 설명 (이모지 없음)."""
    label = report.label or "종목"
    if report.verdict == "pass":
        judge = f"매수 적합 (실질 손익비 {report.net_rr:.2f} / 기준 {report.min_rr:.2f})"
    elif report.verdict == "soft":
        judge = f"근접 완화 통과 (실질 손익비 {report.net_rr:.2f} / 기준 {report.min_rr:.2f})"
    else:
        judge = f"매수 보류 (실질 손익비 {report.net_rr:.2f} / 기준 {report.min_rr:.2f} 미달)"
        if not report.feasible:
            judge = f"매수 보류 (실현 가능성 미충족 · 실질 손익비 {report.net_rr:.2f})"

    max_e = report.max_entry_for_rr
    if max_e > 0 and report.price > 0:
        pull = (max_e / report.price - 1.0) * 100.0
        max_line = f"{max_e:,}원 이하 (현재가 대비 {pull:+.1f}% 눌림 시 진입 가능)"
    else:
        max_line = "산출 불가"

    need_t = report.target_for_rr
    if need_t > 0:
        tgt_line = f"{need_t:,}원 이상 ({report.target_for_rr_pct:+.1f}% 필요)"
    else:
        tgt_line = "산출 불가"

    stop_line = "산출 불가"
    if report.stop_for_rr > 0:
        stop_line = f"{report.stop_for_rr:,}원 이상 ({report.stop_for_rr_pct:+.1f}%"
        if report.stop_too_tight:
            stop_line += ", 최소 손절폭 미달·실전 흔들림 이탈 위험"
        else:
            stop_line += ", 최소 손절폭 준수"
        stop_line += ")"

    if report.summary:
        summary = report.summary
    elif max_e > 0 and report.price > max_e:
        summary = f"{max_e:,}원 이하 눌림목 대기 또는 목표가 {need_t:,}원 상향 근거 확인 후 진입 권고"
    elif report.verdict == "pass":
        summary = f"실질 손익비 {report.net_rr:.2f} ≥ {report.min_rr:.2f} · 계획 유지 진입 가능"
    else:
        summary = "손익비·실현 가능성 재검토 후 진입"

    lines = [
        "====================",
        f"[1] 손익비 1:{report.min_rr:g} 매수 적합성 진단 - {label}",
        "* 판정: " + judge,
        (
            f"* 현재 계획: 현재가 {report.price:,}원 / 손절 {report.stop:,}원({report.stop_pct:+.1f}%)"
            f" / 목표 {report.target:,}원({report.target_pct:+.1f}%)"
        ),
        f"* 실현 가능성: {report.feasible_note}",
        f"- 1:{report.min_rr:g} 가능 매수 상한가: {max_line}",
        f"- 현재가 기준 1:{report.min_rr:g} 필요 목표가: {tgt_line}",
        f"- 현재가/목표가 기준 허용 손절가: {stop_line}",
        f"> 요약: {summary}",
        "====================",
    ]
    return "\n".join(lines)


def _atr_overshoot_softable(report: RRLevelReport, cfg: dict, *, min_rr: float) -> bool:
    """ATR 목표폭만 소폭 초과일 때 자동 soft 허용 여부.

    - soft_slack(기본 3%p) 이내: 허용
    - soft_slack ~ hard_slack(기본 10%p): 실질RR ≥ min_rr 이면 허용
    - hard_slack 초과: 거부 (허황 목표 하드 차단)
    """
    if not report.atr_overshoot_only:
        return False
    try:
        soft_slack = max(0.0, float(cfg.get("rr_atr_soft_slack_pct", 3.0)))
    except (TypeError, ValueError):
        soft_slack = 3.0
    try:
        hard_slack = max(soft_slack, float(cfg.get("rr_atr_hard_slack_pct", 10.0)))
    except (TypeError, ValueError):
        hard_slack = max(soft_slack, 10.0)
    overshoot = float(report.atr_overshoot_pct or 0.0)
    if overshoot <= soft_slack + 1e-9:
        return True
    if overshoot > hard_slack + 1e-9:
        return False
    return report.net_rr + 1e-9 >= float(min_rr)


def _plan_rebuild_target(
    price: int,
    stop: float,
    *,
    atr_pct: float | None,
    cfg: dict,
    min_rr_needed: float,
) -> int | None:
    """직전저항 목표가 붕괴 시 자동 경로용 목표가 재산출 (ATR×N 과 비용보정 하한 RR 중 큰 쪽)."""
    import math

    from utils.krx_tick import align_krx_price_up

    px = int(price or 0)
    st = float(stop or 0)
    if px <= 0 or st <= 0 or px <= st:
        return None
    try:
        atr_mult = max(0.0, float(cfg.get("plan_rebuild_atr_mult", 3.0)))
    except (TypeError, ValueError):
        atr_mult = 3.0
    try:
        cost_buf = float(cfg.get("rr_cost_buffer_pct", 0.3))
    except (TypeError, ValueError):
        cost_buf = 0.3
    # 명목 RR이 아니라 실질RR(비용 버퍼) 기준으로 목표가를 잡는다.
    # (명목만 맞추면 재산출 후에도 실질RR이 rr_hard 미달로 다시 차단됨)
    rr_tgt = _target_for_rr(px, st, float(min_rr_needed), cost_buffer_pct=cost_buf)
    candidates: list[float] = []
    if rr_tgt > px:
        candidates.append(float(rr_tgt))
    if atr_pct is not None and float(atr_pct) > 0 and atr_mult > 0:
        candidates.append(px + px * (float(atr_pct) / 100.0) * atr_mult)
    if not candidates:
        return None
    raw = max(candidates)
    if raw <= px:
        return None
    return int(align_krx_price_up(math.ceil(raw)))


def _plan_detail(
    *,
    entry: float,
    stop: float,
    target: float,
    price: int,
    prem_cap: float,
    prem_ok: bool,
    min_rr: float,
    report: RRLevelReport,
) -> str:
    """실패 사유를 앞에 두고, 진입가 프리미엄은 통과/초과를 구분해 표시.
    label '계획'과 붙여 쓸 때 '계획 계획진입'이 되지 않도록 '진입가'로 표기."""
    prem = (price / entry - 1) * 100 if entry else 0.0
    bits: list[str] = []
    if not prem_ok:
        bits.append(f"진입가 {entry:,.0f} 대비 {prem:+.1f}% 초과(≤+{prem_cap:g}%)")
    else:
        bits.append(f"진입가 {entry:,.0f} 대비 {prem:+.1f}% (한도 내 ≤+{prem_cap:g}%)")
    bits.append(f"손절 {stop:,.0f}")
    bits.append(f"목표 {target:,.0f}")
    bits.append(f"명목RR {report.gross_rr:.2f}")
    bits.append(f"실질RR {report.net_rr:.2f} (≥{min_rr:g})")
    if not report.feasible:
        bits.append(f"실현성 FAIL({report.feasible_note})")
    return " · ".join(bits)


def _plan_auto_release(
    detail: str,
    report: RRLevelReport,
    *,
    note: str = "계획차단해제(½)",
    tag: str = "NEAR_MISS_RR",
) -> GuardCheck:
    """자동 경로: 계획 진입가·RR 필터는 SKIP 하지 않고 ½ soft 표시만."""
    report.verdict = "soft"
    if not (report.summary or "").strip():
        report.summary = "계획 진입 필터 차단 해제 → ½배정"
    return GuardCheck(
        "plan",
        "계획",
        True,
        f"{detail} · {note}",
        soft=True,
        rr_report=report,
        tag=tag,
    )


def check_plan(
    plan: dict | None,
    price: int,
    cfg: dict,
    *,
    atr_pct: float | None = None,
    upper: int = 0,
    code: str = "",
    name: str = "",
    auto: bool = False,
) -> GuardCheck:
    auto_soften = bool(auto) and bool(cfg.get("auto_soften", True))
    if not plan or not plan.get("stop") or not plan.get("target"):
        if auto_soften:
            report = RRLevelReport()
            report.verdict = "soft"
            report.summary = "매매 계획 없음 — 계획 필터 차단 해제"
            return _plan_auto_release(
                "매매 계획 산출 불가", report, note="계획차단해제(½)", tag="NEAR_MISS_RR"
            )
        return GuardCheck("plan", "계획", None, "매매 계획 산출 불가", hard=True, severe=True)
    entry, stop, target = float(plan.get("entry") or price), float(plan["stop"]), float(plan["target"])
    prem_cap = float(cfg.get("plan_max_premium_pct", 2.0))
    min_rr = float(cfg.get("min_rr", 2.0))
    rr_strict = bool(cfg.get("rr_strict", True))
    prem_ok = price <= entry * (1 + prem_cap / 100)
    atr_use = atr_pct if atr_pct is not None else (float(plan["atr_pct"]) if plan.get("atr_pct") else None)

    report = analyze_rr_levels(
        price,
        entry,
        stop,
        target,
        atr_pct=atr_use,
        upper_limit=upper,
        cfg=cfg,
        code=code,
        name=name,
    )
    detail = _plan_detail(
        entry=entry,
        stop=stop,
        target=target,
        price=price,
        prem_cap=prem_cap,
        prem_ok=prem_ok,
        min_rr=min_rr,
        report=report,
    )

    rr_ok = report.net_rr + 1e-9 >= min_rr
    base_ok = prem_ok and report.feasible and rr_ok
    try:
        rr_hard = max(0.0, float(cfg.get("rr_hard_min", 0.8)))
    except (TypeError, ValueError):
        rr_hard = 0.8

    if base_ok:
        report.verdict = "pass"
        report.summary = f"실질 손익비 {report.net_rr:.2f} ≥ {min_rr:g} · 실현 가능성 충족"
        return GuardCheck("plan", "계획", True, detail, rr_report=report)

    # 자동 + 진입가 이하 + RR 붕괴: 목표가 재산출 후 ½ soft (가능하면 목표 갱신)
    if auto_soften and prem_ok and price <= entry and report.net_rr < rr_hard:
        new_tgt = _plan_rebuild_target(
            price, stop, atr_pct=atr_use, cfg=cfg, min_rr_needed=rr_hard
        )
        if new_tgt is not None and new_tgt > target:
            rebuilt = analyze_rr_levels(
                price,
                entry,
                stop,
                new_tgt,
                atr_pct=atr_use,
                upper_limit=upper,
                cfg=cfg,
                code=code,
                name=name,
            )
            atr_soft_ok = (
                rebuilt.feasible
                or (
                    rebuilt.atr_overshoot_only
                    and _atr_overshoot_softable(rebuilt, cfg, min_rr=rr_hard)
                )
            )
            if atr_soft_ok and rebuilt.net_rr + 1e-9 >= rr_hard:
                report = rebuilt
                detail = _plan_detail(
                    entry=entry,
                    stop=stop,
                    target=float(new_tgt),
                    price=price,
                    prem_cap=prem_cap,
                    prem_ok=prem_ok,
                    min_rr=min_rr,
                    report=report,
                )
                report.verdict = "soft"
                report.summary = (
                    f"직전저항 목표 {target:,.0f}→{new_tgt:,} 재산출 "
                    f"(실질RR {report.net_rr:.2f}) → ½배정"
                )
                return GuardCheck(
                    "plan",
                    "계획",
                    True,
                    f"{detail} · 목표가 재산출 {target:,.0f}→{new_tgt:,} · 자동완화(½)",
                    soft=True,
                    rr_report=report,
                    tag="NEAR_MISS_RR",
                )

    # 실현 가능성 실패
    if not report.feasible:
        atr_soft = (
            auto_soften
            and prem_ok
            and report.net_rr + 1e-9 >= rr_hard
            and _atr_overshoot_softable(report, cfg, min_rr=min_rr)
        )
        if atr_soft:
            over = report.atr_overshoot_pct
            cap = report.atr_cap_pct
            report.verdict = "soft"
            report.summary = (
                f"ATR 목표폭 +{over:.1f}%p 초과완화"
                f"(상한 {cap:+.1f}% · 목표 {report.target_pct:+.1f}%) → ½배정"
            )
            return GuardCheck(
                "plan",
                "계획",
                True,
                f"{detail} · 자동완화(ATR 소폭 초과 +{over:.1f}%p → ½배정)",
                soft=True,
                rr_report=report,
                tag="NEAR_MISS_ATR",
            )
        report.verdict = "block"
        report.summary = report.feasible_note or "실현 가능성 미충족"
        if auto_soften:
            return _plan_auto_release(detail, report)
        return GuardCheck("plan", "계획", False, detail, rr_report=report, severe=True)

    # 자동: 실현 가능하고 실질RR 이 하한 이상이면 ½ 통과
    if auto_soften and report.net_rr + 1e-9 >= rr_hard:
        report.verdict = "soft"
        report.summary = f"실질RR {report.net_rr:.2f} · 자동완화(하한 {rr_hard:g}↑) → ½배정"
        return GuardCheck(
            "plan",
            "계획",
            True,
            f"{detail} · 자동완화(실질RR {report.net_rr:.2f} ≥ {rr_hard:g} → ½배정)",
            soft=True,
            rr_report=report,
            tag="NEAR_MISS_RR",
        )
    # 자동: RR/진입가 필터는 더 이상 SKIP 하지 않음 — 표시 + ½ soft
    if auto_soften:
        report.verdict = "soft"
        report.summary = (
            f"실질 손익비 {report.net_rr:.2f} · 계획 필터 차단 해제 → ½배정"
        )
        return _plan_auto_release(detail, report)

    # rr_strict 또는 프리미엄 실패 → 즉시 차단 (near_miss 없음) — 수동만
    if rr_strict or not prem_ok:
        report.verdict = "block"
        if report.max_entry_for_rr and price > report.max_entry_for_rr:
            report.summary = (
                f"{report.max_entry_for_rr:,}원 이하 눌림목 대기 또는 "
                f"목표가 {report.target_for_rr:,}원 상향 근거 확인 후 진입 권고"
            )
        else:
            report.summary = f"실질 손익비 {report.net_rr:.2f} < {min_rr:g}"
        return GuardCheck("plan", "계획", False, detail, rr_report=report, severe=True)

    # rr_strict=False 일 때만 기존 near_miss soft
    rr_slack = max(0.0, float(cfg.get("rr_near_miss", 0.2)))
    if (
        bool(cfg.get("near_miss_soften", True))
        and prem_ok
        and rr_slack > 0
        and report.net_rr >= min_rr - rr_slack
        and report.net_rr < min_rr
    ):
        report.verdict = "soft"
        report.summary = f"실질RR {report.net_rr:.2f} 근접완화(−{rr_slack:g}) → ½배정"
        return GuardCheck(
            "plan",
            "계획",
            True,
            f"{detail} · 근접완화(실질RR −{rr_slack:g} 이내 → ½배정)",
            soft=True,
            rr_report=report,
            tag="NEAR_MISS_RR",
        )
    report.verdict = "block"

    if report.max_entry_for_rr and price > report.max_entry_for_rr:
        report.summary = (
            f"{report.max_entry_for_rr:,}원 이하 눌림목 대기 또는 "
            f"목표가 {report.target_for_rr:,}원 상향 근거 확인 후 진입 권고"
        )
    else:
        report.summary = f"실질 손익비 {report.net_rr:.2f} < {min_rr:g}"
    return GuardCheck("plan", "계획", False, detail, rr_report=report, severe=True)


def check_early(today_codes: list[str], code: str, now: datetime, cfg: dict) -> GuardCheck:
    used = [c for c in today_codes if c != code]
    try:
        limit = int(cfg.get("early_max_entries", 5))
    except (TypeError, ValueError):
        limit = 5
    limit = max(0, limit)
    if not _before(now, cfg["early_until"]):
        return GuardCheck("early", "장 초반", True, f"{cfg['early_until']} 이후 (당일 신규 진입 {len(used)}종목)")
    ok = len(used) < limit
    return GuardCheck(
        "early", "장 초반", ok, f"{cfg['early_until']} 전 당일 신규 진입 {len(used)}/{limit}종목", severe=not ok
    )


def check_reentry(code: str, now: datetime, cfg: dict) -> GuardCheck:
    from trading.exit_policy import business_days_since
    from utils.sell_cooldown import last_loss_sell_day

    try:
        day = last_loss_sell_day(code)
    except Exception as exc:
        return GuardCheck("reentry", "재진입", None, f"재진입 확인 불가 ({exc}) — fail-open", hard=False)
    days = int(cfg["loss_reentry_days"])
    if not day:
        return GuardCheck("reentry", "재진입", True, "최근 손실 매도 없음")
    passed = business_days_since(day, now)
    ok = passed >= days
    return GuardCheck(
        "reentry",
        "재진입",
        ok,
        f"{day[4:6]}/{day[6:8]} 손실 매도 후 {passed}영업일 (기준 {days}영업일)",
        severe=not ok,
    )


def _parse_float(val) -> float | None:
    """키움 문자열(콤마·부호·공백·N/A) → float. 비수치면 None (예외 없음)."""
    if val is None:
        return None
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        try:
            f = float(val)
        except (TypeError, ValueError):
            return None
        return None if f != f else f  # NaN
    text = str(val).strip().replace(",", "").replace("%", "")
    if not text or text.upper() in ("N/A", "NA", "-", "--", "NONE", "NULL"):
        return None
    text = text.lstrip("+")
    try:
        f = float(text)
    except ValueError:
        return None
    return None if f != f else f


def _extract_ka10001_fundamentals(body: dict) -> dict:
    """ka10001 body → 재무/시총/250일 필드. mac 단위=억원. 가격 고저는 절댓값."""
    body = body or {}
    high = _parse_float(body.get("250hgst"))
    low = _parse_float(body.get("250lwst"))
    return {
        "per": _parse_float(body.get("per")),
        "pbr": _parse_float(body.get("pbr")),
        "roe": _parse_float(body.get("roe")),
        "eps": _parse_float(body.get("eps")),
        "bps": _parse_float(body.get("bps")),
        "mac": _parse_float(body.get("mac")),  # 억원
        "high_250": abs(high) if high is not None else None,
        "low_250": abs(low) if low is not None else None,
        "crd_rt": _parse_float(body.get("crd_rt")),
        "cur_prc": _parse_float(body.get("cur_prc")),
    }


def _extract_ka10013_credit(body: dict) -> dict | None:
    """ka10013 → {credit_ratio, dt}. remn_rt(잔고율) 우선, 없으면 shr_rt."""
    rows = (body or {}).get("crd_trde_trend") or []
    if not isinstance(rows, list):
        return None
    for row in rows:
        if not isinstance(row, dict):
            continue
        ratio = _parse_float(row.get("remn_rt"))
        if ratio is None:
            ratio = _parse_float(row.get("shr_rt"))
        if ratio is None:
            continue
        return {"credit_ratio": ratio, "dt": str(row.get("dt") or ""), "source": "ka10013"}
    return None


def _cache_ttl_sec(cfg: dict) -> float:
    try:
        return max(0.0, float(cfg.get("fundamental_cache_sec", 3600)))
    except (TypeError, ValueError):
        return 3600.0


def fetch_fundamentals_cached(host: str, code: str, *, cfg: dict | None = None) -> dict | None:
    """ka10001 재무 추출 + TTL 캐시. 실패 시 None (fail-open)."""
    cfg = cfg or get_entry_guard()
    ttl = _cache_ttl_sec(cfg)
    now = time.time()
    with _fund_lock:
        hit = _fund_cache.get(code)
        if hit is not None and (now - hit[0]) <= ttl:
            return dict(hit[1])
    try:
        from api.ka10001 import fn_ka10001

        body = fn_ka10001(host, code)
        fundamentals = _extract_ka10001_fundamentals(body if isinstance(body, dict) else {})
    except Exception as exc:
        print(f"[entry_guard] ka10001 재무 조회 실패({code}): {exc}", flush=True)
        return None
    with _fund_lock:
        _fund_cache[code] = (now, fundamentals)
    return dict(fundamentals)


def fetch_credit_cached(host: str, code: str, *, cfg: dict | None = None) -> dict | None:
    """ka10013 신용잔고율 + TTL 캐시. 실패/빈 응답 시 None."""
    cfg = cfg or get_entry_guard()
    ttl = _cache_ttl_sec(cfg)
    now = time.time()
    with _fund_lock:
        hit = _credit_cache.get(code)
        if hit is not None and (now - hit[0]) <= ttl:
            return dict(hit[1]) if hit[1] is not None else None
    info: dict | None = None
    try:
        from api.ka10013 import fn_ka10013

        body = fn_ka10013(host, code)
        info = _extract_ka10013_credit(body if isinstance(body, dict) else {})
    except Exception as exc:
        print(f"[entry_guard] ka10013 신용 조회 실패({code}): {exc}", flush=True)
        info = None
    with _fund_lock:
        _credit_cache[code] = (now, info)
    return dict(info) if info is not None else None


def clear_fundamental_caches() -> None:
    """단위 테스트용 캐시 초기화."""
    with _fund_lock:
        _fund_cache.clear()
        _credit_cache.clear()


def check_fundamentals(
    fundamentals: dict | None,
    price: int | float,
    *,
    cfg: dict | None = None,
) -> GuardCheck:
    """재무·시총·250일 위치 가드 (total_score 가중치와 독립)."""
    cfg = cfg or get_entry_guard()
    label = "재무/시총"
    if not cfg.get("fundamental_guard_enabled", True):
        return GuardCheck("fundamentals", label, True, "비활성")

    if fundamentals is None:
        return GuardCheck("fundamentals", label, None, "재무정보 미제공(통과)", hard=False)

    per = fundamentals.get("per")
    pbr = fundamentals.get("pbr")
    roe = fundamentals.get("roe")
    mac_bil = fundamentals.get("mac")
    high_250 = fundamentals.get("high_250")
    low_250 = fundamentals.get("low_250")
    if all(v is None for v in (per, pbr, roe, mac_bil, high_250, low_250)):
        return GuardCheck("fundamentals", label, None, "재무정보 미제공(통과)", hard=False)

    try:
        max_per = float(cfg.get("max_per", 80.0))
        max_pbr = float(cfg.get("max_pbr", 10.0))
        min_roe = float(cfg.get("min_roe", 0.0))
        block_roe = float(cfg.get("block_negative_roe_below", -10.0))
        min_mac = float(cfg.get("min_market_cap_bil", 100.0))
        hard_mac = float(cfg.get("hard_min_market_cap_bil", 30.0))
        high_cut = float(cfg.get("pos_250d_high_max_pct", 98.0))
        low_cut = float(cfg.get("pos_250d_low_min_pct", 5.0))
    except (TypeError, ValueError):
        max_per, max_pbr, min_roe, block_roe = 80.0, 10.0, 0.0, -10.0
        min_mac, hard_mac, high_cut, low_cut = 100.0, 30.0, 98.0, 5.0

    hard_bits: list[str] = []
    soft_bits: list[str] = []

    if pbr is not None and pbr < 0:
        hard_bits.append(f"자본잠식 위험 PBR {pbr:.2f}")
    if mac_bil is not None and 0 < mac_bil < hard_mac:
        hard_bits.append(f"초소형주 시총 {mac_bil:.0f}억 < {hard_mac:.0f}억")

    # 적자 ROE는 soft(자동 ½배정). 바이오 등 성장주는 ROE 음수가 흔해 hard SKIP 하지 않음.
    if (
        roe is not None
        and roe <= block_roe
        and (per is None or per <= 0)
    ):
        soft_bits.append(f"심각한 적자 ROE {roe:.1f}%")
    elif roe is not None and roe < min_roe:
        soft_bits.append(f"ROE {roe:.1f}% < {min_roe:g}%")
    if per is not None and per > max_per:
        soft_bits.append(f"PER {per:.1f} > {max_per:g}")
    if pbr is not None and pbr > max_pbr:
        soft_bits.append(f"PBR {pbr:.2f} > {max_pbr:g}")
    if mac_bil is not None and hard_mac <= mac_bil < min_mac:
        soft_bits.append(f"소형주 시총 {mac_bil:.0f}억 < {min_mac:.0f}억")

    pos_pct = None
    try:
        px = abs(float(price or 0))
    except (TypeError, ValueError):
        px = 0.0
    if (
        high_250 is not None
        and low_250 is not None
        and high_250 > low_250 > 0
        and px > 0
    ):
        pos_pct = (px - low_250) / (high_250 - low_250) * 100.0
        if pos_pct <= low_cut:
            soft_bits.append(f"52주 바닥권 {pos_pct:.1f}%")
        elif pos_pct >= high_cut:
            soft_bits.append(f"52주 고점권 {pos_pct:.1f}%")

    if hard_bits:
        return GuardCheck(
            "fundamentals",
            label,
            False,
            " · ".join(hard_bits),
            hard=True,
            severe=True,
        )
    if soft_bits:
        return GuardCheck("fundamentals", label, False, " · ".join(soft_bits), hard=False)

    parts = []
    if per is not None:
        parts.append(f"PER {per:.1f}")
    if pbr is not None:
        parts.append(f"PBR {pbr:.2f}")
    if roe is not None:
        parts.append(f"ROE {roe:.1f}%")
    if mac_bil is not None:
        parts.append(f"시총 {mac_bil:,.0f}억")
    if pos_pct is not None:
        parts.append(f"250일위치 {pos_pct:.1f}%")
    detail = " / ".join(parts) if parts else "재무 기준 통과"
    return GuardCheck("fundamentals", label, True, detail)


def check_credit_ratio(credit_info: dict | None, *, cfg: dict | None = None) -> GuardCheck:
    """신용잔고율 과열 가드 (ka10013 remn_rt / 보조 crd_rt)."""
    cfg = cfg or get_entry_guard()
    label = "신용비율"
    if not cfg.get("credit_guard_enabled", True):
        return GuardCheck("credit_ratio", label, True, "비활성")
    if credit_info is None:
        return GuardCheck("credit_ratio", label, None, "신용비율 미제공(통과)", hard=False)
    ratio = credit_info.get("credit_ratio")
    if ratio is None:
        return GuardCheck("credit_ratio", label, None, "신용비율 미제공(통과)", hard=False)
    try:
        ratio_f = float(ratio)
        soft_cut = float(cfg.get("max_credit_ratio_pct", 7.0))
        hard_cut = float(cfg.get("hard_credit_ratio_pct", 10.0))
    except (TypeError, ValueError):
        return GuardCheck("credit_ratio", label, None, "신용비율 미제공(통과)", hard=False)

    if ratio_f >= hard_cut:
        return GuardCheck(
            "credit_ratio",
            label,
            False,
            f"신용과열 {ratio_f:.2f}% >= {hard_cut:.1f}%",
            hard=True,
            severe=True,
        )
    if ratio_f > soft_cut:
        return GuardCheck(
            "credit_ratio",
            label,
            False,
            f"신용주의 {ratio_f:.2f}% > {soft_cut:.1f}%",
            hard=False,
        )
    return GuardCheck("credit_ratio", label, True, f"신용비율 {ratio_f:.2f}%")


def format_fundamental_guard_report(
    result: GuardResult,
    *,
    verdict: str | None = None,
) -> str:
    """재무/신용 점검 텔레그램 요약 (이모지 없음)."""
    from trading.report_format import SEP

    fund = next((c for c in result.checks if c.key == "fundamentals"), None)
    cred = next((c for c in result.checks if c.key == "credit_ratio"), None)
    if fund is None and cred is None:
        return ""
    lines = [
        SEP,
        f"[1] 진입 가드 재무/신용 점검 ({result.name}({result.code}))",
    ]
    for chk in (fund, cred):
        if chk is None:
            continue
        tag = chk.icon
        extra = ""
        if chk.soft or (chk.ok is True and chk.soft):
            extra = " (비중 0.5배 감액)" if "½" in (chk.detail or "") or chk.soft else ""
        if chk.ok is False and not chk.severe and "감액" not in (chk.detail or ""):
            # soft failure before soften — still show scale hint
            if not chk.hard:
                extra = " (비중 0.5배 감액)"
        lines.append(f"* {tag} {chk.label}: {chk.detail}{extra}")
    lines.append(f"> 최종 판정: {verdict or result.verdict}")
    lines.append(SEP)
    return "\n".join(lines)


def check_upper(price: int, upper: int, cfg: dict) -> GuardCheck:
    if upper <= 0:
        return GuardCheck("upper", "상한가", None, "상한가 미확인")
    pct = float(cfg["upper_limit_pct"])
    ok = price < upper * pct / 100
    return GuardCheck(
        "upper", "상한가", ok, f"현재가 {price:,} / 상한가 {upper:,} (×{pct:g}% 미만)", severe=not ok
    )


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


def check_entry_from_snapshot(
    code: str,
    price: int,
    qty: int,
    *,
    source: str,
    name: str = "",
    strategy: str | None = None,
    plan: dict | None = None,
    upper: int = 0,
    daily: pd.DataFrame | None = None,
    minutes: list[dict] | None = None,
    strength: list[float] | None = None,
    book=None,
    market_code: str = "",
    markets: dict | None = None,
    now: datetime | None = None,
    fail_closed: bool = False,
    fetch_errors: dict[str, str] | None = None,
    fundamentals: dict | None = None,
    credit_info: dict | None = None,
    new_entry: bool = True,
    entry_scope: str | None = None,
    host: str = "",
) -> GuardResult:
    """브로커 중립 진입 검증 — 이미 수집한 시세 스냅샷만으로 판정 (키움 TR 미호출).

    fail_closed=True 이고 일봉·호가 조회 실패/빈 응답이면 안전 차단.
    fundamentals / credit_info 는 선택 — 미전달 시 해당 가드는 fail-open(N/A).
    """
    cfg = get_entry_guard()
    result = GuardResult(code, name or code, price, source)
    if not cfg.get("enabled", True):
        result.disabled = True
        return result
    now = now or datetime.now()
    markets = markets or {}
    errs = fetch_errors or {}
    if fail_closed and (
        price <= 0
        or "daily" in errs
        or "orderbook" in errs
        or daily is None
        or (hasattr(daily, "empty") and daily.empty)
        or book is None
    ):
        why = errs.get("daily") or errs.get("orderbook") or errs.get("price") or "시세 조회 실패"
        result.checks.append(
            GuardCheck("quote", "시세", False, f"보류(시세 조회 실패) · {why}", severe=True, hard=True)
        )
        return result

    today_codes = entries_today(now, scope=entry_scope) if new_entry else []
    amount = max(qty, 1) * price
    no_daily = daily is None or (hasattr(daily, "empty") and daily.empty)
    atr_pct = None
    if not no_daily:
        from utils.indicators import atr_pct as _atr_pct

        atr_pct = _safe(_atr_pct, daily)

    def _plan_check() -> GuardCheck:
        return check_plan(
            plan or _auto_plan(daily),
            price,
            cfg,
            atr_pct=atr_pct,
            upper=upper,
            code=code,
            name=name or code,
            auto=source == SOURCE_AUTO,
        )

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
        ("chase", "추격", None if no_daily else lambda: check_chase(daily, minutes, price, now, cfg, host=host, code=code)),
        ("plan", "계획", _plan_check),
        (
            "early",
            "장 초반",
            (lambda: check_early(today_codes, code, now, cfg))
            if new_entry
            else (lambda: GuardCheck("early", "장 초반", True, "추매 — 신규 진입 한도 제외")),
        ),
        ("reentry", "재진입", lambda: check_reentry(code, now, cfg)),
        ("upper", "상한가", lambda: check_upper(price, upper, cfg)),
        ("fundamentals", "재무/시총", lambda: check_fundamentals(fundamentals, price, cfg=cfg)),
        ("credit_ratio", "신용비율", lambda: check_credit_ratio(credit_info, cfg=cfg)),
    ]
    for key, label, fn in checks:
        if fn is None:
            hard = key != "liquidity"
            result.checks.append(GuardCheck(key, label, None, "일봉 조회 실패", hard=hard))
            continue
        try:
            chk = fn()
            result.checks.append(chk)
            if key == "plan" and getattr(chk, "rr_report", None) is not None:
                result.rr_report = chk.rr_report
        except Exception as exc:
            result.checks.append(GuardCheck(key, label, None, f"계산 오류: {exc}", hard=True))
    soften_auto_guard(result, cfg)
    return result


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
    new_entry: bool | None = None,
) -> GuardResult:
    """주문 직전 진입 필터. 어떤 오류도 밖으로 던지지 않는다 (조회 실패는 항목별 '확인 불가')."""
    from api.ka10003 import fetch_trade_strength
    from api.ka10004 import fetch_order_book
    from api.ka10080 import fetch_today_minutes
    from trading.market_analyzer import get_market_status
    from trading.stock_recommender import load_daily_frame
    from utils.stock_lookup import lookup_stock_meta

    cfg = get_entry_guard()
    if not cfg.get("enabled", True):
        result = GuardResult(code, name or code, price, source)
        result.disabled = True
        return result
    now = now or datetime.now()
    meta = _safe(lambda: lookup_stock_meta(code, host=host), default={}) or {}
    market_code = str(meta.get("market", ""))
    daily = _safe(load_daily_frame, host, code, 130)
    minutes = _safe(fetch_today_minutes, host, code)
    strength = _safe(fetch_trade_strength, host, code)
    book = _safe(fetch_order_book, host, code)
    fundamentals = None
    credit_info = None
    if cfg.get("fundamental_guard_enabled", True) or cfg.get("credit_guard_enabled", True):
        fundamentals = _safe(lambda: fetch_fundamentals_cached(host, code, cfg=cfg))
        if cfg.get("credit_guard_enabled", True):
            credit_info = _safe(lambda: fetch_credit_cached(host, code, cfg=cfg))
            # ka10013 비었으면 ka10001 crd_rt 보조
            if credit_info is None and isinstance(fundamentals, dict):
                crd = fundamentals.get("crd_rt")
                if crd is not None:
                    credit_info = {"credit_ratio": float(crd), "source": "ka10001"}
    if markets is None:
        markets = _safe(get_market_status, host, default={}) or {}
    if new_entry is None:
        held = False
        if portfolio is not None:
            try:
                pos = portfolio.position(code)
                held = pos is not None and int(getattr(pos, "qty", 0) or 0) > 0
            except Exception:
                held = False
        new_entry = not held
    result = check_entry_from_snapshot(
        code,
        price,
        qty,
        source=source,
        name=name,
        strategy=strategy,
        plan=plan,
        upper=upper,
        daily=daily,
        minutes=minutes,
        strength=strength,
        book=book,
        market_code=market_code,
        markets=markets,
        now=now,
        fail_closed=False,
        fundamentals=fundamentals if isinstance(fundamentals, dict) else None,
        credit_info=credit_info if isinstance(credit_info, dict) else None,
        new_entry=bool(new_entry),
        host=host,
    )
    if source == SOURCE_MANUAL and cfg.get("manual_score_check", True) and not result.disabled:
        try:
            score_chk = _manual_score(host, code, name or code, markets, cfg)
        except Exception as exc:
            score_chk = GuardCheck("score", "종합 점수", None, f"계산 오류: {exc}", hard=True)
        result.checks.insert(0, score_chk)
        soften_auto_guard(result, cfg)
    return result


_AUTO_FAILOPEN_KEYS = frozenset({"volume", "strength", "book", "vwap", "fundamentals", "credit_ratio"})


def _soft_tag_for_key(key: str, *, preflight: bool = False) -> str:
    """auto_buy 복합감액용 안정 태그."""
    if preflight:
        return "PREFLIGHT_DRIFT"
    k = (key or "").strip().lower()
    if k in ("plan", "rr"):
        return "NEAR_MISS_RR"
    if k in ("liquidity", "volume"):
        return "NEAR_MISS_LIQ"
    if k in ("drift", "preflight"):
        return "PREFLIGHT_DRIFT"
    return f"NEAR_MISS_{k.upper()}" if k else "NEAR_MISS"


def recover_bull_soft_scale(
    scale: float,
    *,
    regime: str | None = None,
    score: float | None = None,
    cfg: dict | None = None,
    auto_place_above: float | None = None,
) -> float:
    """강세장·고확신일 때만 soft 배율을 조금 되돌린다. 최종 배율은 1.0을 넘지 않는다."""
    cfg = cfg or {}
    try:
        base = float(scale)
    except (TypeError, ValueError):
        base = 1.0
    base = max(0.0, min(1.0, base))
    label = str(regime or "").strip().upper().replace("_", " ")
    if label not in ("BULL", "STRONG BULL"):
        return base
    try:
        sc = float(score) if score is not None else None
    except (TypeError, ValueError):
        sc = None
    if sc is None:
        return base
    try:
        floor = float(
            auto_place_above
            if auto_place_above is not None
            else cfg.get("auto_place_above", 65)
        )
    except (TypeError, ValueError):
        floor = 65.0
    if sc < floor:
        return base
    try:
        bonus = float(cfg.get("soften_bull_regime_bonus_scale", 1.15))
    except (TypeError, ValueError):
        bonus = 1.15
    bonus = max(1.0, bonus)
    return min(1.0, base * bonus)


def soften_auto_guard(
    result: GuardResult,
    cfg: dict | None = None,
    *,
    preflight: bool = False,
    regime: str | None = None,
    score: float | None = None,
) -> GuardResult:
    """자동 경로: 심각하지 않은 실패는 ½배정 통과. 심각 실패·일봉 조회 실패는 유지."""
    cfg = cfg or {}
    if result.disabled or result.source != SOURCE_AUTO or not bool(cfg.get("auto_soften", True)):
        return result
    # regime/score 는 호출 호환용. 하드 차단은 여기서 완화하지 않는다.
    _ = (regime, score)
    for chk in result.checks:
        if chk.ok is False and not chk.severe:
            chk.ok = True
            chk.soft = True
            if not chk.tag:
                chk.tag = _soft_tag_for_key(chk.key, preflight=preflight)
            if "자동완화" not in (chk.detail or ""):
                chk.detail = f"{chk.detail} · 자동완화(½)"
        elif chk.ok is None and chk.hard and chk.key in _AUTO_FAILOPEN_KEYS:
            chk.hard = False
            if "fail-open" not in (chk.detail or ""):
                chk.detail = f"{chk.detail} · fail-open"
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
        signed = (price - guard_price) / guard_price * 100.0
        asymmetric = bool(cfg.get("preflight_asymmetric_drift", True))
        try:
            max_drop = float(cfg.get("preflight_max_drop_pct", 2.0))
        except (TypeError, ValueError):
            max_drop = 2.0
        if not asymmetric:
            drift = abs(signed)
            if drift > max_drift:
                result.checks.append(
                    GuardCheck(
                        "drift",
                        "드리프트",
                        False,
                        f"가드시세 {guard_price:,}→{price:,}원 ({drift:.2f}% > {max_drift:g}%)",
                        severe=True,
                        tag="PREFLIGHT_DRIFT",
                    )
                )
            else:
                result.checks.append(
                    GuardCheck("drift", "드리프트", True, f"{drift:.2f}% ≤ {max_drift:g}%")
                )
        elif signed > max_drift:
            result.checks.append(
                GuardCheck(
                    "drift",
                    "드리프트",
                    False,
                    f"상방 추격 {guard_price:,}→{price:,}원 (+{signed:.2f}% > +{max_drift:g}%)",
                    severe=True,
                    tag="PREFLIGHT_DRIFT_UP",
                )
            )
        elif signed < -max_drop:
            drop = abs(signed)
            result.checks.append(
                GuardCheck(
                    "drift",
                    "드리프트",
                    False,
                    f"급락 방어 {guard_price:,}→{price:,}원 (-{drop:.2f}% < -{max_drop:g}%)",
                    severe=True,
                    tag="PREFLIGHT_DROP_SHARP",
                )
            )
        elif signed < -max_drift:
            drop = abs(signed)
            result.checks.append(
                GuardCheck(
                    "drift",
                    "드리프트",
                    True,
                    f"유리한 눌림 -{drop:.2f}% 허용 (한도 -{max_drop:g}%)",
                    tag="PULLBACK_INFO",
                )
            )
        else:
            result.checks.append(
                GuardCheck(
                    "drift",
                    "드리프트",
                    True,
                    f"{signed:+.2f}% (상방 {max_drift:g}% · 하방 {max_drop:g}%)",
                )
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
            runners.append(("chase", "추격", lambda: check_chase(daily, minutes, price, now, cfg, host=host, code=code)))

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
    soften_auto_guard(result, cfg, preflight=True)
    return result
