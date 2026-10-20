"""텔레그램 수·발신 터미널 로그."""

from __future__ import annotations

_MAX_CHARS = 8000


def _truncate(text: str) -> str:
    if len(text) <= _MAX_CHARS:
        return text
    return f"{text[:_MAX_CHARS]}\n...(총 {len(text)}자, 생략)"


def log_incoming(text: str) -> None:
    body = _truncate(str(text).strip())
    if not body:
        return
    print("[telegram ←]", flush=True)
    for line in body.splitlines():
        print(f"  {line}", flush=True)


def log_outgoing(text: str) -> None:
    body = _truncate(str(text))
    if not body:
        return
    print("[telegram →]", flush=True)
    for line in body.splitlines():
        print(f"  {line}", flush=True)
