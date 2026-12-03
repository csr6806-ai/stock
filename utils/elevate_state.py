"""15분 고도화 사이클 상태 (config/data/elevate_cycle_state.json)."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = _ROOT / "config" / "data" / "elevate_cycle_state.json"
_lock = threading.Lock()

LANES = ("system", "trading")


def _default() -> dict:
    return {
        "next_lane": "trading",
        "pending": None,
        "running": False,
        "last_slot": "",
        "last_result": "",
        "updated_at": "",
    }


def load_state() -> dict:
    with _lock:
        if not STATE_PATH.is_file():
            return _default()
        try:
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return _default()
        if not isinstance(data, dict):
            return _default()
        base = _default()
        base.update({k: data[k] for k in base if k in data})
        if data.get("pending") is not None:
            base["pending"] = data["pending"]
        return base


def save_state(state: dict) -> None:
    state = {**state, "updated_at": datetime.now().isoformat(timespec="seconds")}
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    with _lock:
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_PATH)


def slot_key(now: datetime, interval_min: int) -> str:
    bucket = (now.minute // interval_min) * interval_min
    return f"{now:%Y-%m-%d} {now.hour:02d}:{bucket:02d}"


def next_lane_flip(state: dict) -> str:
    cur = str(state.get("next_lane") or "trading")
    return "trading" if cur == "system" else "system"


def advance_next_lane(lane_mode: str, state: dict) -> str:
    mode = (lane_mode or "trading").lower()
    if mode == "alternate":
        return next_lane_flip(state)
    return "trading" if mode == "trading" else "system"


def set_pending(
    *,
    lane: str,
    slot: str,
    title: str,
    summary: str,
    outline: str,
    evidence: str = "",
    expert: dict | None = None,
    lane_mode: str = "trading",
) -> dict:
    state = load_state()
    proposal = {
        "id": uuid.uuid4().hex[:12],
        "lane": lane,
        "slot": slot,
        "title": title,
        "summary": summary,
        "outline": outline,
        "evidence": evidence,
        "expert": expert or {},
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    state["pending"] = proposal
    state["running"] = False
    state["last_slot"] = slot
    state["next_lane"] = advance_next_lane(lane_mode, state)
    save_state(state)
    return proposal


def clear_pending(*, skip_reason: str = "") -> None:
    state = load_state()
    state["pending"] = None
    state["running"] = False
    if skip_reason:
        state["last_result"] = skip_reason
    save_state(state)


def get_pending() -> dict | None:
    p = load_state().get("pending")
    return p if isinstance(p, dict) else None


def pending_age_minutes(pending: dict | None = None, now: datetime | None = None) -> float | None:
    p = pending if pending is not None else get_pending()
    if not p:
        return None
    raw = str(p.get("created_at") or "").strip()
    if not raw:
        return None
    try:
        created = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return max(0.0, ((now or datetime.now()) - created).total_seconds() / 60.0)


def expire_stale_pending(*, max_age_min: float = 30.0, now: datetime | None = None) -> dict | None:
    """승인 대기 제안이 max_age_min 분 이상이면 자동 취소. 취소된 pending 을 반환."""
    p = get_pending()
    age = pending_age_minutes(p, now)
    if p is None or age is None or age < max_age_min:
        return None
    clear_pending(skip_reason=f"stale_pending_{age:.0f}min")
    return p


def set_running(flag: bool) -> None:
    state = load_state()
    state["running"] = bool(flag)
    save_state(state)


def finish_run(*, result: str) -> None:
    state = load_state()
    state["pending"] = None
    state["running"] = False
    state["last_result"] = result
    save_state(state)