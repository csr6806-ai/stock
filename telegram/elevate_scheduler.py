"""15분 슬롯 고도화 제안 스케줄."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta

from utils.elevate_state import LANES, load_state, slot_key

_done: set[str] = set()
_lock = threading.Lock()


def _lane_for_tick(state: dict) -> str:
    lane = str(state.get("next_lane") or "system")
    return lane if lane in LANES else "system"


def tick(now: datetime | None = None) -> None:
    from utils.settings import get_elevate_cycle

    now = now or datetime.now()
    cfg = get_elevate_cycle()
    if not cfg.get("enabled"):
        return
    interval = max(5, min(60, int(cfg.get("interval_min", 15))))
    if now.minute % interval != 0:
        return
    weekday = now.weekday() < 5
    if not weekday and not cfg.get("weekends", True):
        return
    state = load_state()
    if state.get("pending") or state.get("running"):
        return
    slot = slot_key(now, interval)
    key = f"{slot} propose"
    with _lock:
        if key in _done:
            return
        _done.add(key)
    lane = _lane_for_tick(state)

    def _job() -> None:
        from telegram.elevate_cycle import run_propose_for_slot

        try:
            run_propose_for_slot(lane, slot, cfg)
        except Exception as exc:
            from telegram.tel_send import send_message

            print(f"[elevate-scheduler] 제안 실패: {exc}", flush=True)
            send_message(f"[고도화 제안 실패] {exc}")

    threading.Thread(target=_job, name="elevate-propose", daemon=True).start()


def next_slot_hint(now: datetime | None = None, interval_min: int = 15) -> str:
    now = now or datetime.now()
    interval = max(5, min(60, int(interval_min)))
    bucket = (now.minute // interval) * interval
    cur = now.replace(minute=bucket, second=0, microsecond=0)
    nxt = cur + timedelta(minutes=interval)
    return nxt.strftime("%H:%M")