"""같은 종목 매도 주문이 겹치지 않게 짧게 표시한다.

자동 청산이 주문을 넣은 직후 보유기간 스케줄이 같은 수량을 다시 내면
매도가능수량 부족(800033)이 난다. 주문 성공 뒤에는 잠시 표시를 유지한다.
"""

from __future__ import annotations

import threading
import time

from utils.formatters import normalize_stk_cd

_LOCK = threading.Lock()
_CLAIMS: dict[str, float] = {}
_HOLD_SEC = 45.0


def claim_sell(code: str, *, hold_sec: float = _HOLD_SEC) -> bool:
    """표시를 잡으면 True. 이미 다른 매도가 진행 중이면 False."""
    key = normalize_stk_cd(code)
    if not key:
        return True
    now = time.monotonic()
    with _LOCK:
        until = _CLAIMS.get(key, 0.0)
        if until > now:
            return False
        _CLAIMS[key] = now + max(1.0, float(hold_sec))
        return True


def release_sell(code: str) -> None:
    key = normalize_stk_cd(code)
    if not key:
        return
    with _LOCK:
        _CLAIMS.pop(key, None)


def sell_claimed(code: str) -> bool:
    key = normalize_stk_cd(code)
    if not key:
        return False
    now = time.monotonic()
    with _LOCK:
        until = _CLAIMS.get(key, 0.0)
        if until <= now:
            _CLAIMS.pop(key, None)
            return False
        return True


def reset_sell_claims() -> None:
    with _LOCK:
        _CLAIMS.clear()
