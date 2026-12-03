"""소스(.py·.md·.mdc) 변경 시 main.py 감독 하에서 자동 restart.

추적 범위는 utils.changelog 와 동일(런타임 config/data/*.json·config.py 제외).

재기동 조건 (부분 저장·다파일 순차 수정 방지):
  - baseline 대비 변경이 감지된 뒤, settle_sec 동안 어떤 추적 파일의 mtime 도 더 바뀌지 않을 것
  - syntax_check 가 켜져 있으면 변경된 .py 파일이 ast 파싱 통과 후에만 재기동
"""

from __future__ import annotations

import ast
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from utils.changelog import ROOT, tracked_files
from utils.process_control import SUPERVISED_ENV
from utils.settings import get_dev_autoreload

_stop = threading.Event()
_thread: threading.Thread | None = None
_reload_lock = threading.Lock()
_reloading = False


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


def _python_syntax_ok(changed: list[str]) -> tuple[bool, str]:
    for rel in changed:
        if not rel.endswith(".py"):
            continue
        path = ROOT / rel
        if not path.is_file():
            # 삭제·이동된 파일은 구문 검사 대상이 아님 (재기동 보류 원인 방지)
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except OSError as exc:
            return False, f"{rel}: 읽기 실패 ({exc})"
        try:
            ast.parse(source, filename=rel)
        except SyntaxError as exc:
            line = exc.lineno or 0
            return False, f"{rel}: {exc.msg} (line {line})"
    return True, ""


@dataclass
class _WatchState:
    last_activity_at: float | None = None
    pending_snapshot: dict[str, float] | None = None
    syntax_block_logged: bool = False


def _tick(
    state: _WatchState,
    baseline: dict[str, float],
    current: dict[str, float],
    now: float,
    settle_sec: float,
    *,
    syntax_check: bool,
    syntax_checker=_python_syntax_ok,
) -> tuple[_WatchState, str, list[str]]:
    """action: idle | wait | syntax_hold | restart."""
    changed = _diff_paths(baseline, current)
    if not changed:
        return _WatchState(), "idle", changed

    new_state = _WatchState(
        last_activity_at=state.last_activity_at,
        pending_snapshot=state.pending_snapshot,
        syntax_block_logged=state.syntax_block_logged,
    )
    if new_state.pending_snapshot is None or current != new_state.pending_snapshot:
        new_state.last_activity_at = now
        new_state.pending_snapshot = dict(current)
        new_state.syntax_block_logged = False
        return new_state, "wait", changed

    if new_state.last_activity_at is None:
        return new_state, "wait", changed
    if now - new_state.last_activity_at < settle_sec:
        return new_state, "wait", changed

    if syntax_check:
        ok, err = syntax_checker(changed)
        if not ok:
            return new_state, "syntax_hold", changed

    return new_state, "restart", changed


def _trigger_restart(changed: list[str]) -> None:
    global _reloading
    with _reload_lock:
        if _reloading:
            return
        _reloading = True
    sample = ", ".join(changed[:5])
    more = f" 외 {len(changed) - 5}건" if len(changed) > 5 else ""
    print(f"[autoreload] 소스 변경 안정(settle) → 재기동: {sample}{more}", flush=True)
    from telegram.app_shutdown import restart_program

    restart_program(reason="autoreload", detail=f"{sample}{more}")


def _loop() -> None:
    baseline = _snapshot()
    watch = _WatchState()
    cfg = get_dev_autoreload()
    print(
        "[autoreload] 소스 감시 시작 — 변경 후 "
        f"{cfg['settle_sec']}초간 추가 저장 없을 때 재기동 "
        f"(구문 검사: {'ON' if cfg.get('syntax_check', True) else 'OFF'})",
        flush=True,
    )
    while not _stop.is_set():
        cfg = get_dev_autoreload()
        if not cfg.get("enabled"):
            baseline = _snapshot()
            watch = _WatchState()
            if _stop.wait(timeout=5):
                break
            continue
        if os.environ.get(SUPERVISED_ENV) != "1":
            if _stop.wait(timeout=5):
                break
            continue

        current = _snapshot()
        now = time.monotonic()
        watch, action, changed = _tick(
            watch,
            baseline,
            current,
            now,
            cfg["settle_sec"],
            syntax_check=bool(cfg.get("syntax_check", True)),
        )

        if action == "syntax_hold" and not watch.syntax_block_logged:
            _, err = _python_syntax_ok(changed)
            if err:
                print(f"[autoreload] 구문 오류 — 재기동 보류: {err}", flush=True)
                watch.syntax_block_logged = True

        if action == "restart":
            _trigger_restart(changed)
            return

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