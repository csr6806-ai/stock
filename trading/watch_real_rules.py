"""watch real anal 규칙 고도화 WR7~WR20 — 승자보호·비중·시황·타이밍·규모·예산·점수게이트.

주문 없음. position_action 오버레이 + soft-exit/state 연동.
"""

from __future__ import annotations

from datetime import datetime

from trading.position_action import (
    FULL_STOP,
    FULL_TAKE,
    HOLD,
    MISSED_STOP_EXIT,
    PARTIAL_TAKE,
    REDUCE,
    REBOUND_EXIT,
    STRONG_HOLD,
    STAGNANT_EXIT,
    TRAIL_PROTECT,
    PositionAction,
)

LOG = "[watch-real-rules]"

# soft-exit 중위 긴급도 — 테이프 확인 대상 (WR13)
_TAPE_GATE_KINDS = frozenset({STAGNANT_EXIT, REDUCE, REBOUND_EXIT, PARTIAL_TAKE, TRAIL_PROTECT})
_CRITICAL_KINDS = frozenset({FULL_STOP, MISSED_STOP_EXIT, FULL_TAKE})


def apply_winner_protect(
    action: PositionAction,
    return_pct: float,
    *,
    peak_pnl_pct: float | None,
    partial_stage: int = 0,
    atr_pct: float = 0.0,
    rules=None,
) -> PositionAction:
    """WR7: 부분익절 구간에서 고점 대비 되돌림 → 잔량 트레일 보호 조언."""
    from utils.settings import get_position_action
    from trading.exit_policy import trail_gap_pct

    r = rules
    cfg = get_position_action()
    if not bool(cfg.get("winner_protect", True)):
        return action
    if action.kind not in (PARTIAL_TAKE, STRONG_HOLD, HOLD):
        return action
    partial = float(getattr(r, "partial_take_pct", None) or cfg.get("partial_take_pct", 8.0))
    if return_pct < partial:
        return action
    peak = float(peak_pnl_pct) if peak_pnl_pct is not None else return_pct
    peak = max(peak, return_pct)
    gap = trail_gap_pct(peak, atr_pct or 2.0)
    drawdown = peak - return_pct
    stage = int(partial_stage or 0)
    # 고점에서 gap% 이상 반납 + 아직 전량익절 전
    take = float(getattr(r, "take_profit_pct", None) or cfg.get("take_profit_pct", 20.0))
    if return_pct >= take:
        return action
    if drawdown < gap and stage < 1:
        # 아직 되돌림 약함 — PARTIAL 유지하되 본전 래칫 안내만
        if action.kind == PARTIAL_TAKE and bool(cfg.get("post_partial_breakeven", True)):
            return PositionAction(
                PARTIAL_TAKE,
                action.label,
                f"{action.reason} · 본전 래칫·잔량 트레일(고점 {peak:+.1f}% · 허용반납 {gap:.1f}%p)",
            )
        return action
    if drawdown >= gap:
        ratio = float(cfg.get("trail_protect_ratio", 0.5))
        return PositionAction(
            TRAIL_PROTECT,
            f"잔량 보호 {ratio:.0%}",
            (
                f"고점 {peak:+.1f}% → 현재 {return_pct:+.1f}% (반납 {drawdown:.1f}%p ≥ {gap:.1f}%p) "
                f"-> 잔량 {ratio:.0%} 축소·본전 손절 권고 (HTS 수동"
                + (f" · 1차부분 완료 stage={stage}" if stage else "")
                + ")"
            ),
        )
    return action


def apply_concentration_overlay(
    action: PositionAction,
    weight_pct: float,
    *,
    rules=None,
) -> PositionAction:
    """WR10: 단일 종목 비중 과다 → REDUCE (HOLD류만)."""
    from utils.settings import get_position_action, get_portfolio_advisor

    cfg = get_position_action()
    if not bool(cfg.get("concentration_reduce", True)):
        return action
    if action.kind not in (HOLD, STRONG_HOLD, STAGNANT_EXIT, PARTIAL_TAKE):
        return action
    thr = float(cfg.get("concentration_reduce_pct") or get_portfolio_advisor().get("concentration_pct", 20))
    if weight_pct < thr:
        return action
    ratio = float(cfg.get("concentration_sell_ratio", 0.3))
    # PARTIAL 은 이미 익절 권고 — 비중 과다면 사유만 보강
    if action.kind == PARTIAL_TAKE:
        return PositionAction(
            PARTIAL_TAKE,
            action.label,
            f"{action.reason} · 비중 {weight_pct:.1f}%≥{thr:g}% 과다",
        )
    label = f"비중 축소 {ratio:.0%}"
    return PositionAction(
        REDUCE,
        label,
        f"비중 {weight_pct:.1f}% ≥ {thr:g}% -> {ratio:.0%} 축소로 집중 리스크 완화 (HTS 수동)",
    )


