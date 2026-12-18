"""클라우드 서버 완전 정지(halt) · 재개(unhalt).

power off 는 프로세스만 끝내고 systemd / autodeploy(30초)가 다시 띄울 수 있다.
halt 는 server_halt.flag 를 남기고 ai-stock·autodeploy 타이머를 멈춰 재기동을 막는다.
로컬 PC로 전환할 때 클라우드에서 먼저 halt 한다.
"""

from __future__ import annotations

import os

from utils.server_halt import (
    clear_halt,
    halt_info,
    is_halted,
    set_halt,
    start_cloud_units,
    stop_cloud_units,
)


def handle_halt(args: list[str]) -> str:
    """halt | halt status | halt clear | unhalt"""
    sub = (args[0].lower() if args else "").strip()

    if sub in ("", "now", "server"):
        return _do_halt()
    if sub in ("status", "st", "?"):
        return _status()
    if sub in ("clear", "off", "resume"):
        return _do_unhalt()
    return (
        "사용법:\n"
        "  halt - 클라우드 봇·autodeploy 완전 정지 (재기동 안 함)\n"
        "  halt status - 정지 플래그 상태\n"
        "  halt clear | unhalt - 플래그 해제 후 서비스 재기동\n"
        "\n"
        "참고: power off 는 프로세스만 종료합니다. Oracle 에서는 systemd·"
        "autodeploy가 다시 띄울 수 있어, 로컬로 전환할 때는 halt 를 쓰세요."
    )


def handle_unhalt(_args: list[str] | None = None) -> str:
    return _do_unhalt()


def _status() -> str:
    if not is_halted():
        return "서버 halt: OFF (정상 가동 가능 상태)"
    info = halt_info() or {}
    at = info.get("at") or "?"
    reason = info.get("reason") or ""
    by = info.get("by") or ""
    lines = ["서버 halt: ON", f"* 시각: {at}"]
    if reason:
        lines.append(f"* 사유: {reason}")
    if by:
        lines.append(f"* by: {by}")
    lines.append("* 플래그: config/data/server_halt.flag")
    return "\n".join(lines)


def _do_unhalt() -> str:
    had = clear_halt()
    unit_lines = start_cloud_units()
    head = "halt 플래그를 해제했습니다." if had else "halt 플래그는 없었습니다."
    body = "\n".join(unit_lines) if unit_lines else "(systemd 조작 결과 없음)"
    return (
        f"{head}\n{body}\n\n"
        "봇이 이미 꺼져 있으면 SSH에서:\n"
        "sudo systemctl start ai-stock\n"
        "sudo systemctl enable --now ai-stock-autodeploy.timer"
    )


def _do_halt() -> str:
    """플래그 기록 → 정리 알림 → systemd 정지 → 프로세스 종료 (반환하지 않음)."""
    set_halt(reason="telegram halt", by="telegram")
    from telegram.app_shutdown import _shutdown  # noqa: PLC0415

    print("서버 완전 정지(halt) 명령 수신", flush=True)
    _shutdown(
        "프로그램이 완전 정지되었습니다. (halt)\n"
        "systemd·autodeploy 재기동이 차단됩니다.\n"
        "로컬 PC: git pull 후 python main.py\n"
        "클라우드 재개: halt clear 또는 SSH에서 플래그 삭제 후 systemctl start"
    )
    for line in stop_cloud_units():
        print(f"[halt] {line}", flush=True)
    os._exit(0)
    return ""  # pragma: no cover
