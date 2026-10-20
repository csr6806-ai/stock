"""주문 시점 전략 이름 (체결 로그용)."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

_strategy: ContextVar[str] = ContextVar("trade_strategy", default="")


def current_strategy() -> str:
    name = _strategy.get().strip()
    return name if name else "telegram"


@contextmanager
def strategy_scope(name: str):
    token = _strategy.set(name.strip())
    try:
        yield
    finally:
        _strategy.reset(token)