def regime_effective_hard_stop(
    market_state: str = "",
    *,
    rules=None,
    cfg: dict | None = None,
) -> float:
    """Bear+tighten 실효 손절선 — position_action.effective_hard_stop_pct 와 동일 기준."""
    from dataclasses import replace

    from trading.position_action import ActionRules, effective_hard_stop_pct
    from utils.settings import get_position_action

    r = rules if isinstance(rules, ActionRules) else ActionRules.from_settings()
    pacfg = cfg if isinstance(cfg, dict) else get_position_action()
    mode = str(getattr(r, "regime_overlay", None) or pacfg.get("regime_overlay", "tighten") or "off")
    mode = mode.lower()
    if mode not in ("off", "tighten", "on"):
        mode = "tighten"
    try:
        bear_stop = float(pacfg.get("bear_hard_stop_pct", getattr(r, "bear_hard_stop_pct", -5.0)))
    except (TypeError, ValueError):
        bear_stop = float(getattr(r, "bear_hard_stop_pct", -5.0))
    patched = replace(r, regime_overlay=mode, bear_hard_stop_pct=bear_stop)
    return effective_hard_stop_pct(patched, market_state)


def apply_regime_overlay(
    action: PositionAction,
    return_pct: float,
    *,
    market_state: str = "",
    market_panic: bool = False,
    rules=None,
) -> PositionAction:
    """WR11: Bear/Panic 에서 손실 보유를 더 빨리 REDUCE/손절 쪽으로."""
    from trading.position_action import is_bear_market
    from utils.settings import get_position_action

    cfg = get_position_action()
    mode = str(cfg.get("regime_overlay", "tighten") or "off").lower()
    if rules is not None:
        mode = str(getattr(rules, "regime_overlay", mode) or mode).lower()
    if mode not in ("tighten", "on"):
        return action
    bear = is_bear_market(market_state)
    if not bear and not market_panic:
        return action
    # 이미 매도계열이면 유지
    if action.kind in (
        "full_stop",
        "missed_stop_exit",
        "rebound_exit",
        "full_take",
        "trail_protect",
        REDUCE,
    ):
        return action
    bear_stop = regime_effective_hard_stop(market_state, rules=rules, cfg=cfg) if bear else float(
        cfg.get("bear_hard_stop_pct", -5.0)
    )
    if market_panic and bool(cfg.get("panic_force_reduce", True)) and return_pct < 0:
        return PositionAction(
            REDUCE,
            "패닉 비중축소",
            f"Panic 시장 & 수익률 {return_pct:+.2f}% -> 신규 자금 중단·비중 축소 우선 (HTS 수동)",
        )
    if bear and return_pct <= bear_stop and action.kind in (HOLD, STRONG_HOLD, STAGNANT_EXIT):
        return PositionAction(
            REDUCE,
            "Bear 비중축소",
            f"Bear & 수익률 {return_pct:+.2f}% ≤ {bear_stop:+g}% -> 손절 앞당김·비중 축소 (HTS 수동)",
        )
    return action


def enrich_protect_note(action: PositionAction, *, avg_price: float, atr_pct: float = 0.0) -> PositionAction:
    """부분익절 액션에 exit_policy 본전가 힌트 추가."""
    from utils.settings import get_position_action
    from trading.exit_policy import breakeven

    cfg = get_position_action()
    if action.kind != PARTIAL_TAKE:
        return action
    if not bool(cfg.get("post_partial_breakeven", True)):
        return action
    if avg_price <= 0:
        return action
    be = breakeven(int(avg_price))
    if "본전" in action.reason:
        return action
    return PositionAction(
        action.kind,
        action.label,
        f"{action.reason} · 잔량 본전가≈{be:,}원",
    )


