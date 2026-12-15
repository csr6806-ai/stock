"""대시보드용 텔레그램·스케줄 이벤트 JSONL 싱크.

경로: logs/dashboard_events.jsonl (최근 MAX_EVENTS 건 유지, 일 단위 로테이션).
기록 실패는 절대 호출부를 깨지 않는다.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

_ROOT = Path(__file__).resolve().parent.parent
EVENTS_PATH = _ROOT / "logs" / "dashboard_events.jsonl"
_lock = threading.Lock()
MAX_EVENTS = 2000
_KST = ZoneInfo("Asia/Seoul")
_TICKER_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_TITLE_RE = re.compile(r"\[(\d+)\]\s*(.+)")

_CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("BUY", ("매수", "auto buy", "자동 매수", "추매")),
    ("SELL", ("매도", "익절", "청산", "deferred")),
    ("STOP", ("손절", "auto_stop", "스탑", "트레일")),
    ("BRIEFING", ("브리핑", "점검", "복기", "daily_briefing")),
    ("SCHEDULE", ("스케줄", "nextday", "추천", "recm", "watch", "모닝", "픽")),
    ("DEPLOY", ("배포", "cloud", "롤백", "deploy")),
    ("ERROR", ("오류", "실패", "error", "fail", "exception")),
]


def _now_kst_iso() -> str:
    return datetime.now(_KST).isoformat(timespec="seconds")


def extract_tickers(text: str) -> list[str]:
    seen: list[str] = []
    for m in _TICKER_RE.finditer(text or ""):
        code = m.group(1)
        if code not in seen:
            seen.append(code)
    return seen[:20]


def classify_category(text: str, *, hint: str = "") -> str:
    blob = f"{hint}\n{text}".lower()
    for cat, keys in _CATEGORY_RULES:
        if any(k.lower() in blob for k in keys):
            return cat
    return "INFO"


def _title_from_body(text: str) -> str:
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("="):
            continue
        m = _TITLE_RE.match(s)
        if m:
            return m.group(2).strip()[:120]
        return s[:120]
    return "알림"


def _rotate_if_needed(path: Path) -> None:
    """날짜가 바뀌었거나 줄 수가 많으면 이전 파일을 보관하고 캡."""
    if not path.is_file():
        return
    try:
        stat = path.stat()
        mtime = datetime.fromtimestamp(stat.st_mtime, tz=_KST).date()
        today = datetime.now(_KST).date()
        if mtime < today:
            dest = path.with_name(f"dashboard_events_{mtime:%Y%m%d}.jsonl")
            if not dest.exists():
                path.replace(dest)
            return
        # size cap by line count (cheap approx via read)
        lines = path.read_text(encoding="utf-8").splitlines()
        if len(lines) > MAX_EVENTS:
            keep = lines[-MAX_EVENTS:]
            path.write_text("\n".join(keep) + "\n", encoding="utf-8")
    except OSError:
        pass


def record_dashboard_event(
    body: str,
    *,
    category: str | None = None,
    title: str | None = None,
    source: str = "telegram",
) -> None:
    """이벤트 1건 append. 모든 예외 삼킴."""
    try:
        text = str(body or "").strip()
        if not text:
            return
        cat = (category or classify_category(text)).upper()
        row = {
            "ts": _now_kst_iso(),
            "category": cat,
            "title": (title or _title_from_body(text))[:160],
            "body": text[:8000],
            "tickers": extract_tickers(text),
            "source": str(source or "telegram")[:40],
        }
        line = json.dumps(row, ensure_ascii=False) + "\n"
        with _lock:
            EVENTS_PATH.parent.mkdir(parents=True, exist_ok=True)
            _rotate_if_needed(EVENTS_PATH)
            with EVENTS_PATH.open("a", encoding="utf-8") as fh:
                fh.write(line)
            # soft cap after append
            try:
                lines = EVENTS_PATH.read_text(encoding="utf-8").splitlines()
                if len(lines) > MAX_EVENTS:
                    EVENTS_PATH.write_text("\n".join(lines[-MAX_EVENTS:]) + "\n", encoding="utf-8")
            except OSError:
                pass
    except Exception:
        pass


def load_dashboard_events(
    *,
    category: str | None = None,
    q: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """최신순 이벤트. 파일 없거나 깨져도 []."""
    if not EVENTS_PATH.is_file():
        return []
    try:
        raw_lines = EVENTS_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    cat = (category or "").strip().upper()
    query = (q or "").strip().lower()
    out: list[dict] = []
    for line in reversed(raw_lines):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        item = {
            "ts": str(row.get("ts") or ""),
            "category": str(row.get("category") or "INFO").upper(),
            "title": str(row.get("title") or "")[:160],
            "body": str(row.get("body") or "")[:8000],
            "tickers": [str(t) for t in (row.get("tickers") or []) if t][:20],
            "source": str(row.get("source") or "")[:40],
        }
        if cat and cat not in ("ALL", "전체") and item["category"] != cat:
            # map UI groups
            if cat == "SELL" and item["category"] in ("SELL", "STOP"):
                pass
            elif cat == "SCHEDULE" and item["category"] in ("SCHEDULE", "BRIEFING"):
                pass
            elif cat == "DEPLOY" and item["category"] in ("DEPLOY", "ERROR"):
                pass
            else:
                continue
        if query:
            blob = f"{item['title']}\n{item['body']}\n{' '.join(item['tickers'])}".lower()
            if query not in blob:
                continue
        out.append(item)
        if len(out) >= max(1, min(limit, 500)):
            break
    return out


def event_file_mtime() -> float:
    try:
        return EVENTS_PATH.stat().st_mtime if EVENTS_PATH.is_file() else 0.0
    except OSError:
        return 0.0
