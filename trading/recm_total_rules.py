"""recmtotal 규칙 고도화 — R7 유동성 순위 · R8 추매 불가 · R9 진입/계획 필터.

주문 없음. 소프트 재순위·태그·signal_log 판정만.
"""

from __future__ import annotations

from utils.settings import get_entry_guard, get_recmtotal_settings

LOG = "[recmtotal-rules]"


def avg_value20(item) -> float:
    """20일 평균 거래대금(백만원, 장중 잠정치 제외). auto_buy._avg_value20 과 동일."""
    data = getattr(item, "data", None)
    if data is None:
        return 0.0
    values = [d.value for d in data.investor if not d.provisional][:20]
    return sum(values) / len(values) if values else 0.0


def sort_ranked(items: list) -> list:
    """총점 → 수급 → 유동성 내림차순."""
    return sorted(
        items,
        key=lambda i: (i.total, i.sd.total, avg_value20(i)),
        reverse=True,
    )


def apply_scale_operability(result) -> None:
    """보유 추매 blocked/locked → 매수불가 태그 · soft demote."""
    cfg = get_recmtotal_settings()
    if not cfg.get("scale_operability", True):
        return
    notes = dict(getattr(result, "rule_notes", None) or {})
    n_block = 0
    for i in result.ranked:
        scale = getattr(i.chart, "scale_in", None)
        if scale is None or not getattr(scale, "held", False):
            continue
        if getattr(scale, "can_buy", True):
            continue
        code = i.chart.code
        label = getattr(scale, "label", None) or "추매 차단"
        reason = getattr(scale, "reason", "") or ""
        tag = f"매수불가 — {label}"
        if reason:
            tag += f" ({reason[:40]})"
        notes[code] = f"{notes[code]} · {tag}".strip(" ·") if notes.get(code) else tag
        i.log_action = "buy_block"
        i.log_note = tag[:80]
        n_block += 1
    result.rule_notes = notes
    if n_block:
        result.ranked = _soft_demote(result.ranked, notes)
        prev = result.rule_summary or ""
        bit = f"추매불가 {n_block}"
        result.rule_summary = f"{prev} · {bit}".strip(" ·") if prev else bit


def apply_rule_entry_filters(result) -> None:
    """계획 RR·추격 이격 규칙 태그 (Gemini 전)."""
    cfg = get_recmtotal_settings()
    if not cfg.get("rule_entry_filter", True):
        return
    eg = get_entry_guard()
    min_rr = float(cfg.get("min_plan_rr", eg.get("min_rr", 1.5)))
    chase_gap = float(cfg.get("chase_gap_pct", eg.get("gap_pct", 3.0)))
    notes = dict(getattr(result, "rule_notes", None) or {})
    n_chase = n_weak = n_plan = 0
    for i in result.ranked:
        code = i.chart.code
        plan = getattr(i.chart, "plan", None) or {}
        metrics = getattr(i.chart, "metrics", None) or {}
        tags: list[str] = []
        rr = float(plan.get("rr") or 0)
        low_reward = bool(plan.get("low_reward"))
        gap = float(metrics.get("gap_ma20") or 0)
        if low_reward or (plan.get("stop") and plan.get("target") and rr < min_rr):
            tags.append(f"WEAK_RR(rr={rr:.1f})")
            n_weak += 1
        if not plan.get("stop") or not plan.get("target"):
            tags.append("PLAN_FAIL")
            n_plan += 1
        elif plan.get("entry") and plan.get("stop") and plan.get("target"):
            # entry_guard.check_plan 과 같은 취지: 목표가 현재 논리 검사(종가≈진입 가정)
            close = float(metrics.get("close") or plan.get("entry") or 0)
            stop = float(plan["stop"])
            target = float(plan["target"])
            if close > 0 and stop > 0 and close > stop:
                live_rr = (target - close) / (close - stop)
                if live_rr < min_rr or target <= close:
                    if "WEAK_RR" not in " ".join(tags):
                        tags.append(f"PLAN_FAIL(live_rr={live_rr:.1f})")
                        n_plan += 1
        if gap >= chase_gap:
            tags.append(f"CHASE(gap_ma20={gap:+.1f}%)")
            n_chase += 1
        if not tags:
            if not getattr(i, "log_action", ""):
                from utils.settings import get_auto_buy_settings

                min_score = get_auto_buy_settings()["min_score"]
                if i.total >= min_score:
                    i.log_action = "buy_ok"
                    i.log_note = f"총점 {i.total}≥{min_score}"
                else:
                    i.log_action = "observe"
                    i.log_note = f"총점 {i.total}<{min_score}"
            continue
        tag = " · ".join(tags)
        notes[code] = f"{notes[code]} · {tag}".strip(" ·") if notes.get(code) else tag
        if getattr(i, "log_action", "") != "buy_block":
            i.log_action = "buy_block" if ("WEAK_RR" in tag or "PLAN_FAIL" in tag or "CHASE" in tag) else "observe"
            i.log_note = tag[:80]
    result.rule_notes = notes
    bits = []
    if n_chase:
        bits.append(f"CHASE {n_chase}")
    if n_weak:
        bits.append(f"WEAK_RR {n_weak}")
    if n_plan:
        bits.append(f"PLAN_FAIL {n_plan}")
    if bits:
        result.ranked = _soft_demote(result.ranked, notes)
        prev = result.rule_summary or ""
        bit = " · ".join(bits)
        result.rule_summary = f"{prev} · {bit}".strip(" ·") if prev else bit


# 페널티 클수록 뒤로 (매수불가 > 계획실패 > 약한 RR > 추격)
_DEMOTE_WEIGHT = (("매수불가", 40), ("PLAN_FAIL", 30), ("WEAK_RR", 20), ("CHASE", 10))


def _soft_demote(ranked: list, notes: dict[str, str]) -> list:
    def key(i):
        note = notes.get(i.chart.code, "")
        pen = 0
        for token, weight in _DEMOTE_WEIGHT:
            if token in note:
                pen = max(pen, weight)
        return (pen, -i.total, -i.sd.total, -avg_value20(i))

    return sorted(ranked, key=key)


def apply_recmtotal_rules(result) -> None:
    """Gemini enrich 직전 규칙 패스."""
    try:
        apply_scale_operability(result)
    except Exception as exc:
        print(f"{LOG} scale: {exc}", flush=True)
    try:
        apply_rule_entry_filters(result)
    except Exception as exc:
        print(f"{LOG} entry: {exc}", flush=True)
