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


def cfg_for_code(code: str, cfg: dict | None = None) -> dict:
    """보유 전략 메타가 있으면 프로필 손절·익절을 덮어쓴다. 없으면 기존 설정."""
    base = dict(_cfg(cfg))
    try:
        from trading.condition_strategy import overlay_exit_cfg

        merged = overlay_exit_cfg(base, code)
        return merged if isinstance(merged, dict) else base
    except Exception:
        return base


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


def calc_risk_capped_alloc(
    base_alloc: int,
    budget: int,
    stop_pct_val: float,
    cfg: dict | None = None,
) -> tuple[int, str]:
    """1R 리스크 상한으로 매수 배정액을 캡핑. returns (capped_alloc, note).

    max_risk_won = budget × risk_per_trade_pct%
    risk_cap_alloc = max_risk_won ÷ (stop_pct_abs / 100)
    capped = min(base_alloc, max(base_alloc × min_scale, risk_cap_alloc))
    stop_pct ≤ 0 이면 exit_policy.stop_min_pct 폴백.

    계획 손절이 ATR 실효 손절(stop_max_pct)보다 깊으면 사이징에만 stop_max 로 클램프한다.
    (깊은 지지 손절을 그대로 쓰면 1R 배정이 백만원대로 붕괴하는 문제 방지)
    """
    from utils.settings import get_auto_buy_settings

    buy_cfg = {**get_auto_buy_settings(), **(cfg or {})}
    if not bool(buy_cfg.get("risk_sizing_enabled", True)):
        return int(base_alloc), ""
    base = max(0, int(base_alloc))
    bud = max(0, int(budget))
    if base <= 0 or bud <= 0:
        return base, ""

    ep = get_exit_policy()
    try:
        stop_abs = abs(float(stop_pct_val))
    except (TypeError, ValueError):
        stop_abs = 0.0
    raw_stop = stop_abs
    if stop_abs <= 0:
        try:
            stop_abs = abs(float(ep.get("stop_min_pct", 3.0)))
        except (TypeError, ValueError):
            stop_abs = 3.0
        raw_stop = stop_abs
    if stop_abs <= 0:
        return base, ""

    # 사이징용 손절폭 상한 — 계획 손절이 과하게 깊어도 실효 손절 상한 이상으로는 안 씀
    try:
        stop_max = abs(float(buy_cfg.get("risk_sizing_stop_max_pct", ep.get("stop_max_pct", 6.0))))
    except (TypeError, ValueError):
        stop_max = 6.0
    if stop_max > 0 and stop_abs > stop_max + 1e-9:
        stop_abs = stop_max

    try:
        risk_pct = max(0.0, float(buy_cfg.get("risk_per_trade_pct", 1.0)))
    except (TypeError, ValueError):
        risk_pct = 1.0
    try:
        min_scale = float(buy_cfg.get("risk_sizing_min_scale", 0.3))
    except (TypeError, ValueError):
        min_scale = 0.3
    min_scale = _clamp(min_scale, 0.0, 1.0)

    max_risk_won = bud * (risk_pct / 100.0)
    risk_cap_alloc = int(max_risk_won / (stop_abs / 100.0))
    min_alloc = int(base * min_scale)
    capped = min(base, max(min_alloc, risk_cap_alloc))
    if capped < base:
        if raw_stop > stop_abs + 1e-9:
            stop_txt = f"손절폭 {raw_stop:.1f}%→사이징 {stop_abs:.1f}%"
        else:
            stop_txt = f"손절폭 {stop_abs:.1f}%"
        note = f"1R리스크캡 {base:,}→{capped:,}원 ({stop_txt})"
        return capped, note
    return base, ""


def resolve_entry_stop_pct(
    *,
    price: int,
    stop: int,
    atr_pct_val: float | None = None,
    cfg: dict | None = None,
) -> float:
    """실측 손절폭% 우선, 없으면 ATR 기반 stop_pct, 둘 다 없으면 0(폴백은 calc 측)."""
    if price > 0 and 0 < stop < price:
        return abs((stop / price - 1.0) * 100.0)
    if atr_pct_val is not None and float(atr_pct_val) > 0:
        return float(stop_pct(float(atr_pct_val), cfg))
    return 0.0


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
    """본절(+breakeven_pct) 세후 최소 매도가 — trade_costs 연동, 하위 호환 유지."""
    c = _cfg(cfg)
    try:
        extra = float(c.get("breakeven_pct", 0.3))
    except (TypeError, ValueError):
        extra = 0.3
    try:
        from utils.trade_costs import breakeven_sell_price

        return breakeven_sell_price(int(entry), extra_pct=extra, cfg=None)
    except Exception:
        return _price_up(entry * (1 + extra / 100))


