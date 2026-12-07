"""실시간 신호 디바운싱 — 동일 종목 단기 재트리거·재연결 스냅샷 폭주 차단.

realtime/ 전용 (수신·정제). 전략·주문은 trading/ 이 맡는다.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


@dataclass
class DebounceStats:
    blocked: int = 0
    snapshot_blocked: int = 0
    passed: int = 0

    def reset(self) -> None:
        self.blocked = 0
        self.snapshot_blocked = 0
        self.passed = 0


@dataclass
class SignalDebouncer:
    """종목(+선택 키) 단위 쿨다운. allow() → True 면 통과."""

    cooldown_sec: float = 30.0
    suppress_snapshot_sec: float = 30.0
    _last: dict[str, float] = field(default_factory=dict)
    _snapshot_until: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock)
    stats: DebounceStats = field(default_factory=DebounceStats)

    def mark_reconnect(self, *, now: float | None = None) -> None:
        """WebSocket 재연결·로그인 직후 스냅샷 억제 창 시작."""
        now = time.monotonic() if now is None else now
        with self._lock:
            self._snapshot_until = now + max(0.0, float(self.suppress_snapshot_sec))

    def in_snapshot_suppress(self, *, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            return now < self._snapshot_until

    def allow(
        self,
        code: str,
        *,
        event: str = "",
        key: str = "",
        now: float | None = None,
        is_snapshot: bool = False,
    ) -> bool:
        """동일 code(+key) 가 cooldown 이내면 False. 스냅샷 억제 창이면 False."""
        code = str(code or "").strip()
        if not code:
            return False
        now = time.monotonic() if now is None else now
        with self._lock:
            if is_snapshot or str(event) in ("조회", "초기"):
                if now < self._snapshot_until:
                    self.stats.snapshot_blocked += 1
                    return False
            slot = f"{key}:{code}" if key else code
            last = self._last.get(slot, 0.0)
            if self.cooldown_sec > 0 and (now - last) < self.cooldown_sec:
                self.stats.blocked += 1
                return False
            self._last[slot] = now
            self.stats.passed += 1
            return True

    def reset_stats(self) -> None:
        with self._lock:
            self.stats.reset()


_default: SignalDebouncer | None = None
_default_lock = threading.Lock()


def get_debouncer(*, cooldown_sec: float | None = None, suppress_sec: float | None = None) -> SignalDebouncer:
    """프로세스 공용 디바운서. settings 변경은 refresh_from_settings() 로 반영."""
    global _default
    with _default_lock:
        if _default is None:
            cd, sp = _settings_secs()
            _default = SignalDebouncer(
                cooldown_sec=cooldown_sec if cooldown_sec is not None else cd,
                suppress_snapshot_sec=suppress_sec if suppress_sec is not None else sp,
            )
        elif cooldown_sec is not None:
            _default.cooldown_sec = float(cooldown_sec)
        return _default


def refresh_from_settings() -> SignalDebouncer:
    cd, sp = _settings_secs()
    d = get_debouncer()
    d.cooldown_sec = cd
    d.suppress_snapshot_sec = sp
    return d


def _settings_secs() -> tuple[float, float]:
    try:
        from utils.settings import get_realtime_timing

        cfg = get_realtime_timing()
        cd = max(0.0, float(cfg.get("debounce_sec", 30)))
        if not bool(cfg.get("suppress_reconnect_snapshot", True)):
            return cd, 0.0
        return cd, cd
    except Exception:
        return 30.0, 30.0
