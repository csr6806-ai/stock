"""드라이브적용 — Drive dev_prompts 미적용 파일을 날짜순으로 읽고 적용.

  드라이브적용          미적용 파일을 오래된 것부터 순차 적용
  드라이브적용 list     적용/미적용 목록만
  드라이브적용 status   진행 상태
  드라이브적용 stop     현재 파일 이후 중지
"""

from __future__ import annotations

from telegram.drive_apply_worker import (
    format_list,
    format_status,
    is_running,
    request_stop,
    scan_drive,
    start_apply_thread,
)
from utils import google_drive


def handle_drive_apply(command: str) -> str:
    raw = command.strip().lstrip("/")
    rest = raw
    for prefix in ("드라이브적용", "드라이브 적용", "driveapply", "drive apply"):
        if raw.lower().startswith(prefix.lower()) or raw.startswith(prefix):
            rest = raw[len(prefix) :].strip()
            break
    sub = rest.split()[0].lower() if rest else ""

    if sub in ("status", "상태"):
        return format_status()
    if sub in ("stop", "중지", "취소"):
        if not is_running():
            return "[드라이브적용] 실행 중이 아닙니다."
        request_stop()
        return "[드라이브적용] 현재 파일 적용이 끝나면 중지합니다."
    if sub in ("list", "목록", "ls"):
        if not google_drive.credentials_ready():
            return "[드라이브적용] " + google_drive.auth_help()
        try:
            return format_list(scan_drive())
        except Exception as exc:
            return f"[드라이브적용] 목록 조회 실패: {exc}"

    if is_running():
        return "[드라이브적용] 이미 실행 중입니다. `드라이브적용 status` 로 확인하세요."
    if not google_drive.credentials_ready():
        return "[드라이브적용] " + google_drive.auth_help()
    if not start_apply_thread():
        return "[드라이브적용] 이미 실행 중입니다."
    return "[드라이브적용] 시작했습니다. 미적용 파일을 날짜순으로 읽고 적용합니다."