# ---------------------------------------------------------------------------
# WR12 실행 창 · WR13 테이프 · WR14 세션
# ---------------------------------------------------------------------------


def _pos_cfg() -> dict:
    from utils.settings import get_position_action

    return get_position_action()


def rebound_in_window(price: int, rebound: int, *, approach_pct: float | None = None) -> bool:
    """WR12: 반등 목표가 approach band 안이면 실행 창 열림."""
    if rebound <= 0 or price <= 0:
        return False
    cfg = _pos_cfg()
    if not bool(cfg.get("exec_window_enabled", True)):
        return price >= rebound
    pct = float(approach_pct if approach_pct is not None else cfg.get("rebound_approach_pct", 1.5))
    floor_px = int(rebound * (1.0 - pct / 100.0))
    return price >= floor_px


def floor_confirm_ready(below_since: str, *, now: datetime | None = None, confirm_sec: float | None = None) -> bool:
    """WR12: 방어선 이탈이 confirm_sec 이상 지속."""
    if not below_since:
        return False
    cfg = _pos_cfg()
    if confirm_sec is None:
        try:
            from trading.exit_policy import confirm_sec as ep_confirm

            confirm_sec = float(cfg.get("floor_confirm_sec") or ep_confirm())
        except Exception:
            confirm_sec = float(cfg.get("floor_confirm_sec", 60))
    try:
        started = datetime.fromisoformat(below_since)
    except ValueError:
        return False
    elapsed = ((now or datetime.now()) - started).total_seconds()
    return elapsed >= float(confirm_sec)


def session_phase(now: datetime | None = None) -> str:
    """WR14: open_guard | near_close | closed | active."""
    from trading.exit_policy import in_open_guard
    from utils.market_hours import is_market_open
    from utils.settings import get_portfolio_advisor

    now = now or datetime.now()
    if not is_market_open():
        return "closed"
    if bool(_pos_cfg().get("exec_respect_open_guard", True)) and in_open_guard(now):
        return "open_guard"
    raw = str(get_portfolio_advisor().get("soft_exit_near_close_from", "14:40") or "14:40")
    try:
        hh, mm = raw.split(":")
        if (now.hour, now.minute) >= (int(hh), int(mm)):
            return "near_close"
    except ValueError:
        pass
    return "active"


def soft_exit_allowed_by_session(kind: str, *, phase: str | None = None) -> bool:
    """WR14: open_guard 때는 손절·방어선계만 시드. 장외 시드는 offer 쪽에서 처리."""
    phase = phase or session_phase()
    if phase == "open_guard" and bool(_pos_cfg().get("exec_respect_open_guard", True)):
        return kind in (FULL_STOP, MISSED_STOP_EXIT)
    return True


def soft_exit_closed_mode() -> str:
    """off | advisory — 장외 soft-exit 동작."""
    from utils.settings import get_portfolio_advisor

    mode = str(get_portfolio_advisor().get("soft_exit_when_closed", "off") or "off").lower()
    return mode if mode in ("off", "advisory") else "off"


def soft_exit_in_exec_window(kind: str, *, price: int, state_row: dict | None) -> bool:
    """WR12+WR17: REBOUND/MISSED 실행 창 · 반등 approach dwell."""
    if not bool(_pos_cfg().get("exec_window_enabled", True)):
        return True
    row = state_row or {}
    if kind == REBOUND_EXIT:
        rebound = int(row.get("rebound") or 0)
        if rebound <= 0:
            return True  # 목표가 없으면 기존대로 시드
        if bool(row.get("rebound_hit")) or price >= rebound:
            return True  # hard touch 즉시
        if not rebound_in_window(price, rebound):
            return False
        # WR17: approach 내 dwell
        if bool(_pos_cfg().get("pulse_rebound_dwell", True)):
            return rebound_dwell_ready(str(row.get("near_rebound_since") or ""))
        return True
    if kind == MISSED_STOP_EXIT:
        floor = int(row.get("final_floor") or 0)
        if floor <= 0:
            return True
        if price >= floor:
            return False  # 아직 방어선 위
        return floor_confirm_ready(str(row.get("below_floor_since") or ""))
    return True


