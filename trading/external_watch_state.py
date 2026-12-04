"""타사 계좌(watch real) 리스크 상태 — anal 확정 floor·액션을 persist 하고 eval 시 펄스.

자동 주문·auto_stop 편입 없음. TEMPORAL_EXIT 없음.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path

from trading.position_action import (
    FULL_STOP,
    FULL_TAKE,
    MISSED_STOP_EXIT,
    PARTIAL_TAKE,
    TRAIL_PROTECT,
    ActionRules,
)

_FILE = Path(__file__).resolve().parent.parent / "config" / "data" / "external_watch_state.json"
_lock = threading.RLock()

SELL_ALERT_KINDS = frozenset({FULL_STOP, MISSED_STOP_EXIT})


def _empty() -> dict:
    return {"version": 1, "accounts": {}}


def _load() -> dict:
    if not _FILE.is_file():
        return _empty()
    try:
        data = json.loads(_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty()
    if not isinstance(data, dict):
        return _empty()
    data.setdefault("accounts", {})
    return data


def _save(data: dict) -> None:
    _FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, _FILE)


def upsert_from_analysis(analysis) -> None:
    """anal 종료 시 계좌×종목 상태 저장 (peak_pnl·partial_stage 유지)."""
    pf = analysis.portfolio
    account = getattr(pf, "account", "") or ""
    if not account:
        return
    now = datetime.now().isoformat(timespec="seconds")
    prev = get_account_state(account)
    rows: dict[str, dict] = {}
    for r in analysis.rows:
        p = r.position
        code = p.holding.code
        g = r.missed_guide
        old = prev.get(code) or {}
        ret = round(float(p.return_pct), 2)
        try:
            old_peak = float(old.get("peak_pnl_pct")) if old.get("peak_pnl_pct") is not None else ret
        except (TypeError, ValueError):
            old_peak = ret
        peak = max(old_peak, ret)
        # WR12: anal upsert 시 펄스 플래그·타이머 보존 (재설정으로 중복 알림 방지)
        rows[code] = {
            "name": p.holding.name or code,
            "action": r.action.kind,
            "action_label": r.action.label,
            "pnl_pct": ret,
            "peak_pnl_pct": peak,
            "weight": round(r.weight_pct, 2),
            "score": r.total_score,
            "price": int(p.price),
            "final_floor": int(g.final_floor_price) if g else 0,
            "rebound": int(g.rebound_target_price) if g else 0,
            "partial_stage": int(old.get("partial_stage") or 0),
            "acked_tag": str(old.get("acked_tag") or ""),
            "acked_at": str(old.get("acked_at") or ""),
            "rebound_hit": bool(old.get("rebound_hit")),
            "below_floor": bool(old.get("below_floor")),
            "below_floor_since": str(old.get("below_floor_since") or ""),
            "near_rebound_since": str(old.get("near_rebound_since") or ""),
            "rebound_window_alerted": bool(old.get("rebound_window_alerted")),
            "partial_cross_since": str(old.get("partial_cross_since") or ""),
            "partial_alerted": bool(old.get("partial_alerted")),
            "trail_breach_since": str(old.get("trail_breach_since") or ""),
            "trail_alerted": bool(old.get("trail_alerted")),
            "soft_exit_ignored_count": int(old.get("soft_exit_ignored_count") or 0),
            "last_ignored_tag": str(old.get("last_ignored_tag") or ""),
            "last_ignored_at": str(old.get("last_ignored_at") or ""),
            "last_ignored_pnl": old.get("last_ignored_pnl"),
            "as_of": now,
        }
    with _lock:
        data = _load()
        data["accounts"][account] = {"updated_at": now, "items": rows}
        _save(data)


def update_high_water(account: str, positions: list) -> None:
    """WR8: eval 시세만으로 peak_pnl_pct 갱신."""
    if not account:
        return
    prev = get_account_state(account)
    if not prev and not positions:
        return
    now = datetime.now().isoformat(timespec="seconds")
    changed = False
    for p in positions:
        if not getattr(p, "ok", False):
            continue
        code = p.holding.code
        ret = round(float(p.return_pct), 2)
        old = prev.get(code)
        if old is None:
            prev[code] = {
                "name": p.holding.name or code,
                "pnl_pct": ret,
                "peak_pnl_pct": ret,
                "price": int(p.price),
                "as_of": now,
            }
            changed = True
            continue
        try:
            peak = float(old.get("peak_pnl_pct") if old.get("peak_pnl_pct") is not None else ret)
        except (TypeError, ValueError):
            peak = ret
        new_peak = max(peak, ret)
        if new_peak != peak or float(old.get("pnl_pct") or 0) != ret:
            old["peak_pnl_pct"] = new_peak
            old["pnl_pct"] = ret
            old["price"] = int(p.price)
            old["as_of"] = now
            changed = True
    if not changed:
        return
    with _lock:
        data = _load()
        block = data.setdefault("accounts", {}).setdefault(account, {})
        block["items"] = prev
        block["updated_at"] = now
        _save(data)


def record_soft_exit_acks(account: str, items: list) -> None:
    """WR9: y/번호 확인 시 partial_stage·acked_* 기록. WR16: ignore 카운터 클리어."""
    if not account or not items:
        return
    now = datetime.now().isoformat(timespec="seconds")
    prev = get_account_state(account)
    for it in items:
        code = getattr(it, "code", "") or ""
        if not code:
            continue
        row = prev.setdefault(code, {"name": getattr(it, "name", code)})
        tag = str(getattr(it, "tag", "") or "")
        row["acked_tag"] = tag
        row["acked_at"] = now
        # WR16: ack 시 동일 태그 ignore 리셋
        if str(row.get("last_ignored_tag") or "") == tag:
            row["soft_exit_ignored_count"] = 0
            row["last_ignored_tag"] = ""
            row["last_ignored_at"] = ""
        if tag in ("[익절]",) or "부분" in str(getattr(it, "bullet", "") or ""):
            row["partial_stage"] = int(row.get("partial_stage") or 0) + 1
        elif getattr(it, "action_kind", "") in (PARTIAL_TAKE, TRAIL_PROTECT):
            row["partial_stage"] = int(row.get("partial_stage") or 0) + 1
        prev[code] = row
    with _lock:
        data = _load()
        block = data.setdefault("accounts", {}).setdefault(account, {})
        block["items"] = prev
        block["updated_at"] = now
        _save(data)


def record_soft_exit_ignore(account: str, items: list, *, reason: str = "timeout") -> None:
    """WR16: 만료/취소 시 ignore 카운트·pnl 기록."""
    if not account or not items:
        return
    now = datetime.now().isoformat(timespec="seconds")
    prev = get_account_state(account)
    for it in items:
        code = getattr(it, "code", "") or ""
        if not code:
            continue
        row = prev.setdefault(code, {"name": getattr(it, "name", code)})
        tag = str(getattr(it, "tag", "") or "")
        if str(row.get("last_ignored_tag") or "") == tag:
            row["soft_exit_ignored_count"] = int(row.get("soft_exit_ignored_count") or 0) + 1
        else:
            row["soft_exit_ignored_count"] = 1
        row["last_ignored_tag"] = tag
        row["last_ignored_at"] = now
        row["last_ignored_pnl"] = float(getattr(it, "pnl_pct", 0) or 0)
        row["last_ignore_reason"] = reason
        prev[code] = row
    with _lock:
        data = _load()
        block = data.setdefault("accounts", {}).setdefault(account, {})
        block["items"] = prev
        block["updated_at"] = now
        _save(data)


def soft_exit_reoffer_gate(
    row: dict,
    *,
    tag: str,
    kind: str,
    pnl_pct: float,
    cfg: dict | None = None,
) -> tuple[bool, str]:
    """WR16: (allow_reoffer, escalate_note). cooldown 중·미악화면 False."""
    from utils.settings import get_portfolio_advisor
    from trading.position_action import FULL_STOP, MISSED_STOP_EXIT

    cfg = cfg or get_portfolio_advisor()
    if not bool(cfg.get("soft_exit_escalate_enabled", True)):
        return True, ""
    if str(row.get("last_ignored_tag") or "") != tag:
        return True, ""
    count = int(row.get("soft_exit_ignored_count") or 0)
    if count <= 0:
        return True, ""
    raw = str(row.get("last_ignored_at") or "")
    try:
        ignored_at = datetime.fromisoformat(raw) if raw else None
    except ValueError:
        ignored_at = None
    critical = kind in (FULL_STOP, MISSED_STOP_EXIT)
    cool_min = float(
        cfg.get("soft_exit_critical_cooldown_min", 10)
        if critical
        else cfg.get("soft_exit_reoffer_cooldown_min", 30)
    )
    worsen = float(cfg.get("soft_exit_worsen_pct", 1.0))
    try:
        last_pnl = float(row.get("last_ignored_pnl"))
    except (TypeError, ValueError):
        last_pnl = pnl_pct
    worsened = (pnl_pct - last_pnl) <= -worsen
    in_cooldown = False
    if ignored_at is not None:
        elapsed_min = (datetime.now() - ignored_at).total_seconds() / 60.0
        in_cooldown = elapsed_min < cool_min
    if in_cooldown and not worsened:
        return False, ""
    after = int(cfg.get("soft_exit_escalate_after", 1))
    if count >= after:
        return True, f"재촉구×{count}"
    return True, ""


def is_soft_exit_suppressed(account: str, code: str, tag: str, *, hours: int = 24) -> bool:
    """동일 태그 soft-exit 가 최근 ack 되었으면 True."""
    if hours <= 0:
        return False
    row = get_account_state(account).get(code) or {}
    if str(row.get("acked_tag") or "") != tag:
        return False
    raw = str(row.get("acked_at") or "")
    if not raw:
        return False
    try:
        acked = datetime.fromisoformat(raw)
    except ValueError:
        return False
    return (datetime.now() - acked).total_seconds() < hours * 3600


def get_account_state(account: str) -> dict[str, dict]:
    with _lock:
        block = (_load().get("accounts") or {}).get(account) or {}
        items = block.get("items") or {}
        return dict(items) if isinstance(items, dict) else {}


def diff_risk_alerts(
    account: str,
    *,
    positions: list,
    weight_fn,
    action_by_code: dict[str, object] | None = None,
    rules: ActionRules | None = None,
) -> list[str]:
    """시세 스냅샷 기준 변경분 알림 문구. positions: PositionEval 목록."""
    rules = rules or ActionRules.from_settings()
    prev = get_account_state(account)
    alerts: list[str] = []
    seen: set[str] = set()

    from utils.settings import get_position_action
    from trading.watch_real_rules import (
        floor_confirm_ready,
        pulse_timer_ready,
        rebound_dwell_ready,
        rebound_in_window,
        session_phase,
    )

    pacfg = get_position_action()
    phase = session_phase()
    open_guard = phase == "open_guard" and bool(pacfg.get("exec_respect_open_guard", True))
    partial_sec = float(pacfg.get("pulse_partial_confirm_sec", 15))
    trail_sec = float(pacfg.get("pulse_trail_confirm_sec", 15))

    for p in positions:
        if not getattr(p, "ok", False):
            continue
        code = p.holding.code
        seen.add(code)
        name = p.holding.name or code
        ret = float(p.return_pct)
        price = int(p.price)
        old = prev.get(code) or {}
        old_action = str(old.get("action") or "")
        floor = int(old.get("final_floor") or 0)

        # 익절선 최초 돌파
        if ret >= rules.take_profit_pct and old_action != FULL_TAKE:
            if not old or float(old.get("pnl_pct") or -999) < rules.take_profit_pct:
                alerts.append(f"[익절선] {name}({code}) {ret:+.1f}% ≥ +{rules.take_profit_pct:g}%")

        # WR11+WR17: 부분익절선 — confirm_sec 체류 후 펄스
        if bool(pacfg.get("pulse_partial_cross", True)) and not open_guard:
            partial = float(rules.partial_take_pct)
            above = ret >= partial
            since = str(old.get("partial_cross_since") or "")
            if above and old_action != PARTIAL_TAKE:
                if partial_sec <= 0:
                    if not old or float(old.get("pnl_pct") or -999) < partial:
                        if not bool(old.get("partial_alerted")):
                            alerts.append(f"[부분익절] {name}({code}) {ret:+.1f}% ≥ +{partial:g}%")
                elif since and pulse_timer_ready(since, partial_sec) and not bool(old.get("partial_alerted")):
                    alerts.append(
                        f"[부분익절] {name}({code}) {ret:+.1f}% ≥ +{partial:g}% (지속≥{partial_sec:g}s)"
                    )

        # WR8+WR17: 트레일 반납 — confirm 체류
        if bool(pacfg.get("trail_pulse", True)) and not open_guard:
            try:
                peak = float(old.get("peak_pnl_pct")) if old.get("peak_pnl_pct") is not None else None
            except (TypeError, ValueError):
                peak = None
            min_peak = float(pacfg.get("trail_pulse_min_peak_pct", rules.partial_take_pct))
            if peak is not None and peak >= min_peak:
                from trading.exit_policy import trail_gap_pct

                gap = trail_gap_pct(peak, 2.0)
                breached = ret <= peak - gap
                since = str(old.get("trail_breach_since") or "")
                if breached:
                    if trail_sec <= 0:
                        if float(old.get("pnl_pct") or peak) > peak - gap and not bool(old.get("trail_alerted")):
                            alerts.append(
                                f"[트레일] {name}({code}) 고점 {peak:+.1f}% → {ret:+.1f}% (반납 ≥{gap:.1f}%p)"
                            )
                    elif since and pulse_timer_ready(since, trail_sec) and not bool(old.get("trail_alerted")):
                        alerts.append(
                            f"[트레일] {name}({code}) 고점 {peak:+.1f}% → {ret:+.1f}% "
                            f"(반납 ≥{gap:.1f}%p · 지속≥{trail_sec:g}s)"
                        )

        # WR11/WR12/WR17: 반등 — hard touch 즉시 · approach 는 dwell 후
        if bool(pacfg.get("pulse_rebound_hit", True)) and not open_guard:
            rebound = int(old.get("rebound") or 0)
            if rebound > 0:
                hit = price >= rebound
                near = rebound_in_window(price, rebound) if bool(pacfg.get("exec_window_enabled", True)) else hit
                if hit and not bool(old.get("rebound_hit")):
                    alerts.append(f"[반등목표] {name}({code}) {price:,}원 ≥ {rebound:,}원")
                elif near and not hit and not bool(old.get("rebound_hit")):
                    since = str(old.get("near_rebound_since") or "")
                    use_dwell = bool(pacfg.get("pulse_rebound_dwell", True))
                    if use_dwell:
                        if since and rebound_dwell_ready(since) and not bool(old.get("rebound_window_alerted")):
                            alerts.append(
                                f"[반등창] {name}({code}) {price:,}원 · 목표가 {rebound:,}원 approach확정"
                            )
                    elif not since:
                        alerts.append(
                            f"[반등창] {name}({code}) {price:,}원 · 목표가 {rebound:,}원 approach"
                        )

        # 골든타임 신규 진입
        in_golden = rules.missed_stop_pct < ret <= rules.hard_stop_pct
        was_golden = False
        if old:
            op = float(old.get("pnl_pct") or 0)
            was_golden = rules.missed_stop_pct < op <= rules.hard_stop_pct
        if in_golden and not was_golden:
            alerts.append(f"[골든타임] {name}({code}) {ret:+.1f}% (손절 {rules.hard_stop_pct:g}% 이내)")

        # 액션 악화 (보유→전량손절 등) — open_guard 시 손절계만
        act = action_by_code.get(code) if action_by_code else None
        kind = getattr(act, "kind", None) if act is not None else None
        if kind in SELL_ALERT_KINDS and old_action not in SELL_ALERT_KINDS:
            label = getattr(act, "label", kind)
            alerts.append(f"[액션악화] {name}({code}) → {label} ({ret:+.1f}%)")
        if kind == TRAIL_PROTECT and old_action != TRAIL_PROTECT and not open_guard:
            alerts.append(f"[잔량보호] {name}({code}) → 트레일 보호 ({ret:+.1f}%)")

        # WR12: 방어선 이탈 — confirm_sec 경과 후 1회 펄스 (mark 가 since 기록)
        if floor > 0 and price > 0 and price < floor:
            since = str(old.get("below_floor_since") or "")
            need_confirm = bool(pacfg.get("pulse_floor_confirm", True)) and bool(
                pacfg.get("exec_window_enabled", True)
            )
            if need_confirm:
                if since and floor_confirm_ready(since) and not bool(old.get("floor_confirmed_alerted")):
                    alerts.append(
                        f"[방어선확인] {name}({code}) {price:,}원 < floor {floor:,}원 (지속≥confirm)"
                    )
            elif not bool(old.get("below_floor")):
                alerts.append(f"[방어선] {name}({code}) {price:,}원 < floor {floor:,}원")

    if alerts:
        alerts.insert(0, f"[세션] {phase}")
    return alerts[:13]


def mark_floor_breaches(account: str, positions: list) -> None:
    """eval 후 floor/반등/부분/트레일 타이머(WR12·WR17)를 state 에 반영."""
    from trading.position_action import ActionRules
    from trading.watch_real_rules import (
        floor_confirm_ready,
        pulse_timer_ready,
        rebound_dwell_ready,
        rebound_in_window,
    )
    from utils.settings import get_position_action

    prev = get_account_state(account)
    if not prev and not positions:
        return
    # 신규 종목도 타이머 기록을 위해 prev 없으면 positions 기준으로 생성
    if not prev:
        prev = {}
    now = datetime.now().isoformat(timespec="seconds")
    pacfg = get_position_action()
    rules = ActionRules.from_settings()
    partial_line = float(rules.partial_take_pct)
    partial_sec = float(pacfg.get("pulse_partial_confirm_sec", 15))
    trail_sec = float(pacfg.get("pulse_trail_confirm_sec", 15))
    changed = False
    by_code = {p.holding.code: p for p in positions if getattr(p, "ok", False)}
    # ensure rows for evaluated codes
    for code, p in by_code.items():
        if code not in prev:
            prev[code] = {"name": p.holding.name or code, "pnl_pct": float(p.return_pct)}
            changed = True
    for code, old in list(prev.items()):
        floor = int(old.get("final_floor") or 0)
        rebound = int(old.get("rebound") or 0)
        p = by_code.get(code)
        price = int(p.price) if p else 0
        ret = float(p.return_pct) if p else float(old.get("pnl_pct") or 0)
        below = bool(p and floor > 0 and price < floor)
        if below:
            if not str(old.get("below_floor_since") or ""):
                old["below_floor_since"] = now
                changed = True
            if floor_confirm_ready(str(old.get("below_floor_since") or "")):
                if not bool(old.get("below_floor")):
                    old["below_floor"] = True
                    old["floor_confirmed_alerted"] = True
                    old["as_of"] = now
                    changed = True
        else:
            if bool(old.get("below_floor")) or str(old.get("below_floor_since") or ""):
                old["below_floor"] = False
                old["below_floor_since"] = ""
                old["floor_confirmed_alerted"] = False
                old["as_of"] = now
                changed = True
        hit = bool(p and rebound > 0 and price >= rebound)
        near = bool(p and rebound > 0 and rebound_in_window(price, rebound))
        if hit and not bool(old.get("rebound_hit")):
            old["rebound_hit"] = True
            old["near_rebound_since"] = old.get("near_rebound_since") or now
            if rebound_dwell_ready(str(old.get("near_rebound_since") or "")):
                old["rebound_window_alerted"] = True
            old["as_of"] = now
            changed = True
        elif near and not hit:
            if not str(old.get("near_rebound_since") or ""):
                old["near_rebound_since"] = now
                old["as_of"] = now
                changed = True
            elif rebound_dwell_ready(str(old.get("near_rebound_since") or "")):
                if not bool(old.get("rebound_window_alerted")):
                    old["rebound_window_alerted"] = True
                    old["as_of"] = now
                    changed = True
        elif not near and not hit and (
            str(old.get("near_rebound_since") or "") or bool(old.get("rebound_window_alerted"))
        ):
            old["near_rebound_since"] = ""
            old["rebound_window_alerted"] = False
            old["as_of"] = now
            changed = True
        # WR17 partial/trail timers
        if p and ret >= partial_line:
            if not str(old.get("partial_cross_since") or ""):
                old["partial_cross_since"] = now
                changed = True
            elif partial_sec > 0 and pulse_timer_ready(str(old["partial_cross_since"]), partial_sec):
                if not bool(old.get("partial_alerted")):
                    old["partial_alerted"] = True
                    changed = True
        else:
            if str(old.get("partial_cross_since") or "") or bool(old.get("partial_alerted")):
                old["partial_cross_since"] = ""
                old["partial_alerted"] = False
                changed = True
        try:
            peak = float(old.get("peak_pnl_pct")) if old.get("peak_pnl_pct") is not None else None
        except (TypeError, ValueError):
            peak = None
        min_peak = float(pacfg.get("trail_pulse_min_peak_pct", partial_line))
        trail_on = False
        if p and peak is not None and peak >= min_peak:
            from trading.exit_policy import trail_gap_pct

            gap = trail_gap_pct(peak, 2.0)
            trail_on = ret <= peak - gap
        if trail_on:
            if not str(old.get("trail_breach_since") or ""):
                old["trail_breach_since"] = now
                changed = True
            elif trail_sec > 0 and pulse_timer_ready(str(old["trail_breach_since"]), trail_sec):
                if not bool(old.get("trail_alerted")):
                    old["trail_alerted"] = True
                    changed = True
        else:
            if str(old.get("trail_breach_since") or "") or bool(old.get("trail_alerted")):
                old["trail_breach_since"] = ""
                old["trail_alerted"] = False
                changed = True
        prev[code] = old
    if not changed:
        return
    with _lock:
        data = _load()
        block = data.setdefault("accounts", {}).setdefault(account, {})
        block["items"] = prev
        block["updated_at"] = now
        _save(data)


def format_pulse(account: str, alerts: list[str]) -> str:
    if not alerts:
        return ""
    lines = [f"[{account}] 리스크 펄스 {len(alerts)}건", *[f"* {a}" for a in alerts]]
    return "\n".join(lines)
