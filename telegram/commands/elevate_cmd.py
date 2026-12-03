"""고도화 — interval_min(기본 10분) 승인형 AI 개발 사이클."""

from __future__ import annotations

import threading
from datetime import datetime

from telegram.elevate_scheduler import next_slot_hint, tick
from utils.elevate_state import clear_pending, get_pending, load_state, pending_age_minutes, slot_key
from utils.settings import get_elevate_cycle, set_elevate_cycle


def handle_elevate(command: str) -> str:
    parts = command.strip().lstrip("/").split()
    sub = parts[1].lower() if len(parts) > 1 else ""
    cfg = get_elevate_cycle()
    interval = int(cfg.get("interval_min", 10))
    if not sub:
        state = load_state()
        pending = state.get("pending")
        lines = [
            "[고도화 사이클]",
            f"* 상태: {'ON' if cfg.get('enabled') else 'OFF'} · 간격 {interval}분",
            f"* 다음 슬롯: 약 {next_slot_hint(interval_min=interval)}",
            f"* 관점 모드: {cfg.get('lane_mode', 'trading')} (trading · system · alternate)",
            f"* 다음 슬롯 lane: {state.get('next_lane', 'trading')}",
        ]
        if pending:
            age = pending_age_minutes(pending)
            age_txt = f" · 대기 {age:.0f}분" if age is not None else ""
            lines.append(f"* 대기 중 제안: {pending.get('title', '')}{age_txt} (y 승인 / n·고도화 cancel)")
            lines.append(f"> 승인 대기 중에는 새 {interval}분 제안이 오지 않습니다.")
        elif state.get("running"):
            lines.append("* 개발 실행 중…")
        else:
            lines.append("* 대기 제안 없음 — 다음 정각 슬롯에 자동 제안")
        if state.get("last_result"):
            lines.append(f"> 최근 결과: {state['last_result']}")
        try:
            from utils.elevate_history import collect_avoid_history

            hist = collect_avoid_history()
            c = hist.get("counts") or {}
            lines.append(
                f"> 중복방지 이력: 점검 {c.get('briefing', 0)} · 고도화제안 {c.get('elevate_proposal', 0)}"
                f" · 고도화개발 {c.get('elevate_implement', 0)} · 변경이력 {c.get('changelog', 0)}"
            )
        except Exception:
            pass
        lines += [
            "",
            "사용법:",
            "  고도화 on | off",
            "  고도화 now — 즉시 제안 1건 (대기 없으면)",
            "  고도화 cancel — 대기 제안 취소 (이후 슬롯 재개)",
        ]
        return "\n".join(lines)
    if sub in ("on", "start", "켜", "켜기"):
        set_elevate_cycle(enabled=True)
        return (
            f"고도화 사이클 ON — {interval}분마다 텔레그램 제안 · y 승인 시 개발\n"
            f"> 다음 슬롯 약 {next_slot_hint(interval_min=interval)} · 대기 제안이 있으면 새 제안 보류"
        )
    if sub in ("off", "stop", "끄", "끄기"):
        set_elevate_cycle(enabled=False)
        return "고도화 사이클 OFF"
    if sub in ("cancel", "취소"):
        pending = get_pending()
        if not pending:
            return "취소할 대기 제안이 없습니다."
        from utils.elevate_history import record_proposal

        record_proposal(
            lane=str(pending.get("lane") or ""),
            title=str(pending.get("title") or ""),
            summary=str(pending.get("summary") or ""),
            outline=str(pending.get("outline") or ""),
            status="cancelled",
            slot=str(pending.get("slot") or ""),
        )
        clear_pending(skip_reason="manual_cancel")
        return f"대기 제안을 취소했습니다. 다음 {interval}분 슬롯(약 {next_slot_hint(interval_min=interval)})에 새 제안을 보냅니다."
    if sub in ("now", "즉시"):
        if load_state().get("running"):
            return "이미 개발 실행 중입니다."
        if get_pending():
            return (
                "이미 승인 대기 제안이 있습니다. y/n 또는 `고도화 cancel` 후 다시 `고도화 now`.\n"
                f"* {get_pending().get('title', '')}"
            )

        def _job() -> None:
            from telegram.elevate_cycle import resolve_lane, run_propose_for_slot

            state = load_state()
            lane = resolve_lane(cfg, state)
            slot = slot_key(datetime.now(), interval)
            run_propose_for_slot(str(lane), slot, cfg)

        threading.Thread(target=_job, name="elevate-now", daemon=True).start()
        return "[고도화] 즉시 제안 생성 중… (Gemini, 약 1~2분)"
    if sub == "tick" and len(parts) == 2:
        tick()
        return "스케줄 tick 1회 (개발용)"
    return "고도화 [on|off|now|cancel]"