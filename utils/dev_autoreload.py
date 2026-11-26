"""소스(.py·.md·.mdc) 변경 시 main.py 감독 하에서 자동 restart.

추적 범위는 utils.changelog 와 동일(런타임 config/data/*.json·config.py 제외).
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from utils.changelog import ROOT, tracked_files
from utils.process_control import SUPERVISED_ENV
from utils.settings import get_dev_autoreload

_stop = threading.Event()
_thread: threading.Thread | None = None
_reload_lock = threading.Lock()
_reloading = False
_baseline: dict[str, float] = {}
_first_change_at: float | None = None


def _snapshot() -> dict[str, float]:
    out: dict[str, float] = {}
    for rel in tracked_files(ROOT):
        path = ROOT / rel
        try:
            out[rel] = path.stat().st_mtime
        except OSError:
            continue
    return out


def _diff_paths(before: dict[str, float], after: dict[str, float]) -> list[str]:
    changed: list[str] = []
    for key, mtime in after.items():
        if before.get(key) != mtime:
            changed.append(key)
    for key in before:
        if key not in after:
            changed.append(key)
    return changed


def _trigger_restart(changed: list[str]) -> None:
    global _reloading
    with _reload_lock:
        if _reloading:
            return
        _reloading = True
    sample = ", ".join(changed[:5])
    more = f" 외 {len(changed) - 5}건" if len(changed) > 5 else ""
    print(f"[autoreload] 소스 변경 감지 → 재기동: {sample}{more}", flush=True)
    from telegram.app_shutdown import restart_program

    restart_program(reason="autoreload", detail=f"{sample}{more}")


def _loop() -> None:
    global _baseline, _first_change_at
    _baseline = _snapshot()
    _first_change_at = None
    print("[autoreload] 소스 감시 시작 (changelog 와 동일 추적 범위)", flush=True)
    while not _stop.is_set():
        cfg = get_dev_autoreload()
        if not cfg.get("enabled"):
            _baseline = _snapshot()
            _first_change_at = None
            if _stop.wait(timeout=5):
                break
            continue
        if os.environ.get(SUPERVISED_ENV) != "1":
            if _stop.wait(timeout=5):
                break
            continue
        current = _snapshot()
        changed = _diff_paths(_baseline, current)
        if changed:
            if _first_change_at is None:
                _first_change_at = time.monotonic()
            elif time.monotonic() - _first_change_at >= cfg["settle_sec"]:
                _trigger_restart(changed)
                return
        else:
            _first_change_at = None
        if _stop.wait(timeout=cfg["poll_sec"]):
            break


def start_dev_autoreload() -> None:
    global _thread
    cfg = get_dev_autoreload()
    if not cfg.get("enabled"):
        return
    if os.environ.get(SUPERVISED_ENV) != "1":
        print(
            "[autoreload] 감독 프로세스 없음 — 자동 재기동 비활성 (main.py 로 실행 필요)",
            flush=True,
        )
        return
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="dev-autoreload", daemon=True)
    _thread.start()


def stop_dev_autoreload() -> None:
    _stop.set()


def refresh_dev_autoreload() -> None:
    """설정 on/off 직후 스레드 시작·정지."""
    cfg = get_dev_autoreload()
    if cfg.get("enabled"):
        start_dev_autoreload()
    else:
        stop_dev_autoreload()