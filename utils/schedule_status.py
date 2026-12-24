"""스케줄러 하트비트·실행 결과 영속 기록.

쓰기 실패는 삼켜 스케줄러 루프를 멈추지 않는다.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

_ROOT = Path(__file__).resolve().parent.parent
_KST = ZoneInfo("Asia/Seoul")
_LOCK = threading.RLock()

STATUS_PATH = _ROOT / "config" / "data" / "schedule_status.json"
RUNS_PATH = _ROOT / "logs" / "schedule_runs.jsonl"

_HEARTBEAT_INTERVAL_SEC = 30.0
_RUN_HISTORY_MAX = 200
_ERROR_MAX = 200
_last_heartbeat_write: dict[str, float] = {}

_SECRET_RE = re.compile(
    r"(?i)(token|secret|password|passwd|app[_-]?key|api[_-]?key|authorization|bearer)\s*[:=]\s*\S+"
)
_LONG_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_\-]{24,}\b")
_ACCOUNT_RE = re.compile(r"\b\d{8,14}\b")


def _now_iso() -> str:
    return datetime.now(_KST).isoformat(timespec="seconds")


def sanitize_error(error: str) -> str:
    text = str(error or "").replace("\n", " ").strip()
    text = _SECRET_RE.sub(lambda m: m.group(1) + "=***", text)
    text = _LONG_TOKEN_RE.sub("***", text)
    text = _ACCOUNT_RE.sub("***", text)
    if len(text) > _ERROR_MAX:
        text = text[:_ERROR_MAX]
    return text


def _empty_status() -> dict[str, Any]:
    return {"schedulers": {}, "jobs": {}, "updated_at": ""}


def _read_status_unlocked() -> dict[str, Any]:
    path = STATUS_PATH
    if not path.is_file():
        return _empty_status()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return _empty_status()
    if not isinstance(data, dict):
        return _empty_status()
    data.setdefault("schedulers", {})
    data.setdefault("jobs", {})
    if not isinstance(data["schedulers"], dict):
        data["schedulers"] = {}
    if not isinstance(data["jobs"], dict):
        data["jobs"] = {}
    return data


def _write_status_unlocked(data: dict[str, Any]) -> None:
    path = STATUS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = _now_iso()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _append_run_unlocked(row: dict[str, Any]) -> None:
    path = RUNS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if path.is_file():
        try:
            lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        except OSError:
            lines = []
    lines.append(json.dumps(row, ensure_ascii=False))
    if len(lines) > _RUN_HISTORY_MAX:
        lines = lines[-_RUN_HISTORY_MAX:]
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_schedule_status() -> dict[str, Any]:
    with _LOCK:
        return json.loads(json.dumps(_read_status_unlocked()))


def load_recent_schedule_runs(limit: int = 50) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or 50), _RUN_HISTORY_MAX))
    path = RUNS_PATH
    if not path.is_file():
        return []
    try:
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for ln in lines[-limit:]:
        try:
            row = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def record_scheduler_heartbeat(scheduler_name: str) -> None:
    name = str(scheduler_name or "").strip()
    if not name:
        return
    try:
        now_mono = time.monotonic()
        with _LOCK:
            last = _last_heartbeat_write.get(name, 0.0)
            if last and (now_mono - last) < _HEARTBEAT_INTERVAL_SEC:
                return
            data = _read_status_unlocked()
            data["schedulers"][name] = {
                "heartbeat_at": _now_iso(),
                "alive": True,
            }
            _write_status_unlocked(data)
            _last_heartbeat_write[name] = now_mono
    except Exception:
        return


def record_job_start(job_key: str, *, scheduler: str, slot: str = "") -> None:
    key = str(job_key or "").strip()
    if not key:
        return
    try:
        with _LOCK:
            data = _read_status_unlocked()
            job = dict(data["jobs"].get(key) or {})
            today = datetime.now(_KST).strftime("%Y-%m-%d")
            if job.get("today") != today:
                job["slots"] = {}
                job["today"] = today
                job["today_done_count"] = 0
                job["today_error_count"] = 0
            job.update(
                {
                    "scheduler": str(scheduler or ""),
                    "last_start_at": _now_iso(),
                    "last_status": "running",
                    "last_slot": str(slot or ""),
                    "last_error": "",
                }
            )
            data["jobs"][key] = job
            _write_status_unlocked(data)
    except Exception:
        return


def record_job_finish(
    job_key: str,
    *,
    status: str,
    duration_ms: int = 0,
    error: str = "",
    slot: str = "",
) -> None:
    key = str(job_key or "").strip()
    if not key:
        return
    status = status if status in ("ok", "error", "skipped") else "ok"
    try:
        with _LOCK:
            data = _read_status_unlocked()
            job = dict(data["jobs"].get(key) or {})
            today = datetime.now(_KST).strftime("%Y-%m-%d")
            if job.get("today") != today:
                job["slots"] = {}
                job["today"] = today
                job["today_done_count"] = 0
                job["today_error_count"] = 0
            slots = dict(job.get("slots") or {})
            slot_key = str(slot or job.get("last_slot") or "")
            finished_at = _now_iso()
            safe_error = sanitize_error(error) if status == "error" else ""
            if slot_key:
                slots[slot_key] = {"status": status, "at": finished_at}
            job["slots"] = slots
            job["last_run_at"] = finished_at
            job["last_status"] = status
            job["last_duration_ms"] = max(0, int(duration_ms or 0))
            job["last_error"] = safe_error
            job["last_slot"] = slot_key
            if status in ("ok", "skipped"):
                job["today_done_count"] = int(job.get("today_done_count") or 0) + 1
            if status == "error":
                job["today_error_count"] = int(job.get("today_error_count") or 0) + 1
            data["jobs"][key] = job
            _write_status_unlocked(data)
            _append_run_unlocked(
                {
                    "at": finished_at,
                    "job_key": key,
                    "scheduler": str(job.get("scheduler") or ""),
                    "slot": slot_key,
                    "status": status,
                    "duration_ms": job["last_duration_ms"],
                    "error": safe_error,
                }
            )
    except Exception:
        return


def run_recorded_job(job_key: str, fn, *args, scheduler: str, slot: str = "", **kwargs):
    """작업 실행을 기록한다. 기록 실패는 작업 결과에 영향을 주지 않는다."""
    started = time.monotonic()
    record_job_start(job_key, scheduler=scheduler, slot=slot)
    try:
        result = fn(*args, **kwargs)
    except Exception as exc:
        record_job_finish(
            job_key,
            status="error",
            duration_ms=int((time.monotonic() - started) * 1000),
            error=str(exc),
            slot=slot,
        )
        raise
    status = "skipped" if result == "skipped" else "ok"
    record_job_finish(
        job_key,
        status=status,
        duration_ms=int((time.monotonic() - started) * 1000),
        slot=slot,
    )
    return result
