"""gitpush — 텔레그램에서 소스 변경을 GitHub(csr6806-ai/stock, main)에 업로드 (utils/git_sync.py).

  gitpush [커밋 메시지]   변경 감지 → 보안 검사 → 커밋 → push (메시지 생략 시 auto: sync source code 날짜시간)
  gitpush status          업로드 대기 파일·미전송 커밋·마지막 커밋
앞에 '/' 는 있어도 없어도 된다. push 는 백그라운드에서 돌고 결과를 따로 보낸다.
"""

from __future__ import annotations

import threading

from telegram.tel_send import send_message
from utils import git_sync

_busy = threading.Lock()


def handle_gitpush(command: str) -> str:
    rest = command.strip().lstrip("/")[len("gitpush"):].strip()
    if rest.lower() == "status":
        return git_sync.status_text()
    if not _busy.acquire(blocking=False):
        return "[Git Sync] 이미 업로드가 진행 중입니다."

    def _job() -> None:
        try:
            result = git_sync.sync(rest or None, notify=False)
            send_message(result.message)
        finally:
            _busy.release()

    threading.Thread(target=_job, name="gitpush", daemon=True).start()
    return "[Git Sync] 변경 사항 확인 → 보안 검사 → GitHub 업로드를 시작합니다…"
