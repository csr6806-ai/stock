"""대기 고도화 md 가 있으면 텔레그램으로 Cursor 기동 안내.

Windows 작업 스케줄러·exit_scheduler 등으로 주기 실행.
Cursor 가 꺼져 있어도 알림만 보내며, Cloud Agent 일일 타이머가 실제 구현을 수행한다.

  python scripts/notify_dev_prompt_queue.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

_FLAG = _ROOT / "logs" / "changes" / "dev_prompt_queue_notify.json"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    from utils.dev_prompt_queue import pending_files, status_text

    pending = pending_files()
    if not pending:
        print(status_text())
        return 0

    names = [p["file"] for p in pending]
    prev: dict = {}
    if _FLAG.exists():
        try:
            prev = json.loads(_FLAG.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            prev = {}
    if prev.get("files") == names:
        print("already notified for same queue")
        return 0

    lines = [
        "====================",
        "[1] 고도화 프롬프트 대기",
        f"* 대기: {len(pending)}건 (날짜순 처리 필요)",
    ]
    for i, p in enumerate(pending[:10], 1):
        lines.append(f"- {i}. {p['file']}")
    if len(pending) > 10:
        lines.append(f"- … 외 {len(pending) - 10}건")
    lines += [
        "> 텔레그램 `드라이브적용` 또는 Cloud Agent 일일 점검이 미적용 파일을 날짜순 구현합니다.",
        "> 로컬 Cursor를 열면 session 대기열도 함께 주입됩니다.",
        "====================",
    ]
    text = "\n".join(lines)
    print(text)
    try:
        from telegram.tel_send import send_message

        send_message(text)
    except Exception as exc:  # noqa: BLE001
        print(f"telegram failed: {exc}", flush=True)
        return 1
    _FLAG.parent.mkdir(parents=True, exist_ok=True)
    _FLAG.write_text(json.dumps({"files": names}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
