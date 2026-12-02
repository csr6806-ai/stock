"""고도화 — 15분 승인형 AI 개발 사이클."""

from __future__ import annotations

import threading

from telegram.elevate_scheduler import next_slot_hint, tick
from utils.elevate_state import clear_pending, get_pending, load_state, slot_key
from utils.settings import get_elevate_cycle, set_elevate_cycle


def handle_elevate(command: str) -> str:
    parts = command.strip().lstrip("/").split()
    sub = parts[1].lower() if len(parts) > 1 else ""
    cfg = get_elevate_cycle()
    interval = int(cfg.get("interval_min", 15))
    if not sub:
        state = load_state()
        pending = state.get("pending")
        lines = [
            "[고도화 사이클]",
            f"* 상태: {'ON' if cfg.get('enabled') else 'OFF'} · 간격 {interval}분",
            f"* 다음 슬롯: 약 {next_slot_hint(interval_min=interval)}",
            f"* 다음 관점: {state.get('next_lane', 'system')} (system=시스템 · trading=매매)",
        ]
        if pending:
            lines.append(f"* 대기 중 제안: {pending.get('title', '')} (y 승인 / n 취소)")
        elif state.get("running"):
            lines.append("* 개발 실행 중…")
        else:
            lines.append("* 대기 제안 없음")
        if state.get("last_result"):
            lines.append(f"> 최근 결과: {state['last_result']}")
        lines += [
            "",
            "사용법:",
            "  고도화 on | off",
            "  고도화 now — 즉시 제안 1건 (승인 대기 없을 때)",
            "  고도화 cancel — 대기 제안 취소",
        ]
        return "\n".join(lines)
    if sub in ("on", "start", "켜", "켜기"):
        set_elevate_cycle(enabled=True)
        return f"고도화 사이클 ON — {interval}분마다 텔레그램 제안 · y 승인 시 개발 실행"
    if sub in ("off", "stop", "끄", "끄기"):
        set_elevate_cycle(enabled=False)
        return "고도화 사이클 OFF"
    if sub in ("cancel", "취소"):
        if not get_pending():
            return "취소할 대기 제안이 없습니다."
        clear_pending(skip_reason="manual_cancel")
        return "대기 제안을 취소했습니다."
    if sub in ("now", "즉시"):
        if get_pending() or load_state().get("running"):
            return "이미 제안 대기 또는 개발 실행 중입니다."

        def _job() -> None:
            from datetime import datetime

            from telegram.elevate_cycle import run_propose_for_slot

            lane = load_state().get("next_lane") or "system"
            slot = slot_key(datetime.now(), interval)
            run_propose_for_slot(str(lane), slot, cfg)

        threading.Thread(target=_job, name="elevate-now", daemon=True).start()
        return "[고도화] 즉시 제안 생성 중… (Gemini, 약 1~2분)"
    if sub == "tick" and len(parts) == 2:
        tick()
        return "스케줄 tick 1회 (개발용)"
    return "고도화 [on|off|now|cancel]"