def tape_confirm_ok(
    kind: str,
    *,
    change_pct: float | None,
    volume_ratio: float | None,
    in_exec_window: bool = False,
) -> tuple[bool, str]:
    """WR13: 중위 액션 soft-exit 테이프 확인. returns (ok, note)."""
    from utils.settings import get_portfolio_advisor, get_entry_guard

    if kind in _CRITICAL_KINDS:
        return True, "임계"
    if kind not in _TAPE_GATE_KINDS:
        return True, ""
    cfg = get_portfolio_advisor()
    if not bool(cfg.get("soft_exit_tape_confirm", True)):
        return True, "테이프off"
    if in_exec_window:
        return True, "실행창"
    eg = get_entry_guard()
    need_vol = float(cfg.get("soft_exit_volume_burst_ratio", eg.get("volume_burst_ratio", 1.2)))
    need_chg = float(cfg.get("soft_exit_min_change_pct", 0.8))
    fail_open = bool(cfg.get("soft_exit_tape_fail_open", False))
    vol_ok = volume_ratio is not None and volume_ratio >= need_vol
    # 매도/축소 계열은 하락 등락, 익절/트레일은 상승·절댓값
    if kind in (PARTIAL_TAKE, TRAIL_PROTECT, FULL_TAKE):
        chg_ok = change_pct is not None and abs(change_pct) >= need_chg
    else:
        chg_ok = change_pct is not None and change_pct <= -need_chg
    if vol_ok or chg_ok:
        bits = []
        if vol_ok:
            bits.append(f"거래량{volume_ratio:.2f}x")
        if chg_ok:
            bits.append(f"등락{change_pct:+.1f}%")
        return True, "·".join(bits)
    if volume_ratio is None and change_pct is None:
        return (True, "시세미확인") if fail_open else (False, "시세미확인")
    return False, f"테이프보류(vol={volume_ratio if volume_ratio is not None else '-'} chg={change_pct})"


def estimate_volume_ratio(minutes: list[dict] | None) -> float | None:
    """당일 분봉 기준 최근5분 / 평균5분."""
    if not minutes or len(minutes) < 10:
        return None
    total = sum(m.get("volume", 0) for m in minutes)
    recent = sum(m.get("volume", 0) for m in minutes[-5:])
    base = total / len(minutes) * 5
    if base <= 0:
        return None
    return recent / base


def near_close_urgency_boost(tier: int, *, phase: str | None = None) -> int:
    """WR14: near_close 이면 tier 1단계 상향(숫자 감소)."""
    if (phase or session_phase()) != "near_close":
        return tier
    return max(0, int(tier) - 1)


# ---------------------------------------------------------------------------
# WR15 freshness · WR16 escalate · WR17 dwell
# ---------------------------------------------------------------------------

_PROFIT_KINDS = frozenset({PARTIAL_TAKE, TRAIL_PROTECT, FULL_TAKE})
_CRITICAL_SOFT = frozenset({FULL_STOP, MISSED_STOP_EXIT, FULL_TAKE})


def soft_exit_is_profit_kind(kind: str, tag: str = "") -> bool:
    if kind in _PROFIT_KINDS:
        return True
    if kind in (FULL_STOP, MISSED_STOP_EXIT, REDUCE, STAGNANT_EXIT, REBOUND_EXIT):
        return False
    return tag in ("[익절]", "[잔량보호]")


def soft_exit_freshness_reason(
    *,
    kind: str,
    tag: str,
    seed_price: int,
    live_price: int,
    invalidate_pct: float,
) -> str:
    """WR15: 시드가 대비 무효 사유(빈=유효)."""
    snap = int(seed_price or 0)
    live = int(live_price or 0)
    if invalidate_pct <= 0 or snap <= 0 or live <= 0:
        return ""
    if soft_exit_is_profit_kind(kind, tag):
        drop = (snap - live) / snap * 100.0
        if drop >= invalidate_pct:
            return f"익절되돌림 {drop:.1f}%≥{invalidate_pct:g}% ({snap:,}→{live:,})"
        return ""
    recovery = (live - snap) / snap * 100.0
    if recovery >= invalidate_pct:
        return f"손절/축소반등 {recovery:.1f}%≥{invalidate_pct:g}% ({snap:,}→{live:,})"
    return ""


