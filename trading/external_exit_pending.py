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
)

EXIT_TAGS = ("[매도]", "[놓침청산]", "[비중축소]", "[반등탈출]", "[익절]", "[정체]")

_ACTION_TAG = {
    FULL_STOP: "[매도]",
    MISSED_STOP_EXIT: "[놓침청산]",
    REDUCE: "[비중축소]",
    STAGNANT_EXIT: "[정체]",
    REBOUND_EXIT: "[반등탈출]",
    FULL_TAKE: "[익절]",
    PARTIAL_TAKE: "[익절]",
}

_TAG_URGENCY = {
    "[매도]": 0,
    "[놓침청산]": 0,
    "[익절]": 1,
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

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})"


@dataclass
class SoftExitPending:
    account: str
    items: list[SoftExitItem] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)

    @property
    def empty(self) -> bool:
        return not self.items


def seed_soft_exits_from_actions(analysis) -> list[SoftExitItem]:
    """기계적 액션 → SoftExitItem (Gemini 불필요)."""
    out: list[SoftExitItem] = []
    for r in getattr(analysis, "rows", None) or []:
        kind = getattr(getattr(r, "action", None), "kind", "") or ""
        tag = _ACTION_TAG.get(kind)
        if not tag:
            continue
        p = r.position
        h = p.holding
        reason = getattr(r.action, "reason", "") or getattr(r.action, "label", kind)
        out.append(
            SoftExitItem(
                h.code,
                h.name or h.code,
                tag,
                f"{tag} {reason}"[:120],
                float(p.return_pct),
                action_kind=kind,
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
    """코드 중복 시 AI bullet 우선, 규칙 시드로 보강."""
    by_code: dict[str, SoftExitItem] = {it.code: it for it in rule_items}
    for it in ai_items:
        prev = by_code.get(it.code)
        if prev is None:
            by_code[it.code] = it
            continue
        # AI 문구 우선, action_kind·urgency 보강
        it.action_kind = it.action_kind or prev.action_kind
        by_code[it.code] = it
    return list(by_code.values())


def soft_exit_urgency_tier(item: SoftExitItem) -> int:
    """0=최우선 … 4=후순위 (auto sell urgency 취지)."""
    kind = item.action_kind or ""
    if kind in (FULL_STOP, MISSED_STOP_EXIT):
        return 0
    if kind == FULL_TAKE:
        return 1
    if kind in (REBOUND_EXIT, REDUCE, PARTIAL_TAKE):
        return 2
    if kind == STAGNANT_EXIT:
        return 3
    return _TAG_URGENCY.get(item.tag, 4)


def sort_soft_exit_urgency(items: list[SoftExitItem]) -> list[SoftExitItem]:
    """결정론적 긴급 정렬. 같은 티어 안에서는 수익률 낮은 순."""
    indexed = list(enumerate(items))
    for _, it in indexed:
        it.urgency_tier = soft_exit_urgency_tier(it)
        if not it.rank_note:
            it.rank_note = f"U{it.urgency_tier}"
    indexed.sort(key=lambda t: (t[1].urgency_tier, t[1].pnl_pct, t[0]))
    return [it for _, it in indexed]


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
        _pending = None
        _cancel_timer()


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


def clear_pending() -> SoftExitPending | None:
    global _pending
    with _lock:
        cur, _pending = _pending, None
        _cancel_timer()
        return cur


def format_checklist(pending: SoftExitPending, timeout_sec: int) -> str:
    minutes = max(1, timeout_sec // 60)
    lines = [
        f"[{pending.account}] 소프트 청산 체크리스트 {len(pending.items)}건 (주문 없음)",
        "> y = 확인(HTS에서 직접 실행) · 번호 = 해당만 · n = 취소",
    ]
    for idx, it in enumerate(pending.items, 1):
        rank = f" · 순위: {it.rank_note}" if it.rank_note else ""
        lines.append(f"{idx}. {it.tag} {it.label} {it.pnl_pct:+.1f}% — {it.bullet}{rank}")
    lines.append(f"* {minutes}분 미입력 시 자동 취소 · 주문 API 호출 없음 (HTS 수동)")
    return "\n".join(lines)


def format_ack(pending: SoftExitPending, chosen: list[SoftExitItem]) -> str:
    lines = [
        f"[{pending.account}] 소프트 청산 확인 {len(chosen)}건 — HTS/MTS에서 직접 실행하세요",
    ]
    for it in chosen:
        lines.append(f"* {it.tag} {it.label} {it.pnl_pct:+.1f}%")
    lines.append("> 키움 auto sell 과 무관 · 타사 계좌는 수동 주문")
    return "\n".join(lines)


def offer_from_analysis(analysis) -> str:
    """after_anal 훅용 — 체크리스트 등록·문구. 비활성/없으면 빈 문자열."""
    from utils.settings import get_portfolio_advisor

    cfg = get_portfolio_advisor()
    mode = str(cfg.get("soft_exit_pending", "checklist") or "off").lower()
    if mode != "checklist":
        return ""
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
    account = getattr(getattr(analysis, "portfolio", None), "account", "") or ""
    timeout = max(60, int(cfg.get("soft_exit_timeout_sec", 300)))
    pending = SoftExitPending(account, items)
    if not set_pending(pending, timeout):
        return ""
    return format_checklist(pending, timeout)
