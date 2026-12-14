"""운영 실패·오류 이벤트 기록 — AI 시스템 브리핑·자동 수정의 근거.

기록: logs/ops/events.jsonl
  {"at": ISO, "source": "autobuy", "level": "error", "message": "..."}
"""

from __future__ import annotations

import json
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
EVENTS_PATH = _ROOT / "logs" / "ops" / "events.jsonl"
_lock = threading.Lock()
_MAX_MESSAGE = 500


def record_ops_event(
    source: str,
    message: str,
    *,
    level: str = "error",
) -> None:
    """실패·예외 한 건을 append. 기록 실패는 무시(본 업무 방해 금지)."""
    row = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "source": str(source or "unknown")[:80],
        "level": str(level or "error")[:20],
        "message": str(message or "")[:_MAX_MESSAGE],
    }
    try:
        EVENTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, ensure_ascii=False) + "\n"
        with _lock:
            with EVENTS_PATH.open("a", encoding="utf-8") as f:
                f.write(line)
    except OSError:
        pass


def load_ops_events(*, days: int = 7, max_items: int = 40) -> list[dict]:
    """최근 N일 이벤트 (오래된 것→최신, 최대 max_items)."""
    if not EVENTS_PATH.is_file():
        return []
    since = date.today() - timedelta(days=max(1, days))
    since_s = f"{since:%Y-%m-%d}"
    out: list[dict] = []
    try:
        lines = EVENTS_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        at = str(row.get("at") or "")
        if at[:10] < since_s:
            continue
        out.append(
            {
                "at": at,
                "source": str(row.get("source") or ""),
                "level": str(row.get("level") or "error"),
                "message": str(row.get("message") or "")[:_MAX_MESSAGE],
            }
        )
    return out[-max_items:]
