"""watch real / kis watch real 공통 후처리 — 스냅샷 jsonl · 리스크 펄스 · AI 로그 · state."""

from __future__ import annotations

from trading.external_review_log import log_advisor_result, log_external_snapshot, log_pulse_alerts
from trading.external_watch_state import (
    diff_risk_alerts,
    format_pulse,
    mark_floor_breaches,
    update_high_water,
    upsert_from_analysis,
)
from trading.position_action import ActionRules, determine_position_action


def after_eval(pf, diagnosis=None) -> str:
    """eval 후: jsonl 스냅샷 · AI 로그 · 리스크 펄스. 펄스 문구(없으면 빈 문자열)."""
    try:
        log_external_snapshot(pf, mode="eval")
    except Exception as exc:
        print(f"[watch_real] snapshot log: {exc}", flush=True)
    if diagnosis is not None:
        try:
            log_advisor_result(pf.account, "eval", diagnosis)
        except Exception as exc:
            print(f"[watch_real] advisor log: {exc}", flush=True)

    rules = ActionRules.from_settings()
    action_by_code = {}
    for p in pf.evaluated:
        action_by_code[p.holding.code] = determine_position_action(p.return_pct, None, rules)
    try:
        update_high_water(pf.account, pf.evaluated)
        alerts = diff_risk_alerts(
            pf.account,
            positions=pf.evaluated,
            weight_fn=pf.weight_pct,
            action_by_code=action_by_code,
            rules=rules,
        )
        mark_floor_breaches(pf.account, pf.evaluated)
    except Exception as exc:
        print(f"[watch_real] risk pulse: {exc}", flush=True)
        return ""
    try:
        log_pulse_alerts(pf.account, "eval", alerts)
    except Exception as exc:
        print(f"[watch_real] pulse log: {exc}", flush=True)
    text = format_pulse(pf.account, alerts)
    if text:
        try:
            from telegram.tel_send import send_message

            send_message(text)
        except Exception as exc:
            print(f"[watch_real] pulse TG: {exc}", flush=True)
    return text


def after_anal(analysis) -> None:
    """anal 후: state upsert · enriched 스냅샷 · AI 로그 · 펄스 · 소프트 청산 체크리스트."""
    try:
        upsert_from_analysis(analysis)
    except Exception as exc:
        print(f"[watch_real] state upsert: {exc}", flush=True)
    diagnosis = getattr(analysis, "diagnosis", None)
    pf = analysis.portfolio
    try:
        log_external_snapshot(pf, mode="anal", rows=analysis.rows)
    except Exception as exc:
        print(f"[watch_real] snapshot log: {exc}", flush=True)
    if diagnosis is not None:
        try:
            log_advisor_result(getattr(pf, "account", ""), "anal", diagnosis)
        except Exception as exc:
            print(f"[watch_real] advisor log: {exc}", flush=True)
    action_by_code = {r.position.holding.code: r.action for r in analysis.rows}
    try:
        alerts = diff_risk_alerts(
            pf.account,
            positions=pf.evaluated,
            weight_fn=pf.weight_pct,
            action_by_code=action_by_code,
            rules=analysis.rules,
        )
        mark_floor_breaches(pf.account, pf.evaluated)
        try:
            log_pulse_alerts(pf.account, "anal", alerts)
        except Exception as exc:
            print(f"[watch_real] pulse log: {exc}", flush=True)
        text = format_pulse(pf.account, alerts)
        if text:
            try:
                from telegram.tel_send import send_message

                send_message(text)
            except Exception as exc:
                print(f"[watch_real] pulse TG: {exc}", flush=True)
    except Exception as exc:
        print(f"[watch_real] risk pulse: {exc}", flush=True)
    try:
        from trading.external_exit_pending import offer_from_analysis
        from telegram.tel_send import send_message

        checklist = offer_from_analysis(analysis)
        if checklist:
            send_message(checklist)
    except Exception as exc:
        print(f"[watch_real] soft-exit checklist: {exc}", flush=True)
