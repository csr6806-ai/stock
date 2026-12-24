"""고도화 제안 스케줄 (interval_min, 기본 10분)."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta

from utils.elevate_state import expire_stale_pending, load_state, slot_key
from utils.schedule_status import record_scheduler_heartbeat, run_recorded_job

_done: set[str] = set()
_lock = threading.Lock()
_STALE_PENDING_MIN = 30.0  # 미응답 제안 자동 만료(분) — 이후 슬롯부터 새 제안


def tick(now: datetime | None = None) -> None:
    from utils.settings import get_elevate_cycle

    now = now or datetime.now()
    record_scheduler_heartbeat("elevate")
    cfg = get_elevate_cycle()
    if not cfg.get("enabled"):
        return
    interval = max(5, min(60, int(cfg.get("interval_min", 10))))
    if now.minute % interval != 0:
        return
    weekday = now.weekday() < 5
    if not weekday and not cfg.get("weekends", True):
        return

    expired = expire_stale_pending(max_age_min=_STALE_PENDING_MIN, now=now)
    if expired:
        from telegram.tel_send import send_message

        send_message(
            f"[고도화] 미응답 제안 {int(_STALE_PENDING_MIN)}분 초과로 자동 취소했습니다.\n"
            f"* {expired.get('title', '')}\n"
            f"> 이번 슬롯부터 새 제안을 보냅니다."
        )
        print(f"[elevate-scheduler] stale pending expired: {expired.get('title', '')}", flush=True)

    state = load_state()
    if state.get("running"):
        print(f"[elevate-scheduler] skip {now:%H:%M} — 개발 실행 중", flush=True)
        return
    if state.get("pending"):
        title = (state.get("pending") or {}).get("title", "")
        print(f"[elevate-scheduler] skip {now:%H:%M} — 승인 대기 중: {title[:40]}", flush=True)
        return

    slot = slot_key(now, interval)
    key = f"{slot} propose"
    with _lock:
        if key in _done:
            return
        _done.add(key)
    from telegram.elevate_cycle import resolve_lane

    lane = resolve_lane(cfg, state)
    print(f"[elevate-scheduler] propose slot={slot} lane={lane}", flush=True)

    def _job() -> None:
        from telegram.elevate_cycle import run_propose_for_slot

        try:
            run_propose_for_slot(lane, slot, cfg)
        except Exception as exc:
            from telegram.tel_send import send_message

            print(f"[elevate-scheduler] 제안 실패: {exc}", flush=True)
            send_message(f"[고도화 제안 실패] {exc}")
            raise

    threading.Thread(
        target=run_recorded_job,
        args=("elevate", _job),
        kwargs={"scheduler": "elevate", "slot": now.strftime("%H:%M")},
        name="elevate-propose",
        daemon=True,
    ).start()


def next_slot_hint(now: datetime | None = None, interval_min: int = 10) -> str:
    now = now or datetime.now()
    interval = max(5, min(60, int(interval_min)))
    bucket = (now.minute // interval) * interval
    cur = now.replace(minute=bucket, second=0, microsecond=0)
    nxt = cur + timedelta(minutes=interval)
    return nxt.strftime("%H:%M")
