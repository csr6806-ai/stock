"""매수 후 time 설정에 따른 미체결 취소 / 호가 상향 재주문.

mode=market 추격 시 최초 주문가(anchor) 대비 max_chase_pct·호가 스프레드 가드로
급등 시장가 전환·슬리피지를 차단한다.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from utils.account import get_api_account_number
from telegram.tel_send import send_message
from utils.krx_tick import align_krx_price, krx_tick_size
from utils.settings import get_buy_followup_guards, get_buy_time_settings

_OUTCOME_PATH = Path(__file__).resolve().parent.parent / "logs" / "review" / "buy_followup_outcomes.jsonl"
_tracked_lock = threading.Lock()
_tracked_ord: set[str] = set()
_outcomes_lock = threading.Lock()
# 종목별 마지막 유효 호가·VWAP. VI 상태는 캐시하지 않는다.
_LAST_MARKET_SNAPSHOT: dict[str, tuple[float, dict]] = {}
_snapshot_lock = threading.Lock()
_SNAPSHOT_RETRY_BACKOFF_SEC = 0.2


@dataclass
class BuyFollowupJob:
    host: str
    stk_cd: str
    stk_nm: str
    ord_no: str
    ord_qty: int
    ord_uv: int | None
    qty_before: int
    oso_keys_before: frozenset[str]
    strategy: str = "telegram"
    # 상향 정정 재검증용 주문 컨텍스트 (auto_buy 등록 시 전달)
    orig_order_price: int = 0
    signal_ts: float = 0.0
    target_price: int = 0
    stop_price: int = 0
    entry_score: float = 0.0
    plan_ref_price: int = 0


@dataclass
class ChaseGuardResult:
    ok: bool
    reason: str = ""
    allow_market: bool = True
    spread_ticks: int | None = None
    drift_pct: float | None = None
    cur: int = 0


@dataclass
class FollowupEvalResult:
    action: str  # AMEND_PRICE | CANCEL_* | HOLD_*
    detail: str = ""
    chase_pct: float | None = None
    effective_rr: float | None = None
    age_sec: float = 0.0
    spread_ticks: float | None = None
    vwap_prem_pct: float | None = None


@dataclass
class FollowupSessionStats:
    tracked: int = 0
    amended: int = 0
    cancelled_stale: int = 0
    cancelled_rr: int = 0
    cancelled_vwap: int = 0
    cancelled_safety: int = 0
    held_spread: int = 0
    held_chase: int = 0
    held_data: int = 0
    chase_pct_sum: float = 0.0
    rr_sum: float = 0.0
    rr_n: int = 0
    saved_slippage_krw: float = 0.0
    snapshot_retries: int = 0
    cache_fallbacks: int = 0
    cache_fallback_age_sec: float = 0.0
    vwap_skips: int = 0
    adaptive_n: int = 0
    adaptive_score: float = 0.0
    adaptive_chase_from: float = 0.0
    adaptive_chase_to: float = 0.0
    adaptive_vwap_from: float = 0.0
    adaptive_vwap_to: float = 0.0
    pullback_allowed_count: int = 0
    bear_tightened_count: int = 0
    panic_market_blocked_count: int = 0
    drift_pct_sum: float = 0.0
    drift_n: int = 0
    pullback_filled: int = 0

    def note_amend(self, chase_pct: float | None, rr: float | None) -> None:
        self.amended += 1
        if chase_pct is not None:
            self.chase_pct_sum += chase_pct
        if rr is not None:
            self.rr_sum += rr
            self.rr_n += 1

    def note_action(self, action: str, *, blocked_notional: float = 0.0) -> None:
        if action == "CANCEL_STALE":
            self.cancelled_stale += 1
        elif action == "CANCEL_LOW_RR":
            self.cancelled_rr += 1
        elif action == "CANCEL_VWAP":
            self.cancelled_vwap += 1
        elif action == "CANCEL_SAFETY":
            self.cancelled_safety += 1
        elif action == "HOLD_SPREAD":
            self.held_spread += 1
        elif action == "HOLD_MAX_CHASE":
            self.held_chase += 1
        elif action == "HOLD_DATA_MISSING":
            self.held_data += 1
        if action.startswith("CANCEL_") and blocked_notional > 0:
            self.saved_slippage_krw += blocked_notional


_session_stats = FollowupSessionStats()
_stats_lock = threading.Lock()


def reset_followup_session_stats() -> FollowupSessionStats:
    global _session_stats
    with _stats_lock:
        _session_stats = FollowupSessionStats()
        return _session_stats


def get_followup_session_stats() -> FollowupSessionStats:
    with _stats_lock:
        return _session_stats


def _cfg_float(cfg: dict, key: str, default: float) -> float:
    try:
        raw = cfg.get(key, default)
        if raw is None:
            return float(default)
        return float(raw)
    except (TypeError, ValueError):
        return float(default)


def _is_bull_regime(regime: str | None) -> bool:
    label = str(regime or "").strip().upper().replace("_", " ")
    return label in ("BULL", "STRONG BULL")


def _job_entry_score(job) -> float | None:
    if job is None:
        return None
    raw = job.get("entry_score") if isinstance(job, dict) else getattr(job, "entry_score", None)
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


class _FollowupLimits(tuple):
    """(chase, vwap, rr) 하위 호환 + 국면별 스프레드·시장가 허용."""

    max_spread_ticks: int
    allow_market_fallback: bool
    market_state: str

    def __new__(
        cls,
        chase: float,
        vwap: float,
        rr: float,
        *,
        max_spread_ticks: int,
        allow_market_fallback: bool,
        market_state: str,
    ):
        obj = super().__new__(cls, (float(chase), float(vwap), float(rr)))
        obj.max_spread_ticks = int(max_spread_ticks)
        obj.allow_market_fallback = bool(allow_market_fallback)
        obj.market_state = str(market_state or "SIDEWAYS")
        return obj


def _regime_bucket(regime: str | None) -> str:
    state = str(regime or "").strip().upper().replace("_", " ")
    if not state or state in ("NEUTRAL", "SIDEWAYS", "FLAT"):
        return "SIDEWAYS"
    if state in ("BULL", "STRONG BULL"):
        return "BULL"
    if state == "PANIC":
        return "PANIC"
    if state == "BEAR":
        return "BEAR"
    return "SIDEWAYS"


def signed_drift_pct(price: float, anchor: float) -> float:
    try:
        px = float(price)
        base = float(anchor)
    except (TypeError, ValueError):
        return 0.0
    if base <= 0:
        return 0.0
    return round((px - base) / base * 100.0, 3)


def drift_dir(signed: float) -> str:
    try:
        value = float(signed)
    except (TypeError, ValueError):
        return "flat"
    if value > 0.05:
        return "up"
    if value < -0.05:
        return "down"
    return "flat"


def _effective_followup_limits(
    job,
    cfg: dict | None,
    *,
    regime: str | None = None,
) -> _FollowupLimits:
    """추격·VWAP·R:R. BULL·고확신은 완화, BEAR·PANIC은 대칭으로 조인다."""
    cfg = cfg or {}
    base_chase = _cfg_float(
        cfg, "followup_max_chase_pct", _cfg_float(cfg, "max_chase_pct", 1.2)
    )
    base_vwap = _cfg_float(cfg, "followup_vwap_max_premium_pct", 2.5)
    base_rr = _cfg_float(cfg, "followup_min_rr", 1.3)
    try:
        base_spread = int(cfg.get("followup_max_spread_ticks", cfg.get("max_spread_ticks", 3)) or 3)
    except (TypeError, ValueError):
        base_spread = 3
    allow_market = bool(cfg.get("allow_market_fallback", True))
    bucket = _regime_bucket(regime)
    score = _job_entry_score(job)
    high = _cfg_float(cfg, "followup_high_score_min", 75.0)
    chase, vwap, rr = base_chase, base_vwap, base_rr
    spread = base_spread
    if bucket == "BULL" and score is not None and score >= high:
        bonus = _cfg_float(cfg, "followup_bull_chase_bonus_pct", 0.4)
        hard = _cfg_float(cfg, "followup_max_chase_hard_cap_pct", 2.0)
        vwap_bonus = _cfg_float(cfg, "followup_bull_vwap_bonus_pct", 0.5)
        widened = base_chase + bonus
        chase = min(hard, widened) if hard > 0 else widened
        vwap = base_vwap + vwap_bonus
    elif bucket in ("BEAR", "PANIC"):
        floor = _cfg_float(cfg, "followup_chase_min_floor_pct", 0.5)
        delta = _cfg_float(cfg, "followup_bear_chase_delta_pct", -0.4)
        vwap_delta = _cfg_float(cfg, "followup_bear_vwap_delta_pct", -0.5)
        rr_bonus = _cfg_float(cfg, "followup_bear_min_rr_bonus", 0.3)
        try:
            bear_spread = int(cfg.get("followup_bear_max_spread_ticks", 2) or 2)
        except (TypeError, ValueError):
            bear_spread = 2
        chase = max(floor, base_chase + delta)
        vwap = max(1.0, base_vwap + vwap_delta)
        rr = base_rr + rr_bonus
        spread = min(base_spread, bear_spread) if base_spread > 0 else bear_spread
        if bucket == "PANIC":
            chase = min(base_chase, floor)
            if bool(cfg.get("followup_panic_block_market", True)):
                allow_market = False
    return _FollowupLimits(
        chase,
        vwap,
        rr,
        max_spread_ticks=spread,
        allow_market_fallback=allow_market,
        market_state=bucket,
    )


def _followup_regime(host: str, stk_cd: str) -> str | None:
    """종목 소속 시장 국면. Strong Bull 은 BULL 로 맞춘다."""
    try:
        from trading.market_analyzer import get_market_status
        from utils.stock_lookup import lookup_stock_meta

        meta = lookup_stock_meta(stk_cd, host=host) or {}
        market = str(meta.get("market") or meta.get("mrkt_tp") or "").strip()
        status = get_market_status(host) or {}
        picked = status.get(market) if market else None
        if picked is None and len(status) == 1:
            picked = next(iter(status.values()))
        state = str(getattr(picked, "state", "") or "")
        if _is_bull_regime(state):
            return "BULL"
        return state or None
    except Exception:
        return None


def evaluate_followup_action(
    *,
    orig_order_price: float,
    proposed_price: float,
    signal_ts: float,
    now_ts: float,
    stop_price: float = 0,
    target_price: float = 0,
    vwap_price: float | None = None,
    best_bid: float | None = None,
    best_ask: float | None = None,
    tick_size: float = 0,
    vi_hard_blocked: bool | None = None,
    cfg: dict | None = None,
    entry_score: float | None = None,
    regime: str | None = None,
) -> FollowupEvalResult:
    """상향 정정 직전 순수 판정 (테스트·실전 공용)."""
    from trading.entry_guard import analyze_rr_levels, net_rr
    from utils.trade_costs import roundtrip_cost_pct

    cfg = cfg or get_buy_followup_guards()
    if not bool(cfg.get("enabled", True)):
        return FollowupEvalResult("AMEND_PRICE", "followup disabled")

    fail_closed = bool(cfg.get("followup_fail_closed", True))
    try:
        max_age = float(cfg.get("followup_max_age_sec", 300))
    except (TypeError, ValueError):
        max_age = 300.0
    job_view = {"entry_score": entry_score}
    limits = _effective_followup_limits(job_view, cfg, regime=regime)
    max_chase, max_vwap, min_rr = limits
    max_spread = float(limits.max_spread_ticks)
    if limits.market_state in ("BEAR", "PANIC"):
        with _stats_lock:
            _session_stats.bear_tightened_count += 1
            if limits.market_state == "PANIC" and not limits.allow_market_fallback:
                _session_stats.panic_market_blocked_count += 1
    rest_on_chase = bool(cfg.get("followup_rest_on_max_chase", True))
    vwap_optional = bool(cfg.get("followup_vwap_optional_on_miss", True))
    if (
        entry_score is not None
        and float(entry_score) >= _cfg_float(cfg, "followup_high_score_min", 75.0)
        and _is_bull_regime(regime)
    ):
        with _stats_lock:
            _session_stats.adaptive_n += 1
            _session_stats.adaptive_score = float(entry_score)
            _session_stats.adaptive_chase_from = _cfg_float(
                cfg, "followup_max_chase_pct", _cfg_float(cfg, "max_chase_pct", 1.2)
            )
            _session_stats.adaptive_chase_to = max_chase
            _session_stats.adaptive_vwap_from = _cfg_float(cfg, "followup_vwap_max_premium_pct", 2.5)
            _session_stats.adaptive_vwap_to = max_vwap

    orig = float(orig_order_price or 0)
    prop = float(proposed_price or 0)
    tick = float(tick_size or 0)
    age_sec = max(0.0, float(now_ts) - float(signal_ts or now_ts))

    if orig <= 0 or prop <= 0 or tick <= 0:
        print(
            f"[time] followup data missing orig={orig} prop={prop} tick={tick}",
            flush=True,
        )
        if fail_closed:
            return FollowupEvalResult("HOLD_DATA_MISSING", "orig/proposed/tick 무효", age_sec=age_sec)
        return FollowupEvalResult("AMEND_PRICE", "data missing · fail-open", age_sec=age_sec)

    # 1) 신호 노후화
    if max_age > 0 and age_sec > max_age:
        return FollowupEvalResult(
            "CANCEL_STALE",
            f"신호 노후화 {age_sec:.0f}s > {max_age:g}s",
            age_sec=age_sec,
        )

    # 2) VI / safety
    if bool(cfg.get("followup_check_vi", True)):
        if vi_hard_blocked is True:
            return FollowupEvalResult("CANCEL_SAFETY", "VI/안전 가드 hard 차단", age_sec=age_sec)
        if vi_hard_blocked is None and fail_closed:
            return FollowupEvalResult(
                "HOLD_DATA_MISSING",
                "VI 조회 불가 · fail-closed",
                age_sec=age_sec,
            )

    # 3) 추격폭
    chase_pct = (prop - orig) / orig * 100.0
    if chase_pct > max_chase:
        # 전체 max_age 초과는 위에서 CANCEL_STALE. 지정가 대기 유지 시 0.8x 조기취소 안 함.
        if (not rest_on_chase) and max_age > 0 and age_sec > max_age * 0.8:
            return FollowupEvalResult(
                "CANCEL_STALE",
                f"추격상한+노후 근접 chase={chase_pct:+.2f}% age={age_sec:.0f}s",
                chase_pct=chase_pct,
                age_sec=age_sec,
            )
        return FollowupEvalResult(
            "HOLD_MAX_CHASE",
            f"추격 상한 초과 {chase_pct:+.2f}% > +{max_chase:g}%",
            chase_pct=chase_pct,
            age_sec=age_sec,
        )

    # 4) 스프레드 · VWAP
    bid = float(best_bid) if best_bid is not None else 0.0
    ask = float(best_ask) if best_ask is not None else 0.0
    spread_ticks = None
    quote_ok = bid > 0 and ask >= bid and tick > 0
    if quote_ok:
        spread_ticks = (ask - bid) / tick
        if max_spread > 0 and spread_ticks > max_spread:
            return FollowupEvalResult(
                "HOLD_SPREAD",
                f"스프레드 {spread_ticks:.1f}틱 > {max_spread:g}틱",
                chase_pct=chase_pct,
                age_sec=age_sec,
                spread_ticks=spread_ticks,
            )
    elif fail_closed:
        return FollowupEvalResult(
            "HOLD_DATA_MISSING",
            "호가 조회 불가 · fail-closed",
            chase_pct=chase_pct,
            age_sec=age_sec,
        )

    vwap_prem = None
    vwap = float(vwap_price) if vwap_price is not None else 0.0
    if vwap > 0:
        vwap_prem = (prop - vwap) / vwap * 100.0
        if vwap_prem > max_vwap:
            return FollowupEvalResult(
                "CANCEL_VWAP",
                f"VWAP 프리미엄 {vwap_prem:+.2f}% > +{max_vwap:g}%",
                chase_pct=chase_pct,
                age_sec=age_sec,
                spread_ticks=spread_ticks,
                vwap_prem_pct=vwap_prem,
            )
    elif vwap_optional and quote_ok and ((not bool(cfg.get("followup_check_vi", True))) or vi_hard_blocked is not None):
        print(
            f"[WARN] followup VWAP 일시 누락 — VWAP 검사만 생략 "
            f"(호가·VI 유효, chase={chase_pct:+.2f}%)",
            flush=True,
        )
        with _stats_lock:
            _session_stats.vwap_skips += 1
    elif fail_closed:
        return FollowupEvalResult(
            "HOLD_DATA_MISSING",
            "VWAP 조회 불가 · fail-closed",
            chase_pct=chase_pct,
            age_sec=age_sec,
            spread_ticks=spread_ticks,
        )

    # 5) R:R at proposed price (entry_guard.analyze_rr_levels / net_rr + roundtrip_cost)
    stop = float(stop_price or 0)
    target = float(target_price or 0)
    effective_rr = None
    if target > 0 and prop >= target:
        return FollowupEvalResult(
            "CANCEL_LOW_RR",
            f"제안가 {prop:,.0f} ≥ 목표가 {target:,.0f}",
            chase_pct=chase_pct,
            age_sec=age_sec,
            spread_ticks=spread_ticks,
            vwap_prem_pct=vwap_prem,
        )
    if stop > 0 and target > prop:
        try:
            cost_pct = float(roundtrip_cost_pct(include_slippage=True))
        except Exception:
            cost_pct = 0.3
        report = analyze_rr_levels(
            prop,
            prop,
            stop,
            target,
            cfg={"min_rr": min_rr, "rr_cost_buffer_pct": cost_pct},
        )
        effective_rr = float(report.net_rr)
        if effective_rr < min_rr - 1e-9:
            effective_rr = float(net_rr(prop, stop, target, cost_buffer_pct=cost_pct))
        if effective_rr < min_rr - 1e-9:
            return FollowupEvalResult(
                "CANCEL_LOW_RR",
                f"실질R:R {effective_rr:.2f} < 기준 {min_rr:g}",
                chase_pct=chase_pct,
                effective_rr=effective_rr,
                age_sec=age_sec,
                spread_ticks=spread_ticks,
                vwap_prem_pct=vwap_prem,
            )

    return FollowupEvalResult(
        "AMEND_PRICE",
        "가드 통과",
        chase_pct=chase_pct,
        effective_rr=effective_rr,
        age_sec=age_sec,
        spread_ticks=spread_ticks,
        vwap_prem_pct=vwap_prem,
    )


def format_followup_guard_summary(stats: FollowupSessionStats | None = None) -> str:
    """미체결 추격정정 가드 텔레그램 요약 (이모지 없음)."""
    from trading.report_format import SEP

    s = stats or get_followup_session_stats()
    cancelled = s.cancelled_stale + s.cancelled_rr + s.cancelled_vwap + s.cancelled_safety
    held = s.held_spread + s.held_chase + s.held_data
    avg_chase = (s.chase_pct_sum / s.amended) if s.amended else 0.0
    avg_rr = (s.rr_sum / s.rr_n) if s.rr_n else 0.0
    lines = [
        SEP,
        "[1] 미체결 추격정정 가드 요약",
        f"* 전체 추적: {s.tracked}건 (정정체결 {s.amended} / 취소 {cancelled} / 대기 {held})",
        f"- 정정실행: {s.amended}건 (평균 추격폭 {avg_chase:+.2f}%, 평균 R:R {avg_rr:.2f})",
        (
            f"- 가드취소: {cancelled}건 "
            f"(R:R 미달 {s.cancelled_rr} / 신호노후화 {s.cancelled_stale}"
            f" / VWAP {s.cancelled_vwap} / VI·안전 {s.cancelled_safety})"
        ),
        f"- 호가대기: {s.held_spread}건 (스프레드 초과로 추격 보류)"
        + (f" · 추격상한대기 {s.held_chase}건" if s.held_chase else ""),
        (
            f"> 요약: 고점 추격 및 R:R 훼손 주문 {cancelled}건 사전 차단"
            if cancelled
            else "> 요약: 추격정정 가드 통과·대기 집계"
        ),
        SEP,
    ]
    return "\n".join(lines)


def format_followup_adaptive_summary(stats: FollowupSessionStats | None = None) -> str:
    """미체결 추격정정 적응형 가드 텔레그램 요약 (이모지 없음)."""
    from trading.report_format import SEP

    s = stats or get_followup_session_stats()
    cancelled = s.cancelled_stale + s.cancelled_rr + s.cancelled_vwap + s.cancelled_safety
    rested = s.held_chase
    if s.adaptive_n:
        adaptive = (
            f"- 적응형 완화: BULL+고확신({s.adaptive_score:.0f}점) "
            f"추격상한 {s.adaptive_chase_from:g}% -> {s.adaptive_chase_to:g}%, "
            f"VWAP {s.adaptive_vwap_from:g}% -> {s.adaptive_vwap_to:g}%"
        )
    else:
        adaptive = "- 적응형 완화: 해당 없음 (BULL·고확신 외 기본 상한 유지)"
    cache_age = f"{s.cache_fallback_age_sec:.0f}초" if s.cache_fallbacks else "0초"
    lines = [
        SEP,
        "[1] 미체결 추격정정 적응형 가드 요약",
        (
            f"* 전체 추적: {s.tracked}건 "
            f"(정정체결 {s.amended} / 지정가대기 {rested} / 취소 {cancelled})"
        ),
        adaptive,
        (
            f"- 일시누락 복구: 재시도 {s.snapshot_retries}건, "
            f"캐시폴백({cache_age}) {s.cache_fallbacks}건, "
            f"VWAP단독생략 {s.vwap_skips}건"
        ),
        (
            f"- 대기유지: HOLD_MAX_CHASE {rested}건 "
            f"(0.8x 조기취소 방지, 눌림목 체결대기)"
        ),
        (
            f"- 국면 보정: 하락 강화 {s.bear_tightened_count}건 / "
            f"시장가 차단 {s.panic_market_blocked_count}건 / "
            f"눌림 체결 {s.pullback_filled}건"
        ),
        (
            f"- 평균 앵커 대비 체결 드리프트: "
            f"{(s.drift_pct_sum / s.drift_n) if s.drift_n else 0.0:+.2f}%"
        ),
        "> 요약: 과보수 취소·일시보류 완화 완료 (VI·R:R 하한은 국면별로 유지)",
        SEP,
    ]
    return "\n".join(lines)


def record_buy_followup_outcome(
    *,
    status: str,
    code: str = "",
    name: str = "",
    action: str = "",
    chase_pct: float | None = None,
    effective_rr: float | None = None,
    orig_price: float = 0,
    proposed_price: float = 0,
    detail: str = "",
    blocked_notional: float = 0,
    market_state: str = "",
    effective_max_chase_pct: float | None = None,
    effective_min_rr: float | None = None,
    effective_max_spread_ticks: int | None = None,
) -> None:
    """매수 추격정정 판정 append (사후 복기용)."""
    drift = signed_drift_pct(proposed_price, orig_price)
    direction = drift_dir(drift)
    row = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "date": f"{datetime.now():%Y-%m-%d}",
        "side": "buy",
        "status": status,  # amended|cancelled_*|filled|exhausted|session_end
        "action": str(action or status),
        "code": str(code or ""),
        "name": str(name or ""),
        "chase_pct": None if chase_pct is None else round(float(chase_pct), 4),
        "effective_rr": None if effective_rr is None else round(float(effective_rr), 4),
        "orig_price": float(orig_price or 0),
        "proposed_price": float(proposed_price or 0),
        "detail": str(detail or "")[:240],
        "blocked_notional": float(blocked_notional or 0),
        "market_state": str(market_state or ""),
        "drift_pct_vs_anchor": drift,
        "drift_dir": direction,
        "effective_max_chase_pct": None
        if effective_max_chase_pct is None
        else round(float(effective_max_chase_pct), 4),
        "effective_min_rr": None if effective_min_rr is None else round(float(effective_min_rr), 4),
        "effective_max_spread_ticks": effective_max_spread_ticks,
    }
    if status == "filled":
        with _stats_lock:
            _session_stats.drift_pct_sum += drift
            _session_stats.drift_n += 1
            if direction == "down":
                _session_stats.pullback_filled += 1
    try:
        with _outcomes_lock:
            _OUTCOME_PATH.parent.mkdir(parents=True, exist_ok=True)
            with _OUTCOME_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"[buy_followup] outcome log: {exc}", flush=True)


def load_buy_followup_outcomes(*, days: int = 7, max_items: int = 300) -> list[dict]:
    if not _OUTCOME_PATH.is_file():
        return []
    since = (datetime.now() - timedelta(days=max(1, days))).strftime("%Y-%m-%d")
    out: list[dict] = []
    try:
        for line in _OUTCOME_PATH.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            if str(row.get("date") or "") < since:
                continue
            out.append(row)
    except OSError:
        return []
    return out[-max_items:]


def _norm_ord(no: str) -> str:
    return str(no).strip().zfill(7)[-7:]


def _norm_stk(raw: str) -> str:
    value = str(raw).strip()
    if len(value) >= 7 and value[0].isalpha():
        return value[1:7]
    if value.isdigit():
        return value.zfill(6)
    return value[-6:] if len(value) > 6 else value


def _parse_int(raw) -> int:
    try:
        return int(str(raw).replace(",", "").strip())
    except ValueError:
        return 0


def _parse_price(raw) -> int:
    try:
        return int(float(str(raw).replace(",", "").lstrip("+-").strip()))
    except ValueError:
        return 0


def _holding_qty(host: str, stk_cd: str) -> int:
    from api.kt00004 import fn_kt00004
    from utils.kt00004_fields import holdings_rows

    try:
        result = fn_kt00004(host, get_api_account_number())
    except Exception:
        return 0
    if result.get("return_code") not in (0, "0", None):
        return 0
    target = _norm_stk(stk_cd)
    for item in holdings_rows(result):
        if _norm_stk(str(item.get("stk_cd", ""))) != target:
            continue
        return _parse_int(item.get("rmnd_qty", "0"))
    return 0


def _fetch_oso(host: str, *, buys_only: bool = False) -> list[dict] | None:
    from api.ka10075 import fn_ka10075

    try:
        result = fn_ka10075(host, trde_tp="2" if buys_only else "0")
    except Exception:
        return None
    if not isinstance(result, dict):
        return None
    if result.get("return_code") not in (0, "0", None):
        return None
    rows = result.get("oso") or []
    if not isinstance(rows, list):
        return None
    return [r for r in rows if isinstance(r, dict)]


def _is_buy_side(row: dict) -> bool:
    name = str(row.get("io_tp_nm") or row.get("trde_tp") or "")
    return "매수" in name or "buy" in name.lower()


def _oso_keys(rows: list[dict]) -> frozenset[str]:
    keys: set[str] = set()
    for row in rows:
        no = _norm_ord(str(row.get("ord_no") or ""))
        stk = _norm_stk(str(row.get("stk_cd") or ""))
        if no and stk:
            keys.add(f"{no}:{stk}")
    return frozenset(keys)


def _find_oso_row(rows: list[dict], ord_no: str, stk_cd: str) -> dict | None:
    target_no = _norm_ord(ord_no)
    target_stk = _norm_stk(stk_cd)
    for row in rows:
        if _norm_ord(str(row.get("ord_no", ""))) != target_no:
            continue
        if _norm_stk(str(row.get("stk_cd", ""))) != target_stk:
            continue
        return row
    return None


def snapshot_before_buy(host: str, stk_cd: str) -> tuple[int, frozenset[str]]:
    oso = _fetch_oso(host)
    return _holding_qty(host, stk_cd), _oso_keys(oso or [])


def _is_still_pending(
    host: str,
    job: BuyFollowupJob,
) -> tuple[bool | None, int, dict | None]:
    """
    미체결 여부.

    Returns: (pending, remain_qty, oso_row)
    pending 이 None 이면 조회 오류(재시도). 체결 완료로 보지 않는다.
    """
    oso = _fetch_oso(host)
    if oso is None:
        return None, 0, None
    row = _find_oso_row(oso, job.ord_no, job.stk_cd)
    qty_now = _holding_qty(host, job.stk_cd)
    filled_by_qty = qty_now >= job.qty_before + job.ord_qty

    if row is None:
        if filled_by_qty or job.ord_no not in {k.split(":")[0] for k in _oso_keys(oso)}:
            return False, 0, None
        return False, 0, None

    remain = _parse_int(row.get("oso_qty", "0"))
    if remain <= 0:
        return False, 0, row
    return True, remain, row


def _notify(text: str) -> None:
    print(f"[time] {text}", flush=True)
    try:
        send_message(f"[time] {text}")
    except Exception as exc:
        print(f"[time] 텔레그램 전송 실패: {exc}", flush=True)


def format_chase_abort_report(
    *,
    stk_nm: str,
    stk_cd: str,
    anchor_price: float,
    cur: int,
    drift_pct: float | None,
    reason: str,
    remain: int,
    max_chase_pct: float,
    max_spread_ticks: int,
) -> str:
    """미체결 추격 중단 텔레그램 요약 (이모지 없음)."""
    from trading.report_format import SEP

    drift = f"{drift_pct:+.2f}%" if drift_pct is not None else "N/A"
    return "\n".join(
        [
            SEP,
            f"[1] 미체결 추격 매수 중단 ({stk_nm}({stk_cd}))",
            f"* 최초 주문가: {anchor_price:,.0f}원 / 현재가: {cur:,}원 ({drift})",
            f"* 중단 사유: {reason}",
            f"  - 미체결 잔량 {remain}주 취소 완료 (슬리피지 방어)",
            f"> 참고: 추격 상한 +{max_chase_pct:.2f}% / 호가 스프레드 제한 {max_spread_ticks}틱",
            SEP,
        ]
    )


def _cancel(host: str, ord_no: str, stk_cd: str, row: dict | None) -> bool:
    from api.kt10000 import fn_kt10000_cancel_order

    dmst = "KRX"
    if row:
        stex = str(row.get("stex_tp") or "1")
        dmst = {"1": "KRX", "2": "NXT"}.get(stex, "KRX")
    try:
        result = fn_kt10000_cancel_order(
            host,
            ord_no,
            stk_cd,
            cncl_qty=0,
            dmst_stex_tp=dmst,
        )
    except Exception as exc:
        _notify(f"취소 실패 #{ord_no}: {exc}")
        return False
    if result.get("return_code") not in (0, "0", None):
        _notify(f"취소 실패 #{ord_no}: {result.get('return_msg')}")
        return False
    return True


def _place_limit(
    host: str,
    stk_cd: str,
    qty: int,
    price: int,
    *,
    strategy: str = "telegram",
) -> str | None:
    from trading.safety_guard import guarded_buy
    from trading.trade_log import register_order
    from utils.stock_blacklist import trade_block_reason
    from utils.trade_strategy import strategy_scope

    blocked = trade_block_reason(stk_cd)
    if blocked:
        _notify(blocked)
        return None

    try:
        with strategy_scope(strategy):
            register_order(stk_cd, "buy", strategy=strategy, qty=qty)
            result = guarded_buy(host, stk_cd, qty, price, source=f"{strategy}_followup", count_order=False)
    except Exception as exc:
        _notify(f"재주문 실패: {exc}")
        return None
    if result.get("return_code") not in (0, "0", None):
        _notify(f"재주문 실패: {result.get('return_msg')}")
        return None
    return _norm_ord(str(result.get("ord_no") or ""))


def _place_market(
    host: str,
    stk_cd: str,
    qty: int,
    *,
    strategy: str = "telegram",
) -> str | None:
    from trading.safety_guard import guarded_buy
    from trading.trade_log import register_order
    from utils.stock_blacklist import trade_block_reason
    from utils.trade_strategy import strategy_scope

    blocked = trade_block_reason(stk_cd)
    if blocked:
        _notify(blocked)
        return None

    try:
        with strategy_scope(strategy):
            register_order(stk_cd, "buy", strategy=strategy, qty=qty)
            result = guarded_buy(host, stk_cd, qty, None, source=f"{strategy}_followup", count_order=False)
    except Exception as exc:
        _notify(f"시장가 재주문 실패: {exc}")
        return None
    if result.get("return_code") not in (0, "0", None):
        _notify(f"시장가 재주문 실패: {result.get('return_msg')}")
        return None
    return _norm_ord(str(result.get("ord_no") or ""))


def _current_price(host: str, stk_cd: str) -> int:
    from api.ka10001 import fn_ka10001

    try:
        info = fn_ka10001(host, stk_cd)
    except Exception:
        return 0
    if info.get("return_code") not in (0, "0", None):
        return 0
    return _parse_price(info.get("cur_prc", ""))


def _lost_order(label: str, old_no: str) -> None:
    _notify(f"{label} 기존 주문 #{old_no} 취소 후 재주문 실패 — 남은 주문 없음, 필요하면 다시 매수해 주세요")


def _max_chase_price(anchor_price: float, max_chase_pct: float) -> float | None:
    if max_chase_pct <= 0 or anchor_price <= 0:
        return None
    return anchor_price * (1.0 + max_chase_pct / 100.0)


def _clamp_to_max_chase(next_price: int, max_chase_price: float) -> int:
    """max_chase_price 이하 최고 유효 KRX 호가."""
    cap = align_krx_price(int(max_chase_price))
    if cap > max_chase_price:
        # align 이 같거나 아래여야 함 — 내림 정렬이므로 보통 ok. 넘치면 1틱 하향
        tick = max(krx_tick_size(cap), 1)
        cap = max(1, cap - tick)
    return min(int(next_price), cap) if next_price > 0 else cap


def _live_spread_ticks(host: str, stk_cd: str) -> int | None:
    """최우선 호가 스프레드(틱). 조회 실패·무효면 None (fail-open)."""
    try:
        from api.ka10004 import fetch_order_book

        book = fetch_order_book(host, stk_cd)
        ask, bid = int(book.best_ask), int(book.best_bid)
        if ask <= 0 or bid <= 0:
            return None
        tick = max(krx_tick_size(bid), 1)
        return int(round((ask - bid) / tick))
    except Exception as exc:
        print(f"[time] 호가 조회 실패({stk_cd}): {exc} — fail-open", flush=True)
        return None


def _check_chase_and_spread_guard(
    host: str,
    job: BuyFollowupJob,
    anchor_price: float,
    next_price: int,
    cfg: dict,
    *,
    cur: int | None = None,
) -> ChaseGuardResult:
    """시장가 전환 직전 추격 상한·스프레드 가드. 실패해도 예외를 밖으로 던지지 않는다."""
    max_chase_pct = float(cfg.get("max_chase_pct", 1.2) or 0.0)
    max_spread = int(cfg.get("max_spread_ticks", 3) or 0)
    allow_market = bool(cfg.get("allow_market_fallback", True))

    price_now = int(cur) if cur is not None else _current_price(host, job.stk_cd)
    if price_now is None or price_now <= 0:
        return ChaseGuardResult(
            ok=False,
            reason="현재가 조회 실패 — 시장가 전환 보류",
            allow_market=False,
            cur=0,
        )

    drift_pct = None
    if anchor_price > 0:
        drift_pct = (price_now / anchor_price - 1.0) * 100.0
        cap = _max_chase_price(anchor_price, max_chase_pct)
        if cap is not None and price_now > cap:
            return ChaseGuardResult(
                ok=False,
                reason=f"추격 상한 초과({drift_pct:+.2f}% > +{max_chase_pct:.2f}%)",
                allow_market=False,
                drift_pct=drift_pct,
                cur=price_now,
            )

    if not allow_market:
        return ChaseGuardResult(
            ok=False,
            reason="시장가 전환 비활성(allow_market_fallback=false)",
            allow_market=False,
            drift_pct=drift_pct,
            cur=price_now,
        )

    spread_ticks: int | None = None
    if max_spread > 0:
        spread_ticks = _live_spread_ticks(host, job.stk_cd)
        if spread_ticks is None:
            print(
                f"[time] 호가 스프레드 확인 불가({job.stk_cd}) — 지정가 캡으로 강등",
                flush=True,
            )
            return ChaseGuardResult(
                ok=True,
                reason="호가 조회 실패 — 지정가 캡 주문",
                allow_market=False,
                spread_ticks=None,
                drift_pct=drift_pct,
                cur=price_now,
            )
        elif spread_ticks > max_spread:
            return ChaseGuardResult(
                ok=False,
                reason=f"호가 스프레드 과대({spread_ticks}틱 > {max_spread}틱)",
                allow_market=False,
                spread_ticks=spread_ticks,
                drift_pct=drift_pct,
                cur=price_now,
            )

    return ChaseGuardResult(
        ok=True,
        allow_market=True,
        spread_ticks=spread_ticks,
        drift_pct=drift_pct,
        cur=price_now,
    )


def _abort_chase(
    job: BuyFollowupJob,
    *,
    host: str,
    row: dict | None,
    remain: int,
    anchor_price: float,
    cur: int,
    drift_pct: float | None,
    reason: str,
    guards: dict,
) -> None:
    _cancel(host, job.ord_no, job.stk_cd, row)
    _notify(
        format_chase_abort_report(
            stk_nm=job.stk_nm or job.stk_cd,
            stk_cd=job.stk_cd,
            anchor_price=anchor_price,
            cur=cur,
            drift_pct=drift_pct,
            reason=reason,
            remain=remain,
            max_chase_pct=float(guards.get("max_chase_pct", 1.2) or 0.0),
            max_spread_ticks=int(guards.get("max_spread_ticks", 3) or 0),
        )
    )


def _quote_fields_missing(snap: dict) -> bool:
    try:
        bid = snap.get("best_bid")
        ask = snap.get("best_ask")
        if bid is None or ask is None:
            return True
        return not (float(bid) > 0 and float(ask) >= float(bid))
    except (TypeError, ValueError):
        return True


def _vwap_field_missing(snap: dict) -> bool:
    try:
        value = snap.get("vwap_price")
        return value is None or float(value) <= 0
    except (TypeError, ValueError):
        return True


def clear_followup_snapshot_cache() -> None:
    with _snapshot_lock:
        _LAST_MARKET_SNAPSHOT.clear()


def _fetch_followup_market_once(host: str, stk_cd: str) -> dict:
    """상향 정정 재검증용 호가·VWAP·VI 1회 조회 (실패 시 None 필드)."""
    from datetime import datetime

    best_bid: float | None = None
    best_ask: float | None = None
    vwap_price: float | None = None
    vi_hard_blocked: bool | None = None
    change_pct: float | None = None

    try:
        from api.ka10004 import fetch_order_book

        book = fetch_order_book(host, stk_cd)
        bid, ask = int(book.best_bid), int(book.best_ask)
        if bid > 0:
            best_bid = float(bid)
        if ask > 0:
            best_ask = float(ask)
    except Exception as exc:
        print(f"[time] followup 호가 조회 실패({stk_cd}): {exc}", flush=True)

    try:
        import pandas as pd
        from api.ka10080 import fetch_today_minutes
        from utils.indicators import vwap

        minutes = fetch_today_minutes(host, stk_cd)
        if minutes:
            value = vwap(pd.DataFrame(minutes))
            if value and float(value) > 0:
                vwap_price = float(value)
    except Exception as exc:
        print(f"[time] followup VWAP 조회 실패({stk_cd}): {exc}", flush=True)

    try:
        from api.ka10001 import fn_ka10001
        from api.ka10054 import fetch_vi_events
        from trading.safety_guard import check_vi
        from utils.formatters import to_float
        from utils.settings import get_safety_guard

        events = fetch_vi_events(host, stk_cd)
        info = fn_ka10001(host, stk_cd) or {}
        if info.get("return_code") in (0, "0", None):
            change_pct = to_float(info.get("flu_rt"), None)
        chk = check_vi(events, datetime.now(), get_safety_guard(), change_pct=change_pct)
        vi_hard_blocked = bool(chk.blocking)
    except Exception as exc:
        print(f"[time] followup VI 조회 실패({stk_cd}): {exc}", flush=True)
        vi_hard_blocked = None

    return {
        "best_bid": best_bid,
        "best_ask": best_ask,
        "vwap_price": vwap_price,
        "vi_hard_blocked": vi_hard_blocked,
        "change_pct": change_pct,
    }


def _fetch_followup_market(host: str, stk_cd: str) -> dict:
    """일시 누락 시 1회 재조회 후, TTL 안이면 마지막 유효 호가·VWAP만 보정. VI는 캐시하지 않음."""
    try:
        cfg = get_buy_followup_guards()
    except Exception:
        cfg = {}
    try:
        retries = max(0, int(cfg.get("followup_snapshot_retry_count", 1)))
    except (TypeError, ValueError):
        retries = 1
    ttl = _cfg_float(cfg, "followup_snapshot_cache_ttl_sec", 45.0)

    snap = _fetch_followup_market_once(host, stk_cd)
    retried = False
    attempt = 0
    while attempt < retries and (_quote_fields_missing(snap) or _vwap_field_missing(snap)):
        time.sleep(_SNAPSHOT_RETRY_BACKOFF_SEC)
        snap = _fetch_followup_market_once(host, stk_cd)
        attempt += 1
        retried = True
    if retried:
        with _stats_lock:
            _session_stats.snapshot_retries += 1

    key = _norm_stk(stk_cd)
    now_mono = time.monotonic()
    filled_from_cache = False
    cache_age = 0.0
    if _quote_fields_missing(snap) or _vwap_field_missing(snap):
        with _snapshot_lock:
            cached = _LAST_MARKET_SNAPSHOT.get(key)
        if cached is not None:
            cached_ts, data = cached
            cache_age = now_mono - float(cached_ts)
            if cache_age <= ttl:
                if _quote_fields_missing(snap):
                    if data.get("best_bid"):
                        snap["best_bid"] = data.get("best_bid")
                    if data.get("best_ask"):
                        snap["best_ask"] = data.get("best_ask")
                    filled_from_cache = filled_from_cache or not _quote_fields_missing(snap)
                if _vwap_field_missing(snap) and data.get("vwap"):
                    snap["vwap_price"] = data.get("vwap")
                    filled_from_cache = True
                if filled_from_cache:
                    snap["snapshot_source"] = "SNAPSHOT_CACHE_FALLBACK"
                    with _stats_lock:
                        _session_stats.cache_fallbacks += 1
                        _session_stats.cache_fallback_age_sec = cache_age
            else:
                with _snapshot_lock:
                    _LAST_MARKET_SNAPSHOT.pop(key, None)

    live_ok = (not _quote_fields_missing(snap)) or (not _vwap_field_missing(snap))
    if live_ok and not filled_from_cache:
        payload = {
            "best_bid": snap.get("best_bid"),
            "best_ask": snap.get("best_ask"),
            "vwap": None if _vwap_field_missing(snap) else snap.get("vwap_price"),
        }
        with _snapshot_lock:
            prev = _LAST_MARKET_SNAPSHOT.get(key)
            if prev is not None and _vwap_field_missing(snap):
                prev_ts, prev_data = prev
                if now_mono - float(prev_ts) <= ttl and prev_data.get("vwap"):
                    payload["vwap"] = prev_data.get("vwap")
            _LAST_MARKET_SNAPSHOT[key] = (now_mono, payload)
    # VI 는 이번 조회값만 사용. 캐시 보정·덮어쓰기 금지.
    return snap


def _apply_followup_decision(
    job: BuyFollowupJob,
    *,
    proposed_price: float,
    remain: int,
    row: dict | None,
    guards: dict,
    label: str,
    cur: int = 0,
    regime: str | None = None,
) -> tuple[str, FollowupEvalResult | None]:
    """evaluate_followup_action 결과를 실행.

    Returns: (amend|hold|cancel, eval_result)
    """
    orig = float(job.orig_order_price or job.ord_uv or 0)
    if orig <= 0:
        orig = float(proposed_price)
    signal_ts = float(job.signal_ts or 0) or time.time()
    now_ts = time.time()
    tick = float(krx_tick_size(int(proposed_price))) if proposed_price > 0 else 0.0
    mkt = _fetch_followup_market(job.host, job.stk_cd)
    ev = evaluate_followup_action(
        orig_order_price=orig,
        proposed_price=float(proposed_price),
        signal_ts=signal_ts,
        now_ts=now_ts,
        stop_price=float(job.stop_price or 0),
        target_price=float(job.target_price or 0),
        vwap_price=mkt.get("vwap_price"),
        best_bid=mkt.get("best_bid"),
        best_ask=mkt.get("best_ask"),
        tick_size=tick,
        vi_hard_blocked=mkt.get("vi_hard_blocked"),
        cfg=guards,
        entry_score=float(job.entry_score) if job.entry_score else None,
        regime=regime if regime is not None else _followup_regime(job.host, job.stk_cd),
    )
    blocked_notional = max(0.0, (float(proposed_price) - orig) * float(remain))
    if ev.action == "AMEND_PRICE":
        return "amend", ev

    with _stats_lock:
        _session_stats.note_action(ev.action, blocked_notional=blocked_notional)

    if ev.action.startswith("HOLD_"):
        print(
            f"[time] {label} 추격 보류 {ev.action}: {ev.detail}",
            flush=True,
        )
        return "hold", ev

    # 추격가만 손익비·VWAP 미달이면 원래 지정가는 유지한다.
    # 한 틱 상향 때문에 잔량을 취소하면 일부만 체결된 소액 보유가 남는다.
    if ev.action in ("CANCEL_LOW_RR", "CANCEL_VWAP"):
        resting = float(job.ord_uv or 0) or orig
        if row is not None:
            row_px = float(_parse_price(row.get("ord_pric", "")) or 0)
            if row_px > 0:
                resting = row_px
        if resting > 0 and float(proposed_price) > resting + 1e-9:
            rest_ev = evaluate_followup_action(
                orig_order_price=orig,
                proposed_price=resting,
                signal_ts=signal_ts,
                now_ts=now_ts,
                stop_price=float(job.stop_price or 0),
                target_price=float(job.target_price or 0),
                vwap_price=mkt.get("vwap_price"),
                best_bid=mkt.get("best_bid"),
                best_ask=mkt.get("best_ask"),
                tick_size=float(krx_tick_size(int(resting))) if resting > 0 else tick,
                vi_hard_blocked=mkt.get("vi_hard_blocked"),
                cfg=guards,
                entry_score=float(job.entry_score) if job.entry_score else None,
                regime=regime if regime is not None else _followup_regime(job.host, job.stk_cd),
            )
            if not str(rest_ev.action).startswith("CANCEL_"):
                print(
                    f"[time] {label} 추격가 미달({ev.action}: {ev.detail}) — "
                    f"지정가 {resting:,.0f}원 주문 유지",
                    flush=True,
                )
                return "hold", rest_ev

    # CANCEL_*
    status = {
        "CANCEL_STALE": "cancelled_stale",
        "CANCEL_LOW_RR": "cancelled_rr",
        "CANCEL_VWAP": "cancelled_vwap",
        "CANCEL_SAFETY": "cancelled_safety",
    }.get(ev.action, "cancelled")
    record_buy_followup_outcome(
        status=status,
        code=job.stk_cd,
        name=job.stk_nm,
        action=ev.action,
        chase_pct=ev.chase_pct,
        effective_rr=ev.effective_rr,
        orig_price=orig,
        proposed_price=float(proposed_price),
        detail=ev.detail,
        blocked_notional=blocked_notional,
    )
    drift = None
    if orig > 0 and cur > 0:
        drift = (cur / orig - 1.0) * 100.0
    _abort_chase(
        job,
        host=job.host,
        row=row,
        remain=remain,
        anchor_price=orig,
        cur=cur or int(proposed_price),
        drift_pct=drift,
        reason=f"{ev.action}: {ev.detail}",
        guards=guards,
    )
    return "cancel", ev


def _track_key(ord_no: str, stk_cd: str) -> str:
    return f"{_norm_ord(ord_no)}:{_norm_stk(stk_cd)}"


def _retarget_tracked(job: BuyFollowupJob, new_no: str) -> None:
    old = _track_key(job.ord_no, job.stk_cd)
    new = _track_key(new_no, job.stk_cd)
    with _tracked_lock:
        _tracked_ord.discard(old)
        if new_no and new_no != "-":
            _tracked_ord.add(new)


def _cancel_before_reorder(job: BuyFollowupJob, row: dict | None, label: str) -> bool:
    if _cancel(job.host, job.ord_no, job.stk_cd, row):
        return True
    record_buy_followup_outcome(
        status="cancelled_failed",
        code=job.stk_cd,
        name=job.stk_nm,
        action="CANCEL_FAILED",
        orig_price=float(job.orig_order_price or 0),
        detail=f"cancel_failed #{job.ord_no}",
    )
    _notify(f"{label} 취소 실패 — 이중매수 방지를 위해 재주문 중단 #{job.ord_no}")
    _is_still_pending(job.host, job)
    return False


def _run_job(job: BuyFollowupJob) -> None:
    try:
        _run_job_body(job)
    finally:
        key = _track_key(job.ord_no, job.stk_cd)
        with _tracked_lock:
            _tracked_ord.discard(key)


def _run_job_body(job: BuyFollowupJob) -> None:
    from utils.order_session import current_session

    sec, mode = get_buy_time_settings()
    if mode == "off" or sec <= 0:
        return

    guards = get_buy_followup_guards()
    if not bool(guards.get("enabled", True)):
        return

    label = f"{job.stk_nm}({job.stk_cd})"
    max_steps = int(guards.get("max_followup_steps", 10) or 10)
    regime = _followup_regime(job.host, job.stk_cd)
    limits = _effective_followup_limits(job, guards, regime=regime)
    max_chase_pct = limits[0]
    guards = {
        **guards,
        "max_chase_pct": max_chase_pct,
        "followup_max_chase_pct": max_chase_pct,
        "max_spread_ticks": limits.max_spread_ticks,
        "followup_max_spread_ticks": limits.max_spread_ticks,
        "allow_market_fallback": limits.allow_market_fallback,
    }

    # 최초 주문가 앵커 — 이후 스텝 상향으로 덮어쓰지 않음
    anchor_price = float(job.orig_order_price or 0)
    if anchor_price <= 0:
        anchor_price = float(job.ord_uv) if job.ord_uv and job.ord_uv > 0 else 0.0
    if anchor_price <= 0:
        cur0 = _current_price(job.host, job.stk_cd)
        anchor_price = float(cur0) if cur0 > 0 else 0.0
    if job.orig_order_price <= 0 and anchor_price > 0:
        job.orig_order_price = int(anchor_price)
    if job.signal_ts <= 0:
        job.signal_ts = time.time()

    if mode == "market" and anchor_price <= 0:
        _notify(f"{label} #{job.ord_no} 앵커가 없어 추격 매수를 중단합니다 (취소만 가능)")
        pending, remain, row = _is_still_pending(job.host, job)
        if pending:
            _cancel(job.host, job.ord_no, job.stk_cd, row)
        return

    oso_errors = 0

    steps = 0
    while steps < max_steps:
        time.sleep(sec)

        sec_now, mode_now = get_buy_time_settings()
        if mode_now == "off" or sec_now <= 0:
            return
        mode = mode_now
        sec = sec_now
        guards = get_buy_followup_guards()
        if not bool(guards.get("enabled", True)):
            return
        regime = _followup_regime(job.host, job.stk_cd)
        limits = _effective_followup_limits(job, guards, regime=regime)
        max_chase_pct = limits[0]
        guards = {
            **guards,
            "max_chase_pct": max_chase_pct,
            "followup_max_chase_pct": max_chase_pct,
            "max_spread_ticks": limits.max_spread_ticks,
            "followup_max_spread_ticks": limits.max_spread_ticks,
            "allow_market_fallback": limits.allow_market_fallback,
        }

        pending, remain, row = _is_still_pending(job.host, job)
        if pending is None:
            oso_errors += 1
            print(f"[time] {label} 미체결 조회 오류(재시도) {oso_errors}/3", flush=True)
            if oso_errors >= 3:
                _notify(f"{label} 미체결 조회 오류 3회 — 감시를 종료합니다 (주문은 유지)")
                return
            continue
        oso_errors = 0
        if not pending:
            record_buy_followup_outcome(
                status="filled",
                code=job.stk_cd,
                name=job.stk_nm,
                action="FILLED",
                orig_price=float(job.orig_order_price or 0),
                detail=f"#{job.ord_no} 체결·소멸",
            )
            _notify(f"{label} #{job.ord_no} 체결 완료로 판단")
            return

        session = current_session()
        if session is None:
            record_buy_followup_outcome(
                status="session_end",
                code=job.stk_cd,
                name=job.stk_nm,
                action="SESSION_END",
                orig_price=float(job.orig_order_price or 0),
                detail=f"#{job.ord_no} 장종료 감시종료",
            )
            _notify(f"{label} #{job.ord_no} 장 종료 — 미체결 감시를 끝냅니다 (주문은 유지)")
            return
        if not session.continuous:
            # 동시호가·시간외 종가는 정해진 시각·가격에 일괄 체결 — 취소·재주문하면 순번만 잃는다
            continue
        steps += 1

        if mode == "cancel":
            if _cancel(job.host, job.ord_no, job.stk_cd, row):
                _notify(f"{label} #{job.ord_no} {sec}초 미체결 — 주문 취소")
            return

        if mode == "market":
            base = job.ord_uv
            if row is not None:
                pr = _parse_price(row.get("ord_pric", ""))
                if pr > 0:
                    base = pr

            cur = _current_price(job.host, job.stk_cd)
            drift_pct = (
                (cur / anchor_price - 1.0) * 100.0 if anchor_price > 0 and cur > 0 else None
            )
            cap = _max_chase_price(anchor_price, max_chase_pct)

            # 현재가가 아직 지정가 이하이면 주문이 체결될 수 있다. 호가를 올리지 않고 기다린다.
            resting_px = int(base) if base and base > 0 else 0
            if resting_px > 0 and cur > 0 and cur <= resting_px:
                print(
                    f"[time] {label} 현재가 {cur:,}원 ≤ 지정가 {resting_px:,}원 — 미체결 잔량 대기",
                    flush=True,
                )
                continue

            # 현재가가 이미 추격 상한 초과 → 취소 후 중단 (시장가 전환 금지)
            if cap is not None and cur > 0 and cur > cap:
                age_sec = time.time() - float(job.signal_ts or time.time())
                max_age = float(guards.get("followup_max_age_sec", 300) or 300)
                rest = bool(guards.get("followup_rest_on_max_chase", True))
                if max_age > 0 and age_sec > max_age:
                    action = "CANCEL_STALE"
                elif rest or not (max_age > 0 and age_sec > max_age * 0.8):
                    action = "HOLD_MAX_CHASE"
                else:
                    action = "CANCEL_STALE"
                with _stats_lock:
                    _session_stats.note_action(
                        action,
                        blocked_notional=max(0.0, (cur - anchor_price) * remain),
                    )
                if action == "HOLD_MAX_CHASE" and rest:
                    print(
                        f"[time] {label} 추격 상한 초과 — 지정가 대기 유지 "
                        f"({drift_pct:+.2f}% > +{max_chase_pct:.2f}%)",
                        flush=True,
                    )
                    continue
                _abort_chase(
                    job,
                    host=job.host,
                    row=row,
                    remain=remain,
                    anchor_price=anchor_price,
                    cur=cur,
                    drift_pct=drift_pct,
                    reason=f"추격 상한 초과({drift_pct:+.2f}% > +{max_chase_pct:.2f}%)",
                    guards=guards,
                )
                return

            # 앵커/지정가 없이 시장가 직행은 현재가 유효할 때만 + 가드 통과 시
            if base is None or base <= 0:
                if cur <= 0:
                    _notify(f"{label} 현재가 미확인 — 시장가 전환 보류, 추격 중단")
                    _cancel(job.host, job.ord_no, job.stk_cd, row)
                    return
                decision, ev = _apply_followup_decision(
                    job,
                    proposed_price=float(cur),
                    remain=remain,
                    row=row,
                    guards=guards,
                    label=label,
                    cur=cur,
                    regime=regime,
                )
                if decision == "hold":
                    continue
                if decision == "cancel":
                    return
                guard = _check_chase_and_spread_guard(
                    job.host, job, anchor_price, cur, guards, cur=cur
                )
                if not guard.ok:
                    _abort_chase(
                        job,
                        host=job.host,
                        row=row,
                        remain=remain,
                        anchor_price=anchor_price,
                        cur=guard.cur or cur,
                        drift_pct=guard.drift_pct if guard.drift_pct is not None else drift_pct,
                        reason=guard.reason,
                        guards=guards,
                    )
                    return
                if not _cancel_before_reorder(job, row, label):
                    return
                if not guard.allow_market:
                    lim = int(cur)
                    if cap is not None:
                        lim = _clamp_to_max_chase(lim, cap)
                    new_no = _place_limit(
                        job.host, job.stk_cd, remain, lim, strategy=job.strategy,
                    )
                else:
                    new_no = _place_market(
                        job.host, job.stk_cd, remain, strategy=job.strategy,
                    )
                if not new_no:
                    _lost_order(label, job.ord_no)
                    return
                _retarget_tracked(job, new_no)
                with _stats_lock:
                    _session_stats.note_amend(
                        ev.chase_pct if ev else None,
                        ev.effective_rr if ev else None,
                    )
                record_buy_followup_outcome(
                    status="amended",
                    code=job.stk_cd,
                    name=job.stk_nm,
                    action="AMEND_MARKET",
                    chase_pct=ev.chase_pct if ev else None,
                    effective_rr=ev.effective_rr if ev else None,
                    orig_price=float(job.orig_order_price or anchor_price),
                    proposed_price=float(cur),
                    detail=f"시장가 재주문 #{new_no}",
                )
                job.ord_no = new_no
                job.ord_qty = remain
                job.ord_uv = None
                _notify(f"{label} 시장가 재주문 #{new_no} ({remain}주)")
                continue

            next_price = int(base) + krx_tick_size(int(base))
            if cap is not None and next_price > cap:
                next_price = _clamp_to_max_chase(next_price, cap)
                if next_price <= int(base):
                    age_sec = time.time() - float(job.signal_ts or time.time())
                    max_age = float(guards.get("followup_max_age_sec", 300) or 300)
                    rest = bool(guards.get("followup_rest_on_max_chase", True))
                    if rest and not (max_age > 0 and age_sec > max_age):
                        with _stats_lock:
                            _session_stats.note_action("HOLD_MAX_CHASE")
                        print(
                            f"[time] {label} 추격 상한 도달 — 지정가 대기 유지 (상한 {cap:,.0f}원)",
                            flush=True,
                        )
                        continue
                    _abort_chase(
                        job,
                        host=job.host,
                        row=row,
                        remain=remain,
                        anchor_price=anchor_price,
                        cur=cur or 0,
                        drift_pct=drift_pct,
                        reason=f"추격 상한 도달 — 추가 호가 상향 불가 (상한 {cap:,.0f}원)",
                        guards=guards,
                    )
                    return

            # 상향 정정·시장가 전환 직전 entry/safety 재검증
            decision, ev = _apply_followup_decision(
                job,
                proposed_price=float(next_price if next_price > 0 else cur),
                remain=remain,
                row=row,
                guards=guards,
                label=label,
                cur=cur or 0,
                regime=regime,
            )
            if decision == "hold":
                continue
            if decision == "cancel":
                return

            # 현재가 도달 → 시장가 전환 전 가드
            if cur > 0 and next_price >= cur:
                guard = _check_chase_and_spread_guard(
                    job.host, job, anchor_price, next_price, guards, cur=cur
                )
                if not guard.ok:
                    _abort_chase(
                        job,
                        host=job.host,
                        row=row,
                        remain=remain,
                        anchor_price=anchor_price,
                        cur=guard.cur or cur,
                        drift_pct=guard.drift_pct if guard.drift_pct is not None else drift_pct,
                        reason=guard.reason,
                        guards=guards,
                    )
                    return
                if not _cancel_before_reorder(job, row, label):
                    return
                if (not bool(guards.get("allow_market_fallback", True))) or (not guard.allow_market):
                    lim = next_price
                    if cap is not None:
                        lim = _clamp_to_max_chase(lim, cap)
                    new_no = _place_limit(
                        job.host, job.stk_cd, remain, lim, strategy=job.strategy,
                    )
                    if not new_no:
                        _lost_order(label, job.ord_no)
                        return
                    with _stats_lock:
                        _session_stats.note_amend(
                            ev.chase_pct if ev else None,
                            ev.effective_rr if ev else None,
                        )
                    record_buy_followup_outcome(
                        status="amended",
                        code=job.stk_cd,
                        name=job.stk_nm,
                        action="AMEND_LIMIT",
                        chase_pct=ev.chase_pct if ev else None,
                        effective_rr=ev.effective_rr if ev else None,
                        orig_price=float(job.orig_order_price or anchor_price),
                        proposed_price=float(lim),
                        detail=f"지정가 재주문 #{new_no} (시장가 비활성)",
                    )
                    _retarget_tracked(job, new_no)
                    job.ord_no = new_no
                    job.ord_uv = lim
                    job.ord_qty = remain
                    _notify(
                        f"{label} 호가 {base:,}→{lim:,}원 재주문 #{new_no} ({remain}주) · 시장가 전환 비활성",
                    )
                    continue
                new_no = _place_market(
                    job.host, job.stk_cd, remain, strategy=job.strategy,
                )
                if not new_no:
                    _lost_order(label, job.ord_no)
                    return
                _retarget_tracked(job, new_no)
                with _stats_lock:
                    _session_stats.note_amend(
                        ev.chase_pct if ev else None,
                        ev.effective_rr if ev else None,
                    )
                record_buy_followup_outcome(
                    status="amended",
                    code=job.stk_cd,
                    name=job.stk_nm,
                    action="AMEND_MARKET",
                    chase_pct=ev.chase_pct if ev else None,
                    effective_rr=ev.effective_rr if ev else None,
                    orig_price=float(job.orig_order_price or anchor_price),
                    proposed_price=float(next_price),
                    detail=f"호가→시장가 재주문 #{new_no}",
                )
                job.ord_no = new_no
                job.ord_uv = None
                job.ord_qty = remain
                _notify(
                    f"{label} 호가 {base:,}원 → 시장가 재주문 #{new_no} ({remain}주)",
                )
                continue

            if not _cancel_before_reorder(job, row, label):
                return
            new_no = _place_limit(
                job.host,
                job.stk_cd,
                remain,
                next_price,
                strategy=job.strategy,
            )
            if not new_no:
                _lost_order(label, job.ord_no)
                return
            _retarget_tracked(job, new_no)
            with _stats_lock:
                _session_stats.note_amend(
                    ev.chase_pct if ev else None,
                    ev.effective_rr if ev else None,
                )
            record_buy_followup_outcome(
                status="amended",
                code=job.stk_cd,
                name=job.stk_nm,
                action="AMEND_LIMIT",
                chase_pct=ev.chase_pct if ev else None,
                effective_rr=ev.effective_rr if ev else None,
                orig_price=float(job.orig_order_price or anchor_price),
                proposed_price=float(next_price),
                detail=f"호가 {base:,}→{next_price:,} #{new_no}",
            )
            job.ord_no = new_no
            job.ord_uv = next_price  # 현재 주문가 (앵커는 로컬 유지)
            job.ord_qty = remain
            _notify(
                f"{label} 호가 {base:,}→{next_price:,}원 재주문 #{new_no} ({remain}주)",
            )
            continue

    record_buy_followup_outcome(
        status="exhausted",
        code=job.stk_cd,
        name=job.stk_nm,
        action="MAX_STEPS",
        orig_price=float(job.orig_order_price or 0),
        detail=f"호가 상향 한도 초과 #{job.ord_no}",
    )
    _notify(f"{label} 호가 상향 재시도 한도 초과")


def schedule_buy_followup(job: BuyFollowupJob) -> None:
    sec, mode = get_buy_time_settings()
    if mode == "off" or sec <= 0:
        return
    if not job.ord_no or job.ord_no == "-":
        return
    if job.signal_ts <= 0:
        job.signal_ts = time.time()
    if job.orig_order_price <= 0 and job.ord_uv and job.ord_uv > 0:
        job.orig_order_price = int(job.ord_uv)
    key = f"{_norm_ord(job.ord_no)}:{_norm_stk(job.stk_cd)}"
    with _tracked_lock:
        if key in _tracked_ord:
            return
        _tracked_ord.add(key)
    with _stats_lock:
        _session_stats.tracked += 1

    thread = threading.Thread(
        target=_run_job,
        args=(job,),
        name=f"buy-time-{job.ord_no}",
        daemon=True,
    )
    thread.start()


def reconcile_unfilled_buys(host: str) -> int:
    """방치된 매수 미체결을 buy_time follow-up에 올려 호가 상향·시장가 전환. 시작한 job 수."""
    sec, mode = get_buy_time_settings()
    if mode == "off" or sec <= 0 or not host:
        return 0
    guards = get_buy_followup_guards()
    if not bool(guards.get("enabled", True)):
        return 0
    try:
        min_age = float(guards.get("reconcile_min_age_sec", 30) or 30)
    except (TypeError, ValueError):
        min_age = 30.0

    started = 0
    now = time.time()
    rows = _fetch_oso(host, buys_only=True)
    if rows is None:
        return 0
    if not rows:
        fallback = _fetch_oso(host)
        if fallback is None:
            return 0
        rows = [r for r in fallback if _is_buy_side(r)]
    else:
        # 매도 혼입 방어
        filtered = [r for r in rows if _is_buy_side(r) or "매도" not in str(r.get("io_tp_nm") or "")]
        rows = filtered or rows
    for row in rows:
        if "매도" in str(row.get("io_tp_nm") or ""):
            continue
        remain = _parse_int(row.get("oso_qty", "0"))
        if remain <= 0:
            continue
        ord_no = _norm_ord(str(row.get("ord_no") or ""))
        stk_cd = _norm_stk(str(row.get("stk_cd") or ""))
        if not ord_no or not stk_cd:
            continue
        tm = str(row.get("tm") or "").strip()
        age_ok = True
        if len(tm) >= 6 and tm[:6].isdigit() and min_age > 0:
            try:
                hh, mm, ss = int(tm[0:2]), int(tm[2:4]), int(tm[4:6])
                placed = datetime.now().replace(hour=hh, minute=mm, second=ss, microsecond=0)
                age_ok = (now - placed.timestamp()) >= min_age
            except Exception:
                age_ok = True
        if not age_ok:
            continue
        with _tracked_lock:
            if f"{ord_no}:{stk_cd}" in _tracked_ord:
                continue
        ord_uv = _parse_price(row.get("ord_pric", ""))
        schedule_buy_followup(
            BuyFollowupJob(
                host=host,
                stk_cd=stk_cd,
                stk_nm=str(row.get("stk_nm") or ""),
                ord_no=ord_no,
                ord_qty=remain,
                ord_uv=ord_uv or None,
                qty_before=_holding_qty(host, stk_cd),
                oso_keys_before=frozenset(),
                strategy="buy_reconcile",
                orig_order_price=ord_uv,
                signal_ts=time.time(),
            )
        )
        started += 1
    return started
