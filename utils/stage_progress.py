"""텔레그램 단계 안내 — 한 줄 요약 대신 무엇을/왜 하는지 3줄 전후."""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import contextmanager
from typing import Iterator


def format_stage(prefix: str, title: str, *bullets: str) -> str:
    """예: [recmtotal] AI CIO … + 행동 설명 2~3줄."""
    lines = [f"{prefix} {title}".rstrip()]
    for b in bullets:
        text = str(b or "").strip()
        if text:
            lines.append(f"· {text}")
    return "\n".join(lines)


def emit(progress: Callable[[str], None] | None, message: str) -> None:
    if progress and message:
        progress(message)


@contextmanager
def stage(
    progress: Callable[[str], None] | None,
    prefix: str,
    title: str,
    *bullets: str,
    report_elapsed: bool = True,
    slow_sec: float = 60.0,
) -> Iterator[None]:
    """시작 안내 → 작업 → (느리면) 소요 시간 한 줄."""
    emit(progress, format_stage(prefix, title, *bullets))
    t0 = time.monotonic()
    try:
        yield
    finally:
        if not report_elapsed or not progress:
            return
        elapsed = time.monotonic() - t0
        if elapsed >= slow_sec:
            emit(
                progress,
                format_stage(
                    prefix,
                    f"{title.split('(')[0].strip()} 완료 · {elapsed:.0f}초",
                    "외부 AI 응답·네트워크 대기 구간입니다. 신호 품질을 위해 단계를 생략하지 않습니다.",
                ),
            )