def effective_trail_floor(
    high_water: float,
    avg_price: float,
    atr_pct: float,
    drawdown_pct: float,
    cfg: dict | None = None,
) -> float:
    """트레일 하한가 — 고점×(1−drawdown%) 와 (옵션) 본절선 중 높은 값.

    atr_pct 는 API 호환·호출측 컨텍스트용(하한 산출에는 drawdown_pct 사용).
    enforce_breakeven 은 trailing_stop 설정(기본 True). cfg 에 키가 있으면 우선.
    """
    del atr_pct  # 호출 시그니처 유지
    try:
        hw = float(high_water or 0)
    except (TypeError, ValueError):
        hw = 0.0
    try:
        avg = float(avg_price or 0)
    except (TypeError, ValueError):
        avg = 0.0
    try:
        dd = float(drawdown_pct)
    except (TypeError, ValueError):
        dd = 0.0
    trail_price = hw * (1.0 - dd / 100.0) if hw > 0 else 0.0

    enforce = True
    if isinstance(cfg, dict) and "enforce_breakeven" in cfg:
        enforce = bool(cfg.get("enforce_breakeven"))
    else:
        try:
            from utils.settings import get_trailing_stop_settings

            enforce = bool(get_trailing_stop_settings().get("enforce_breakeven", True))
        except Exception:
            enforce = True

    if not enforce or avg <= 0:
        return trail_price
    ep_cfg = cfg
    if isinstance(cfg, dict) and "breakeven_pct" not in cfg and "stop_min_pct" not in cfg:
        # trailing_stop 설정만 넘어온 경우 exit_policy 기본으로 breakeven 계산
        ep_cfg = None
    be_price = float(breakeven(int(round(avg)), ep_cfg))
    return max(trail_price, be_price)


def pre_tp1_protect_stop(
    entry_price: int,
    orig_stop: int,
    high_water: int,
    tp1_price: int,
    cfg: dict | None = None,
) -> int | None:
    """TP1 직전(기본 목표폭 80%) 도달 시 원 손절폭을 scale(기본 0.5)로 축소한 상향 손절가.

    조건 미충족·비활성이면 None. 반환가는 진입가 미만(1틱)으로 상한을 둔다.
    """
    c = _cfg(cfg)
    if not bool(c.get("pre_tp1_protect_enabled", True)):
        return None
    entry = int(entry_price or 0)
    stop0 = int(orig_stop or 0)
    hw = int(high_water or 0)
    tp1 = int(tp1_price or 0)
    if entry <= 0 or stop0 <= 0 or hw <= 0 or tp1 <= entry or stop0 >= entry:
        return None
    span = tp1 - entry
    if span <= 0:
        return None
    progress = (hw - entry) / span
    try:
        trigger = max(0.0, min(1.0, float(c.get("pre_tp1_trigger_ratio", 0.8))))
    except (TypeError, ValueError):
        trigger = 0.8
    if progress + 1e-12 < trigger:
        return None
    try:
        scale = max(0.0, min(1.0, float(c.get("pre_tp1_stop_scale", 0.5))))
    except (TypeError, ValueError):
        scale = 0.5
    risk = entry - stop0
    raw = entry - risk * scale
    new_stop = align_krx_price(int(raw))
    cap = entry - krx_tick_size(entry)
    if cap < 1:
        cap = 1
    new_stop = min(new_stop, cap)
    if new_stop <= stop0:
        return None
    return max(1, new_stop)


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


def recover_hysteresis_pct(cfg: dict | None = None) -> float:
    try:
        return max(0.0, float(_cfg(cfg).get("recover_hysteresis_pct", 0.4)))
    except (TypeError, ValueError):
        return 0.4


def recover_grace_sec(cfg: dict | None = None) -> float:
    try:
        return max(0.0, float(_cfg(cfg).get("recover_grace_sec", 8)))
    except (TypeError, ValueError):
        return 8.0


def step_breach_timer(
    *,
    price: float,
    floor_price: float,
    now: float,
    breach_at: float,
    recover_at: float,
    confirm_sec: float,
    hysteresis_pct: float = 0.4,
    recover_grace_sec: float = 8.0,
    in_open_guard: bool = False,
    hysteresis_holds: int = 0,
) -> tuple[bool, float, float, int]:
    """이탈 확인 타이머. (triggered, next_breach_at, next_recover_at, next_hysteresis_holds).

    약한 반등(하한 바로 위, 회복폭·유지시간 미달)은 타이머를 지우지 않는다.
    hysteresis_pct=0 이고 recover_grace_sec=0 이면 하한 위로만 올라와도 즉시 리셋한다.
    """
    try:
        price_f = float(price)
        floor_f = float(floor_price)
        now_f = float(now)
        breach_f = float(breach_at or 0.0)
        recover_f = float(recover_at or 0.0)
        confirm_f = float(confirm_sec or 0.0)
        hyst = max(0.0, float(hysteresis_pct))
        grace = max(0.0, float(recover_grace_sec))
        holds = max(0, int(hysteresis_holds or 0))
    except (TypeError, ValueError):
        return False, 0.0, 0.0, 0

    if in_open_guard:
        return False, 0.0, 0.0, 0
    if (
        not math.isfinite(price_f)
        or not math.isfinite(floor_f)
        or price_f <= 0
        or floor_f <= 0
    ):
        return False, 0.0, 0.0, 0

    if price_f <= floor_f:
        next_breach = breach_f if breach_f > 0 else now_f
        elapsed = now_f - next_breach
        triggered = confirm_f <= 0 or elapsed >= confirm_f
        return triggered, next_breach, 0.0, holds

    if breach_f <= 0:
        return False, 0.0, 0.0, 0

    if hyst <= 0 and grace <= 0:
        return False, 0.0, 0.0, 0

    recover_price = floor_f * (1.0 + hyst / 100.0)
    if price_f >= recover_price:
        return False, 0.0, 0.0, 0

    next_recover = recover_f if recover_f > 0 else now_f
    if grace > 0 and (now_f - next_recover) >= grace:
        return False, 0.0, 0.0, 0
    return False, breach_f, next_recover, holds + 1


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