def soft_exit_age_stale(kind: str, age_sec: float, max_age_sec: float) -> bool:
    """WR15: 중위만 TTL STALE. 임계는 유지."""
    if max_age_sec <= 0 or age_sec <= max_age_sec:
        return False
    return kind not in _CRITICAL_SOFT


def rebound_dwell_ready(
    near_since: str,
    *,
    now: datetime | None = None,
    confirm_sec: float | None = None,
) -> bool:
    """WR17: 반등 approach 체류 확인 — floor_confirm_ready 와 동일 형태."""
    if confirm_sec is None:
        confirm_sec = float(_pos_cfg().get("rebound_approach_confirm_sec", 30))
    return floor_confirm_ready(near_since, now=now, confirm_sec=confirm_sec)


def pulse_timer_ready(since: str, confirm_sec: float, *, now: datetime | None = None) -> bool:
    """WR17: partial/trail 펄스 confirm."""
    return floor_confirm_ready(since, now=now, confirm_sec=confirm_sec)


# ---------------------------------------------------------------------------
# WR18 size ladder · WR20 score conflict
# ---------------------------------------------------------------------------

_SIZE_FULL = frozenset({FULL_STOP, MISSED_STOP_EXIT, FULL_TAKE})
_SCORE_MID = frozenset({REDUCE, STAGNANT_EXIT})


def soft_exit_size_hint(
    kind: str,
    held_qty: int,
    *,
    partial_stage: int = 0,
    rules=None,
    stage_boost: float | None = None,
    concentration: bool = False,
) -> tuple[float, int, str]:
    """WR18: (ratio, sell_qty, note). held_qty≤0 이면 qty=0."""
    from trading.position_action import ActionRules
    from utils.settings import get_portfolio_advisor, get_position_action

    r = rules or ActionRules.from_settings()
    pacfg = get_position_action()
    cfg = get_portfolio_advisor()
    if stage_boost is None:
        try:
            stage_boost = float(cfg.get("soft_exit_stage_boost", 0.25))
        except (TypeError, ValueError):
            stage_boost = 0.25
    trail_r = float(pacfg.get("trail_protect_ratio", 0.5))
    conc_r = float(pacfg.get("concentration_sell_ratio", r.partial_sell_ratio))
    if kind in _SIZE_FULL:
        ratio = 1.0
    elif kind == PARTIAL_TAKE:
        ratio = float(r.partial_sell_ratio)
        stage = max(0, int(partial_stage or 0))
        if stage >= 1:
            ratio = min(1.0, ratio + stage * float(stage_boost))
    elif kind == TRAIL_PROTECT:
        ratio = trail_r
    elif kind == REBOUND_EXIT:
        ratio = float(r.rebound_exit_ratio)
    elif kind == REDUCE:
        ratio = conc_r if concentration else float(r.partial_sell_ratio)
    elif kind == STAGNANT_EXIT:
        ratio = float(r.partial_sell_ratio)
    else:
        ratio = float(r.partial_sell_ratio)
    ratio = max(0.0, min(1.0, ratio))
    qty = int(held_qty or 0)
    if qty <= 0:
        return ratio, 0, f"{ratio:.0%}"
    if ratio >= 0.999:
        sell = qty
    else:
        sell = max(1, int(round(qty * ratio)))
        sell = min(sell, qty)
    return ratio, sell, f"{sell}주({ratio:.0%})"


def soft_exit_score_gate(
    kind: str,
    score: int | None,
    *,
    reason: str = "",
    hold_score: int | None = None,
    collapse_max: int | None = None,
) -> tuple[bool, str, int]:
    """WR20: (allow_seed, note, urgency_escalate).

    mid-tier + 고점수 → 시드 억제. 붕괴 점수 → escalate 1.
    비중(concentration) 사유는 고점수여도 통과.
    """
    from trading.position_action import ActionRules

    if kind not in _SCORE_MID:
        return True, "", 0
    if "비중" in (reason or ""):
        return True, "", 0
    r = ActionRules.from_settings()
    hold = int(hold_score if hold_score is not None else r.hold_score)
    collapse = int(collapse_max if collapse_max is not None else r.collapse_max_score)
    if score is None:
        return True, "", 0
    if int(score) >= hold:
        return False, f"SCORE_HOLD({score}≥{hold})", 0
    if int(score) <= collapse:
        return True, f"SCORE_COLLAPSE({score}≤{collapse})", 1
    return True, "", 0
