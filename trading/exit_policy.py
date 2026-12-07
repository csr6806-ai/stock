"""ATR 기반 청산 정책 — auto_stop(전 보유 종목 감시)·trailing_stop(trst)·auto_sell 공용 가격 계산.

ATR% = ATR(14) ÷ 종가 × 100 (하루 평균 변동폭 비율). 기준값은 settings exit_policy 로 조정한다.
  초기 손절  = max(추천 계획 손절가, 평단 × (1 − clamp(ATR% × 1.5, 3%, 6%)))   호가 내림
  하한선     = 평단 × (1 − hard_floor_pct 8%)  — 최후 손절선. 갭 하락 등으로 닿으면 확인 없이 즉시 시장가 매도
  1차 익절   = 평단 × (1 + max(ATR% × 1.5, 3%))  → 1/3 매도, 손절을 본전(평단 +0.3%)으로 상향
  2차 익절   = 평단 × (1 + final_take_pct 20%) — 최종 익절선
               final_take_mode=partial_trail(기본): 1/3 매도 후 잔량 트레일링
               final_take_mode=full: auto_stop 이 잔량 전량 시장가 (auto sell hard_take 전량과 정합)
               (final_take_pct 가 0 이면 예전처럼 추천 목표가, 없거나 1차 이하면 평단 + ATR × 3)
  auto sell 도 같은 하한선(수익률 ≤ −8% 절대 손절)·최종 익절선(수익률 ≥ +20% 전량 익절)을 쓴다 (final_levels_pct).
  트레일링   = 고점 × (1 − clamp(k × ATR%, 2%, 6%)), 고점 수익 10% 미만 k=1.2 · 10~20% k=1.0 · 20%↑ k=0.8
  확인       = 손절·트레일링은 confirm_sec(60초) 연속 이탈일 때만 (1분봉 종가 근사, 휩쏘 방지)
  장 초반    = open_guard_until(09:10) 전에는 하한선만 즉시 집행, 일반 손절·트레일링은 유예
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime

import numpy as np

from utils.krx_tick import align_krx_price, align_krx_price_up, krx_tick_size
from utils.settings import get_exit_policy

DEFAULT_ATR_PCT = 3.0  # ATR 조회 실패 시 가정
_ATR_TTL_SEC = 1800
_atr_cache: dict[str, tuple[float, float | None]] = {}
_atr_lock = threading.Lock()


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _cfg(cfg: dict | None) -> dict:
    return cfg if cfg is not None else get_exit_policy()


@dataclass
class ExitPlan:
    entry: int
    stop: int
    hard_floor: int
    tp1: int
    tp2: int
    atr_pct: float
    stop_pct: float  # 손절폭 (%)
    atr_known: bool = True

    @property
    def stop_ticks(self) -> int:
        return max(0, (self.entry - self.stop) // krx_tick_size(self.entry))

    @property
    def summary(self) -> str:
        atr = f"ATR {self.atr_pct:.1f}%" if self.atr_known else f"ATR 미확인 {DEFAULT_ATR_PCT:g}% 가정"
        return (
            f"손절 {self.stop:,}원({(self.stop / self.entry - 1) * 100:+.1f}%·{self.stop_ticks}틱) · "
            f"1차 익절 {self.tp1:,}원({(self.tp1 / self.entry - 1) * 100:+.1f}%) · "
            f"2차 익절 {self.tp2:,}원({(self.tp2 / self.entry - 1) * 100:+.1f}%) · "
            f"하한 {self.hard_floor:,}원 · {atr}"
        )


def atr_pct_of(daily) -> float | None:
    from utils.indicators import atr_pct

    return atr_pct(daily)


def load_atr_pct(host: str, code: str) -> float | None:
    """종목 ATR%(30분 캐시). 조회 실패는 None (호출 측은 DEFAULT_ATR_PCT 가정)."""
    now = time.monotonic()
    with _atr_lock:
        hit = _atr_cache.get(code)
        if hit and now - hit[0] < _ATR_TTL_SEC:
            return hit[1]
    value = None
    try:
        from trading.stock_recommender import load_daily_frame

        value = atr_pct_of(load_daily_frame(host, code, 40))
    except Exception as exc:
        print(f"[exit_policy] {code} ATR 조회 실패: {exc}", flush=True)
    with _atr_lock:
        _atr_cache[code] = (now, value)
    return value


def stop_pct(atr_pct: float, cfg: dict | None = None) -> float:
    c = _cfg(cfg)
    return _clamp(float(c["stop_atr_mult"]) * atr_pct, float(c["stop_min_pct"]), float(c["stop_max_pct"]))


def tp1_pct(atr_pct: float, cfg: dict | None = None) -> float:
    c = _cfg(cfg)
    return max(float(c["tp1_atr_mult"]) * atr_pct, float(c["tp1_min_pct"]))


def final_levels_pct(cfg: dict | None = None) -> tuple[float, float]:
    """(최후 손절 하한 %, 최종 익절 %) — 예: (8.0, 20.0). 최종 익절 0 이면 꺼짐."""
    c = _cfg(cfg)
    return float(c["hard_floor_pct"]), float(c.get("final_take_pct") or 0)


def hard_floor_price(entry: int, stop: int, cfg: dict | None = None) -> int:
    """평단 × (1 − 하한 %). 손절가 이상이면 손절가 한 호가 아래."""
    floor_pct, _ = final_levels_pct(cfg)
    floor = align_krx_price(int(entry * (1 - floor_pct / 100)))
    return align_krx_price(stop - krx_tick_size(stop)) if floor >= stop else floor


def final_take_price(entry: int, tp1: int, cfg: dict | None = None) -> int:
    """평단 × (1 + 최종 익절 %). 꺼져 있으면 0. 1차 익절가 이하면 1차 + 한 호가."""
    _, take_pct = final_levels_pct(cfg)
    if take_pct <= 0:
        return 0
    tp2 = _price_up(entry * (1 + take_pct / 100))
    return tp2 if tp2 > tp1 else tp1 + krx_tick_size(tp1)


def build_plan(
    entry: int, atr_pct: float | None, *, plan_stop: int = 0, plan_target: int = 0, cfg: dict | None = None
) -> ExitPlan:
    c = _cfg(cfg)
    known = bool(atr_pct and atr_pct > 0)
    ap = float(atr_pct) if known else DEFAULT_ATR_PCT
    dist = stop_pct(ap, c)
    stop = align_krx_price(int(entry * (1 - dist / 100)))
    if 0 < plan_stop < entry:
        stop = max(stop, align_krx_price(int(plan_stop)))
    hard_floor = hard_floor_price(entry, stop, c)
    tp1 = _price_up(entry * (1 + tp1_pct(ap, c) / 100))
    tp2 = final_take_price(entry, tp1, c)
    if not tp2:
        tp2 = int(plan_target) if plan_target and plan_target > tp1 else 0
    if not tp2:
        tp2 = _price_up(entry * (1 + float(c["tp2_atr_mult"]) * ap / 100))
    if tp2 <= tp1:
        tp2 = tp1 + krx_tick_size(tp1)
    return ExitPlan(entry, stop, hard_floor, tp1, tp2, ap, (stop / entry - 1) * 100, known)


def check_exit_plan_rr(
    plan: ExitPlan | None = None,
    *,
    entry: int = 0,
    stop: int = 0,
    target: int = 0,
    min_rr: float | None = None,
    cfg: dict | None = None,
) -> tuple[bool, float, str]:
    """실제 청산 계획(stop·tp2) 기준 R:R이 entry_guard.min_rr 미만이면 경고.

    returns (ok, rr, message). ok=False 면 청산 계획이 진입 가드 손익비를 훼손.
    """
    from trading.entry_guard import net_rr
    from utils.settings import get_entry_guard

    eg = get_entry_guard()
    try:
        need = float(min_rr if min_rr is not None else eg.get("min_rr", 2.0))
    except (TypeError, ValueError):
        need = 2.0
    try:
        cost = float(eg.get("rr_cost_buffer_pct", 0.3))
    except (TypeError, ValueError):
        cost = 0.3
    if plan is not None:
        entry, stop, target = int(plan.entry), int(plan.stop), int(plan.tp2)
    entry, stop, target = int(entry), int(stop), int(target)
    if entry <= 0 or stop <= 0 or target <= 0 or entry <= stop:
        return False, 0.0, "청산 계획 가격 부족"
    rr = net_rr(entry, stop, target, cost_buffer_pct=cost)
    if rr + 1e-9 >= need:
        return True, rr, f"청산계획 실질RR {rr:.2f} ≥ {need:g}"
    return False, rr, f"청산계획 실질RR {rr:.2f} < {need:g} — 진입 가드 손익비 훼손 경고"


def _price_up(value: float) -> int:
    return align_krx_price_up(math.ceil(round(value, 4)))


def breakeven(entry: int, cfg: dict | None = None) -> int:
    c = _cfg(cfg)
    return _price_up(entry * (1 + float(c["breakeven_pct"]) / 100))


def trail_gap_pct(peak_profit_pct: float, atr_pct: float, cfg: dict | None = None) -> float:
    """고점 대비 허용 하락폭(%) — 고점 수익이 클수록 k 를 줄여 타이트하게."""
    c = _cfg(cfg)
    ks = [float(k) for k in c["trail_k"]]
    tiers = [float(t) for t in c["trail_tiers_pct"]]
    k = ks[0]
    for tier, tier_k in zip(tiers, ks[1:]):
        if peak_profit_pct >= tier:
            k = tier_k
    return _clamp(k * (atr_pct or DEFAULT_ATR_PCT), float(c["trail_min_pct"]), float(c["trail_max_pct"]))


def trail_stop(high: int, entry: int, atr_pct: float, cfg: dict | None = None) -> int:
    peak = (high / entry - 1) * 100 if entry else 0.0
    return align_krx_price(int(high * (1 - trail_gap_pct(peak, atr_pct, cfg) / 100)))


def _hhmm(text: str) -> tuple[int, int]:
    h, m = str(text).split(":")
    return int(h), int(m)


def in_open_guard(now: datetime | None = None, cfg: dict | None = None) -> bool:
    """장 시작 직후(09:10 전) — 하한선 외 손절·트레일링 유예."""
    now = now or datetime.now()
    h, m = _hhmm(_cfg(cfg).get("open_guard_until", "09:10"))
    return (now.hour, now.minute) < (h, m)


def sell_on_news_should_defer(
    return_pct: float | None,
    *,
    now: datetime | None = None,
    cfg: dict | None = None,
    event_cfg: dict | None = None,
) -> bool:
    """셀온(재료 소멸) 분할 청산 — open_guard 중·하한(hard_floor) 미이탈이면 유예.

    True = 이번 틱에서는 event_exit 시드하지 않음. hard_floor_pct 이하 손실이면 유예 해제.
    """
    from utils.settings import get_event_driven

    ecfg = event_cfg if event_cfg is not None else get_event_driven()
    if not bool(ecfg.get("exit_respect_open_guard", True)):
        return False
    if not in_open_guard(now, cfg):
        return False
    floor_pct, _ = final_levels_pct(cfg)
    if return_pct is None:
        return True
    return float(return_pct) > -float(floor_pct)


def event_exit_thirds(event_cfg: dict | None = None) -> int:
    """settings event_driven.exit_thirds (1~3)."""
    from utils.settings import get_event_driven

    cfg = event_cfg if event_cfg is not None else get_event_driven()
    try:
        return max(1, min(3, int(cfg.get("exit_thirds", 1))))
    except (TypeError, ValueError):
        return 1


def confirm_sec(cfg: dict | None = None) -> float:
    return float(_cfg(cfg).get("confirm_sec", 60))


def tp_confirm_sec(cfg: dict | None = None) -> float:
    """A12: 익절선(tp1/tp2) 터치 유지 확인 초. 0이면 즉시."""
    try:
        return max(0.0, float(_cfg(cfg).get("tp_confirm_sec", 15)))
    except (TypeError, ValueError):
        return 15.0


# ---------------------------------------------------------------------------
# 보유 기간 (시간 손절용)
# ---------------------------------------------------------------------------


def holding_since(name: str) -> str | None:
    """체결 CSV(logs/YYYYMMDD_*.csv)를 최신부터 거슬러 이번 보유가 시작된 매수일(YYYYMMDD). 모르면 None.
    보유 0주에서 매수가 들어온 행(남은 수량 == 체결 수량)이 시작점, 그보다 최근의 전량 매도 행을 만나면 중단."""
    import csv

    from utils.trade_log_paths import log_dir

    if not name:
        return None
    files = sorted(
        (p for p in log_dir().glob("*.csv") if p.stem[:8].isdigit()), key=lambda p: p.stem[:8], reverse=True
    )
    for path in files:
        try:
            with path.open(encoding="utf-8-sig") as f:
                rows = [r for r in csv.reader(f) if r and not r[0].startswith("#")]
        except OSError:
            continue
        for r in reversed(rows[1:]):
            if len(r) < 7 or r[1].strip() != name:
                continue
            try:
                qty, left = int(r[4]), int(r[6])
            except ValueError:
                continue
            if r[2].strip() == "매도" and left == 0:
                return None
            if r[2].strip() == "매수" and left == qty:
                return path.stem[:8]
    return None


def business_days_since(day: str, today: datetime | None = None) -> int:
    today = today or datetime.now()
    start = np.datetime64(f"{day[:4]}-{day[4:6]}-{day[6:8]}")
    return int(np.busday_count(start, np.datetime64(today.strftime("%Y-%m-%d"))))


def holding_days(name: str) -> int | None:
    day = holding_since(name)
    return business_days_since(day) if day else None
