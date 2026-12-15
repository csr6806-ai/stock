"""분석/매매 진단 단일 실행 게이트 + 스케줄 대기열.

동시에 하나의 분석만 돌린다. 정기 스케줄(auto buy/sell 등)이 락에 걸리면
대기열에 넣고, 현재 작업이 끝나는 즉시 handoff 로 이어서 실행한다.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable

BUSY_MESSAGE = "이미 분석이 진행 중입니다. 완료 후 다시 시도해 주세요."

analysis_lock = threading.Lock()
_pending_lock = threading.Lock()
_pending_jobs: deque[tuple[str, Callable[[], None]]] = deque()
_notify: Callable[[str], None] | None = None


def set_notify(fn: Callable[[str], None] | None) -> None:
    """handoff 알림 콜백 (보통 telegram send_message). 테스트에서 교체 가능."""
    global _notify
    _notify = fn


def pending_analysis_names() -> list[str]:
    with _pending_lock:
        return [name for name, _ in _pending_jobs]


def clear_pending_analysis() -> None:
    with _pending_lock:
        _pending_jobs.clear()


def enqueue_analysis(name: str, job: Callable[[], None]) -> None:
    """같은 이름 job 은 최신으로 교체해 중복 스케줄 폭주를 막는다."""
    with _pending_lock:
        kept = [(n, j) for n, j in _pending_jobs if n != name]
        _pending_jobs.clear()
        _pending_jobs.extend(kept)
        _pending_jobs.append((name, job))


def release_analysis_lock() -> None:
    """analysis_lock 을 직접 acquire 한 쪽은 Lock.release 대신 이 함수로 해제한다."""
    with _pending_lock:
        nxt = _pending_jobs.popleft() if _pending_jobs else None
        remaining = len(_pending_jobs)
    if nxt is None:
        analysis_lock.release()
        return
    name, job = nxt
    print(f"[analysis] handoff → {name} (대기열 잔여 {remaining}건)", flush=True)
    try:
        if _notify is not None:
            _notify(f"[{name}] 대기 중이던 작업을 이어서 시작합니다.")
    except Exception:
        pass
    _spawn_held_lock(name, job)


def start_analysis(name: str, job: Callable[[], None], *, defer_if_busy: bool = False) -> str | None:
    """분석 락을 잡고 job 을 백그라운드 실행. busy 면 안내 문자열(또는 대기열 등록)."""
    if analysis_lock.acquire(blocking=False):
        _spawn_held_lock(name, job)
        return None
    if defer_if_busy:
        enqueue_analysis(name, job)
        return (
            f"다른 분석이 진행 중이라 {name}을(를) 대기열에 넣었습니다. "
            "현재 분석이 끝나면 바로 이어서 실행합니다."
        )
    return BUSY_MESSAGE


def _spawn_held_lock(name: str, job: Callable[[], None]) -> None:
    """호출 시점에 analysis_lock 이 이미 잡혀 있어야 한다."""

    def runner() -> None:
        try:
            job()
        except Exception as exc:
            print(f"[{name}] 오류: {exc}", flush=True)
            try:
                from utils.ops_events import record_ops_event

                record_ops_event(name, str(exc), level="error")
            except Exception:
                pass
            try:
                if _notify is not None:
                    _notify(f"[{name}] 실패: {exc}")
            except Exception:
                pass
        finally:
            release_analysis_lock()

    threading.Thread(target=runner, name=name, daemon=True).start()
