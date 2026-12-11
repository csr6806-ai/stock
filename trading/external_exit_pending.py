"""watch real anal — 소프트 청산 체크리스트 (주문 없음 · HTS 리마인더).

규칙 액션 시드(WR5) + AI bullets 의 [매도]/[놓침청산]/[비중축소]/[반등탈출]/[익절]
을 보유 종목에 매칭해 텔레그램 y/번호 확인만 받는다. 키움·한투 주문 API 호출 금지.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from trading.position_action import (
    FULL_STOP,
    FULL_TAKE,
    MISSED_STOP_EXIT,
    PARTIAL_TAKE,
    REDUCE,
    REBOUND_EXIT,
    STAGNANT_EXIT,
    TRAIL_PROTECT,
)

EXIT_TAGS = ("[매도]", "[놓침청산]", "[비중축소]", "[반등탈출]", "[익절]", "[정체]", "[잔량보호]")

_ACTION_TAG = {
    FULL_STOP: "[매도]",
    MISSED_STOP_EXIT: "[놓침청산]",
    REDUCE: "[비중축소]",
    STAGNANT_EXIT: "[정체]",
    REBOUND_EXIT: "[반등탈출]",
    FULL_TAKE: "[익절]",
    PARTIAL_TAKE: "[익절]",
    TRAIL_PROTECT: "[잔량보호]",
}

_TAG_URGENCY = {
    "[매도]": 0,
    "[놓침청산]": 0,
    "[익절]": 1,
    "[잔량보호]": 2,
    "[반등탈출]": 2,
    "[비중축소]": 2,
    "[정체]": 3,
}

_lock = threading.Lock()
_pending: SoftExitPending | None = None
_expires = 0.0
_token = 0
_timer: threading.Timer | None = None


@dataclass
class SoftExitItem:
    code: str
    name: str
    tag: str
    bullet: str
    pnl_pct: float = 0.0
    rank_note: str = ""  # WR1 Gemini / WR5 urgency 근거
    urgency_tier: int = 4
    action_kind: str = ""
    seed_price: int = 0  # WR15
    seeded_at: float = 0.0  # WR15 epoch sec
    held_qty: int = 0  # WR18
    suggest_ratio: float = 0.0  # WR18
    suggest_qty: int = 0  # WR18
    weight_pct: float = 0.0  # WR18/19
    size_note: str = ""  # WR18 표시용
    score_note: str = ""  # WR20
    urgency_boost: int = 0  # WR20 SCORE_COLLAPSE

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})"

    @property
    def budget_weight(self) -> float:
        """WR19: 이번 시드가 소모하는 평가비중(비율×보유비중)."""
        ratio = self.suggest_ratio if self.suggest_ratio > 0 else 1.0
        return max(0.0, float(self.weight_pct or 0.0) * ratio)


@dataclass
class SoftExitPending:
    account: str
    items: list[SoftExitItem] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    budget_used_pct: float = 0.0  # WR19
    budget_cap_pct: float = 0.0  # WR19

    @property
    def empty(self) -> bool:
        return not self.items


def seed_soft_exits_from_actions(analysis) -> list[SoftExitItem]:
    """기계적 액션 → SoftExitItem (Gemini 불필요).

    WR9 ack suppress · WR12 실행창 · WR13 테이프 · WR14 세션 · WR18 규모 · WR20 점수게이트.
    """
    from trading.external_watch_state import (
        get_account_state,
        is_soft_exit_suppressed,
        soft_exit_reoffer_gate,
    )
    from trading.watch_real_rules import (
        soft_exit_allowed_by_session,
        soft_exit_in_exec_window,
        soft_exit_score_gate,
        soft_exit_size_hint,
        tape_confirm_ok,
        estimate_volume_ratio,
        session_phase,
    )
    from utils.settings import get_portfolio_advisor

    cfg = get_portfolio_advisor()
    hours = int(cfg.get("soft_exit_suppress_hours", 24) or 0)
    account = getattr(getattr(analysis, "portfolio", None), "account", "") or ""
    use_suppress = bool(cfg.get("soft_exit_ack_state", True)) and hours > 0
    size_on = bool(cfg.get("soft_exit_size_hint", True))
    score_on = bool(cfg.get("soft_exit_score_gate", True))
    rules = getattr(analysis, "rules", None)
    state = get_account_state(account) if account else {}
    phase = session_phase()
    now_ts = time.time()
    out: list[SoftExitItem] = []
    for r in getattr(analysis, "rows", None) or []:
        kind = getattr(getattr(r, "action", None), "kind", "") or ""
        tag = _ACTION_TAG.get(kind)
        if not tag:
            continue
        if not soft_exit_allowed_by_session(kind, phase=phase):
            continue
        p = r.position
        h = p.holding
        if use_suppress and is_soft_exit_suppressed(account, h.code, tag, hours=hours):
            continue
        row = state.get(h.code) or {}
        price = int(getattr(p, "price", 0) or 0)
        pnl = float(p.return_pct)
        reason = getattr(r.action, "reason", "") or getattr(r.action, "label", kind)
        # WR20: 점수↔액션 충돌
        score_note = ""
        urg_boost = 0
        if score_on:
            allow_sc, score_note, urg_boost = soft_exit_score_gate(
                kind, getattr(r, "total_score", None), reason=reason
            )
            if not allow_sc:
                print(f"[soft-exit] score skip {h.code} {kind}: {score_note}", flush=True)
                continue
        # WR16: ignore 쿨다운 / 재촉구
        allow, esc_note = soft_exit_reoffer_gate(
            row, tag=tag, kind=kind, pnl_pct=pnl, cfg=cfg
        )
        if not allow:
            print(f"[soft-exit] reoffer cooldown {h.code} {tag}", flush=True)
            continue
        in_window = soft_exit_in_exec_window(kind, price=price, state_row=row)
        if kind in (REBOUND_EXIT, MISSED_STOP_EXIT) and not in_window:
            continue
        change_pct = getattr(p, "change_pct", None)
        try:
            change_pct = float(change_pct) if change_pct is not None else None
        except (TypeError, ValueError):
            change_pct = None
        vol_ratio = estimate_volume_ratio(getattr(p, "minutes", None))
        # WR12 실행창 안이면 테이프 면제 (반등·방어선만)
        window_bypass = kind in (REBOUND_EXIT, MISSED_STOP_EXIT) and in_window
        tape_ok, tape_note = tape_confirm_ok(
            kind,
            change_pct=change_pct,
            volume_ratio=vol_ratio,
            in_exec_window=window_bypass,
        )
        if not tape_ok:
            print(f"[soft-exit] tape skip {h.code} {kind}: {tape_note}", flush=True)
            continue
        note = f" · {tape_note}" if tape_note else ""
        win_note = ""
        if kind == REBOUND_EXIT and in_window:
            win_note = " · 창열림"
        elif kind == MISSED_STOP_EXIT and in_window:
            win_note = " · 방어선확인"
        if esc_note:
            note += f" · {esc_note}"
        if score_note:
            note += f" · {score_note}"
        held_qty = int(getattr(h, "qty", 0) or 0)
        weight = float(getattr(r, "weight_pct", 0) or 0)
        stage = int(row.get("partial_stage") or 0)
        conc = "비중" in reason
        ratio, sell_qty, size_note = 0.0, 0, ""
        if size_on:
            ratio, sell_qty, size_note = soft_exit_size_hint(
                kind, held_qty, partial_stage=stage, rules=rules, concentration=conc
            )
            if size_note:
                note += f" · 권고 {size_note}"
        out.append(
            SoftExitItem(
                h.code,
                h.name or h.code,
                tag,
                f"{tag} {reason}{win_note}{note}"[:200],
                pnl,
                action_kind=kind,
                seed_price=price,
                seeded_at=now_ts,
                held_qty=held_qty,
                suggest_ratio=ratio,
                suggest_qty=sell_qty,
                weight_pct=weight,
                size_note=size_note,
                score_note=score_note,
                urgency_boost=urg_boost,
            )
        )
    return out


def extract_soft_exits(analysis) -> list[SoftExitItem]:
    """AdvisorResult bullets → SoftExitItem (보유명·코드 매칭)."""
    diagnosis = getattr(analysis, "diagnosis", None)
    bullets = list(getattr(diagnosis, "bullets", None) or [])
    if not bullets:
        return []
    rows = list(getattr(analysis, "rows", None) or [])
    catalog: list[tuple[str, str, float, str]] = []
    for r in rows:
        p = r.position
        h = p.holding
        kind = getattr(getattr(r, "action", None), "kind", "") or ""
        catalog.append((h.code, h.name or h.code, float(p.return_pct), kind))
    out: list[SoftExitItem] = []
    seen: set[str] = set()
    for bullet in bullets:
        text = str(bullet)
        tag = next((t for t in EXIT_TAGS if t in text), "")
        if not tag:
            continue
        matched = None
        for code, name, pnl, kind in catalog:
            if code in text or (name and name in text):
                matched = (code, name, pnl, kind)
                break
        if matched is None:
            continue
        code, name, pnl, kind = matched
        if code in seen:
            continue
        seen.add(code)
        out.append(SoftExitItem(code, name, tag, text, pnl, action_kind=kind))
    return out


def merge_soft_exits(ai_items: list[SoftExitItem], rule_items: list[SoftExitItem]) -> list[SoftExitItem]:
    """코드 중복 시 AI bullet 우선, 규칙 시드로 보강(규모·비중 필드 유지)."""
    by_code: dict[str, SoftExitItem] = {it.code: it for it in rule_items}
    for it in ai_items:
        prev = by_code.get(it.code)
        if prev is None:
            by_code[it.code] = it
            continue
        it.action_kind = it.action_kind or prev.action_kind
        if not it.held_qty and prev.held_qty:
            it.held_qty = prev.held_qty
            it.suggest_ratio = prev.suggest_ratio
            it.suggest_qty = prev.suggest_qty
            it.weight_pct = prev.weight_pct
            it.size_note = prev.size_note
        if not it.seed_price and prev.seed_price:
            it.seed_price = prev.seed_price
            it.seeded_at = prev.seeded_at
        if prev.urgency_boost and not it.urgency_boost:
            it.urgency_boost = prev.urgency_boost
        by_code[it.code] = it
    return list(by_code.values())


def soft_exit_urgency_tier(item: SoftExitItem, *, escalate: int = 0) -> int:
    """0=최우선 … 4=후순위. WR14 near_close · WR16 escalate · WR20 score 시 상향."""
    from trading.watch_real_rules import near_close_urgency_boost, session_phase

    kind = item.action_kind or ""
    if kind in (FULL_STOP, MISSED_STOP_EXIT):
        tier = 0
    elif kind == FULL_TAKE:
        tier = 1
    elif kind in (REBOUND_EXIT, REDUCE, PARTIAL_TAKE, TRAIL_PROTECT):
        tier = 2
    elif kind == STAGNANT_EXIT:
        tier = 3
    else:
        tier = _TAG_URGENCY.get(item.tag, 4)
    tier = near_close_urgency_boost(tier, phase=session_phase())
    boost = int(escalate or 0) + int(getattr(item, "urgency_boost", 0) or 0)
    if boost > 0:
        tier = max(0, tier - boost)
    return tier


def sort_soft_exit_urgency(items: list[SoftExitItem]) -> list[SoftExitItem]:
    """결정론적 긴급 정렬. 같은 티어 안에서는 수익률 낮은 순. WR16/WR20 재촉구 반영."""
    indexed = list(enumerate(items))
    for _, it in indexed:
        esc = 1 if "재촉구" in (it.bullet or "") else 0
        it.urgency_tier = soft_exit_urgency_tier(it, escalate=esc)
        if not it.rank_note or it.rank_note.startswith("U"):
            it.rank_note = f"U{it.urgency_tier}"
    indexed.sort(key=lambda t: (t[1].urgency_tier, t[1].pnl_pct, t[0]))
    return [it for _, it in indexed]


_BUDGET_CRITICAL = frozenset({FULL_STOP, MISSED_STOP_EXIT, FULL_TAKE})


def apply_soft_exit_budget(
    items: list[SoftExitItem], *, cap_pct: float | None = None
) -> tuple[list[SoftExitItem], float, float]:
    """WR19: 임계 우선 · 중위는 weight×ratio 누적 ≤ cap. returns (kept, used, cap).

    auto_sell.sell_budget_exempt_max_tier 와 동일 원칙: 절대/최후 손절·놓침청산은
    예산 상한과 무관하게 통과하고, 그 비용은 used 에 합산해 후순위 과다 청산을 막는다.
    """
    from utils.settings import get_portfolio_advisor

    cfg = get_portfolio_advisor()
    if not bool(cfg.get("soft_exit_budget_gate", True)):
        return items, 0.0, 0.0
    if cap_pct is None:
        try:
            cap_pct = float(cfg.get("soft_exit_budget_weight_pct", 35))
        except (TypeError, ValueError):
            cap_pct = 35.0
    cap = max(0.0, float(cap_pct))
    if cap <= 0:
        return items, 0.0, cap
    # portfolio_advisor 설정으로 긴급 예외 on/off (기본 on — auto_sell 과 정합)
    exempt_critical = bool(cfg.get("soft_exit_budget_exempt_critical", True))
    kept: list[SoftExitItem] = []
    used = 0.0
    for it in items:
        kind = it.action_kind or ""
        cost = it.budget_weight
        is_critical = kind in _BUDGET_CRITICAL or it.tag in ("[매도]", "[놓침청산]")
        if exempt_critical and is_critical:
            kept.append(it)
            used += cost
            continue
        if used + cost <= cap + 1e-9:
            kept.append(it)
            used += cost
        else:
            print(
                f"[soft-exit] budget defer {it.code} {it.tag} need={cost:.1f}% used={used:.1f}/{cap:g}%",
                flush=True,
            )
    return kept, used, cap


def filter_soft_exit_freshness(
    items: list[SoftExitItem],
    *,
    live_by_code: dict[str, int] | None = None,
    host: str | None = None,
    pending_created_at: float | None = None,
) -> tuple[list[SoftExitItem], list[str]]:
    """WR15: ack/노출 직전 freshness + TTL. (유효, 스킵메모)."""
    from trading.watch_real_rules import soft_exit_age_stale, soft_exit_freshness_reason
    from utils.settings import get_portfolio_advisor

    cfg = get_portfolio_advisor()
    if not bool(cfg.get("soft_exit_freshness", True)):
        return list(items), []
    invalidate_pct = float(cfg.get("soft_exit_invalidate_pct", 3.0))
    max_age = float(cfg.get("soft_exit_max_age_sec", 900))
    fail_open = bool(cfg.get("soft_exit_freshness_fail_open", True))
    age_base = pending_created_at or time.time()
    age_sec = max(0.0, time.time() - age_base)
    live_map = dict(live_by_code or {})
    kept: list[SoftExitItem] = []
    notes: list[str] = []
    for it in items:
        if soft_exit_age_stale(it.action_kind or "", age_sec, max_age):
            notes.append(f"{it.label}: STALE({int(age_sec)}s) 재anal 권고")
            continue
        live = int(live_map.get(it.code) or 0)
        if live <= 0 and host:
            try:
                from api.ka10001 import fn_ka10001

                info = fn_ka10001(host, it.code)
                raw = str(info.get("cur_prc") or "").replace(",", "").strip().lstrip("+-")
                live = int(float(raw)) if raw else 0
            except Exception as exc:
                print(f"[soft-exit] freshness quote {it.code}: {exc}", flush=True)
                live = 0
        if live <= 0:
            if fail_open:
                kept.append(it)
            else:
                notes.append(f"{it.label}: 시세미확인")
            continue
        reason = soft_exit_freshness_reason(
            kind=it.action_kind or "",
            tag=it.tag,
            seed_price=int(it.seed_price or 0),
            live_price=live,
            invalidate_pct=invalidate_pct,
        )
        if reason:
            notes.append(f"{it.label}: {reason}")
            print(f"[soft-exit] freshness skip {it.code}: {reason}", flush=True)
            continue
        kept.append(it)
    return kept, notes


def _cancel_timer() -> None:
    global _timer
    if _timer is not None:
        _timer.cancel()
        _timer = None


def set_pending(pending: SoftExitPending, timeout_sec: int) -> bool:
    global _pending, _expires, _token, _timer
    if pending.empty:
        return False
    with _lock:
        _cancel_timer()
        _pending = pending
        _expires = time.time() + timeout_sec
        _token += 1
        timer = threading.Timer(timeout_sec, _expire, args=(_token,))
        timer.daemon = True
        _timer = timer
        timer.start()
    return True


def _expire(token: int) -> None:
    global _pending
    with _lock:
        if token != _token:
            return
        expired = _pending
        _pending = None
        _cancel_timer()
    if expired and expired.items:
        try:
            from trading.external_watch_state import record_soft_exit_ignore

            record_soft_exit_ignore(expired.account, expired.items, reason="timeout")
        except Exception as exc:
            print(f"[soft-exit] expire ignore: {exc}", flush=True)


def has_pending() -> bool:
    with _lock:
        return bool(_pending and time.time() < _expires and _pending.items)


def pending_snapshot() -> SoftExitPending | None:
    with _lock:
        if not _pending or time.time() >= _expires:
            return None
        return SoftExitPending(_pending.account, list(_pending.items), _pending.created_at)


def take_pending() -> SoftExitPending | None:
    global _pending
    with _lock:
        if not _pending or time.time() >= _expires:
            return None
        cur, _pending = _pending, None
        _cancel_timer()
        return cur


def clear_pending(*, record_ignore: bool = False) -> SoftExitPending | None:
    """record_ignore=True 이면 WR16 n/취소 ignore 기록."""
    global _pending
    with _lock:
        cur, _pending = _pending, None
        _cancel_timer()
    if record_ignore and cur and cur.items:
        try:
            from trading.external_watch_state import record_soft_exit_ignore

            record_soft_exit_ignore(cur.account, cur.items, reason="cancel")
        except Exception as exc:
            print(f"[soft-exit] cancel ignore: {exc}", flush=True)
    return cur


def format_checklist(pending: SoftExitPending, timeout_sec: int) -> str:
    minutes = max(1, timeout_sec // 60)
    lines = [
        f"[{pending.account}] 소프트 청산 체크리스트 {len(pending.items)}건 (주문 없음)",
        "> y = 확인(HTS에서 직접 실행) · 번호 = 해당만 · n = 취소",
    ]
    if pending.budget_cap_pct > 0:
        lines.append(
            f"* 청산예산: {pending.budget_used_pct:.1f}/{pending.budget_cap_pct:g}%p (비중×권고비율)"
        )
    for idx, it in enumerate(pending.items, 1):
        rank = f" · 순위: {it.rank_note}" if it.rank_note else ""
        size = f" · 권고 {it.size_note}" if it.size_note else ""
        lines.append(f"{idx}. {it.tag} {it.label} {it.pnl_pct:+.1f}%{size} — {it.bullet}{rank}")
    lines.append(f"* {minutes}분 미입력 시 자동 취소 · 주문 API 호출 없음 (HTS 수동)")
    return "\n".join(lines)


def format_ack(pending: SoftExitPending, chosen: list[SoftExitItem]) -> str:
    lines = [
        f"[{pending.account}] 소프트 청산 확인 {len(chosen)}건 — HTS/MTS에서 직접 실행하세요",
    ]
    for it in chosen:
        size = f" · 권고 {it.size_note}" if it.size_note else ""
        lines.append(f"* {it.tag} {it.label} {it.pnl_pct:+.1f}%{size}")
    lines.append("> 키움 auto sell 과 무관 · 타사 계좌는 수동 주문")
    return "\n".join(lines)


def offer_from_analysis(analysis) -> str:
    """after_anal 훅용 — 체크리스트 등록·문구. 비활성/없으면 빈 문자열.

    WR14: 장외는 soft_exit_when_closed=advisory 일 때만 문구( pending 없음 ).
    near_close 이면 timeout 연장.
    """
    from trading.watch_real_rules import session_phase, soft_exit_closed_mode
    from utils.settings import get_portfolio_advisor

    cfg = get_portfolio_advisor()
    mode = str(cfg.get("soft_exit_pending", "checklist") or "off").lower()
    if mode != "checklist":
        return ""
    phase = session_phase()
    if phase == "closed":
        closed_mode = soft_exit_closed_mode()
        if closed_mode == "off":
            return ""
        # advisory: 시드만 요약 문구, y/n pending 없음
        rule_items = seed_soft_exits_from_actions(analysis) if bool(cfg.get("soft_exit_rule_seed", True)) else []
        if not rule_items:
            return ""
        account = getattr(getattr(analysis, "portfolio", None), "account", "") or ""
        lines = [
            f"[{account}] 장외 soft-exit 자문 {len(rule_items)}건 (pending 없음 · HTS 참고)",
            *[f"* {it.tag} {it.label} {it.pnl_pct:+.1f}% — {it.bullet}" for it in rule_items[:8]],
        ]
        return "\n".join(lines)

    ai_items = extract_soft_exits(analysis)
    rule_items: list[SoftExitItem] = []
    if bool(cfg.get("soft_exit_rule_seed", True)):
        rule_items = seed_soft_exits_from_actions(analysis)
    items = merge_soft_exits(ai_items, rule_items)
    if not items:
        return ""
    if bool(cfg.get("soft_exit_urgency_sort", True)):
        items = sort_soft_exit_urgency(items)
    try:
        from trading.watch_real_gemini import rank_soft_exits

        items = rank_soft_exits(items, analysis)
    except Exception as exc:
        print(f"[soft-exit] rank SKIP: {exc}", flush=True)
    items, budget_used, budget_cap = apply_soft_exit_budget(items)
    if not items:
        return ""
    account = getattr(getattr(analysis, "portfolio", None), "account", "") or ""
    timeout = max(60, int(cfg.get("soft_exit_timeout_sec", 300)))
    if phase == "near_close":
        try:
            timeout += max(0, int(cfg.get("soft_exit_near_close_extra_sec", 600)))
        except (TypeError, ValueError):
            timeout += 600
    pending = SoftExitPending(
        account, items, budget_used_pct=budget_used, budget_cap_pct=budget_cap
    )
    if not set_pending(pending, timeout):
        return ""
    return format_checklist(pending, timeout)
