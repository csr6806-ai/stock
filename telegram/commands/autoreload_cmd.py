"""autoreload · devreload — 소스 변경 시 자동 재기동 (main.py 감독 실행 시)."""

from __future__ import annotations

import os

from utils.dev_autoreload import refresh_dev_autoreload
from utils.process_control import SUPERVISED_ENV
from utils.settings import get_dev_autoreload, set_dev_autoreload_enabled

_SEP = "===================="


def _supervised() -> bool:
    return os.environ.get(SUPERVISED_ENV) == "1"


def handle_autoreload(args: list[str]) -> str:
    sub = (args[0].lower() if args else "status").strip()

    if sub in ("status", "stts", "?"):
        cfg = get_dev_autoreload()
        on = cfg.get("enabled", False)
        sup = _supervised()
        lines = [
            _SEP,
            "[1] 소스 자동 재기동 (autoreload)",
            _SEP,
            f"* 상태: [{'ON' if on else 'OFF'}]",
            f"* 감독 프로세스: {'연결됨 (main.py)' if sup else '없음 — 자동 재기동 불가'}",
            f"* 감시 주기: {cfg['poll_sec']}초 · 안정 대기: {cfg['settle_sec']}초 (이 시간 동안 추가 저장 없을 때만 재기동)",
            f"* 구문 검사: [{'ON' if cfg.get('syntax_check', True) else 'OFF'}] (변경 .py 파싱 실패 시 재기동 보류)",
            "* 추적: changelog 와 동일 (.py·.md·.mdc, config/data 런타임 JSON 제외)",
            "* Cursor/에이전트 다파일 순차 저장 시 타이머가 저장마다 리셋되어 중간 재기동을 피합니다.",
            "> autoreload on | off",
        ]
        return "\n".join(lines)

    if sub == "on":
        if not _supervised():
            return (
                "자동 재기동을 켤 수 없습니다.\n"
                "main.py 감독 프로세스로 실행 중일 때만 동작합니다. "
                "(IDE에서 python main.py 로 시작했는지 확인하세요.)"
            )
        set_dev_autoreload_enabled(True)
        refresh_dev_autoreload()
        return "\n".join(
            [
                _SEP,
                "[1] autoreload [ON]",
                _SEP,
                f"* 마지막 저장 후 {get_dev_autoreload()['settle_sec']}초간 변경 없을 때 restart (구문 오류 시 보류)",
                "> autoreload off 로 끄기",
            ],
        )

    if sub == "off":
        set_dev_autoreload_enabled(False)
        refresh_dev_autoreload()
        return "\n".join(
            [
                _SEP,
                "[1] autoreload [OFF]",
                _SEP,
                "* 소스 변경 감시 중지 (수동 restart 만 가능)",
            ],
        )

    return "사용법: autoreload | autoreload on | autoreload off (별칭: devreload)"