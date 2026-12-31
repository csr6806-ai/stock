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
_DATA = _ROOT / "config" / "data"
_lock = threading.Lock()
MAX_EVENTS = 2000
_KST = ZoneInfo("Asia/Seoul")
_TICKER_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_NAME_PAREN_CODE_RE = re.compile(r"([^\s\(\)\[\]:/·|]{1,40}?)\s*\(\s*(\d{6})\s*\)")
_TITLE_RE = re.compile(r"\[(\d+)\]\s*(.+)")

_CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("ERROR", ("오류", "실패", "error", "fail", "exception")),
    ("BUY", ("매수", "auto buy", "자동 매수", "추매")),
    ("SELL", ("매도", "익절", "청산", "deferred")),
    ("STOP", ("손절", "auto_stop", "스탑", "트레일")),
    ("BRIEFING", ("브리핑", "점검", "복기", "daily_briefing")),
    ("SCHEDULE", ("스케줄", "nextday", "추천", "recm", "watch", "모닝", "픽")),
    ("DEPLOY", ("배포", "cloud", "롤백", "deploy")),
]
_TRADE_CATEGORIES = {"BUY", "SELL", "STOP"}
_ERROR_MARKERS = ("오류", "실패", "error", "fail", "exception")


def _now_kst_iso() -> str:
    return datetime.now(_KST).isoformat(timespec="seconds")


def extract_tickers(text: str) -> list[str]:
    seen: list[str] = []
    for m in _TICKER_RE.finditer(text or ""):
        code = m.group(1)
        if code not in seen:
            seen.append(code)
    return seen[:20]


def extract_names(text: str) -> list[str]:
    """본문에서 종목명만 추출 — `삼성전자(005930)` 형태 및 명시적 종목명 토큰."""
    seen: list[str] = []
    for m in _NAME_PAREN_CODE_RE.finditer(text or ""):
        name = (m.group(1) or "").strip(" ·,./")
        if name and name not in seen and not name.isdigit():
            seen.append(name)
    return seen[:20]


def local_code_name_map() -> dict[str, str]:
    """브로커 호출 없이 로컬 JSON으로 코드→종목명. TTL 무시."""
    out: dict[str, str] = {}

    def _put(code: object, name: object) -> None:
        c = str(code or "").strip().zfill(6)
        n = str(name or "").strip()
        if len(c) == 6 and c.isdigit() and n:
            out[c] = n

    for path, walker in (
        (_DATA / "stock_name_index.json", None),
        (_DATA / "auto_stops.json", "auto_stops"),
        (_DATA / "deferred_sells.json", "deferred"),
        (_DATA / "external_accounts.json", "external"),
    ):
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            continue
        if path.name == "stock_name_index.json":
            for e in (data.get("entries") if isinstance(data, dict) else None) or []:
                if isinstance(e, dict):
                    _put(e.get("code") or e.get("stk_cd"), e.get("name") or e.get("stk_nm"))
        elif walker == "auto_stops":
            for e in (data.get("items") if isinstance(data, dict) else None) or []:
                if isinstance(e, dict):
                    _put(e.get("stk_cd"), e.get("stk_nm"))
        elif walker == "deferred":
            for batch in (data.get("items") if isinstance(data, dict) else None) or []:
                if not isinstance(batch, dict):
                    continue
                for order in batch.get("orders") or []:
                    if isinstance(order, dict):
                        _put(order.get("code"), order.get("name"))
        elif walker == "external":
            accounts = data.get("accounts") if isinstance(data, dict) else None
            if isinstance(accounts, dict):
                for acct in accounts.values():
                    if not isinstance(acct, dict):
                        continue
                    for h in acct.get("holdings") or []:
                        if isinstance(h, dict):
                            _put(h.get("code"), h.get("name"))
    return out


def scrub_stock_codes(text: str, name_map: dict[str, str] | None = None) -> str:
    """표시용: `종목명(코드)` → 종목명, 알려진 6자리 코드 → 종목명(없으면 제거)."""
    name_map = name_map or {}
    raw = text or ""

    def _paren(m: re.Match[str]) -> str:
        return (m.group(1) or "").strip()

    scrubbed = _NAME_PAREN_CODE_RE.sub(_paren, raw)

    def _bare(m: re.Match[str]) -> str:
        code = m.group(1)
        return name_map.get(code, "")

    scrubbed = _TICKER_RE.sub(_bare, scrubbed)
    scrubbed = re.sub(r"[ \t]{2,}", " ", scrubbed)
    scrubbed = re.sub(r" *\n *", "\n", scrubbed)
    return scrubbed.strip()


def resolve_names_for_text(text: str, name_map: dict[str, str] | None = None) -> list[str]:
    """필터·표시용 종목명 목록 (코드는 포함하지 않음)."""
    name_map = name_map or local_code_name_map()
    names = extract_names(text)
    for code in extract_tickers(text):
        nm = name_map.get(code, "")
        if nm and nm not in names:
            names.append(nm)
    return names[:20]


def looks_like_error(text: str) -> bool:
    blob = (text or "").lower()
    return any(marker in blob for marker in _ERROR_MARKERS)


def _is_changelog_notice(text: str) -> bool:
    return "변경이력" in str(text or "")


def display_category(stored: str, text: str) -> str:
    """이미 저장된 매수·매도·손절 표시가 실제로는 오류 문구면 오류로 바로잡는다."""
    if _is_changelog_notice(text):
        return "DEPLOY"
    cat = str(stored or "INFO").upper() or "INFO"
    if cat in _TRADE_CATEGORIES and looks_like_error(text):
        return "ERROR"
    return cat


def classify_category(text: str, *, hint: str = "") -> str:
    if _is_changelog_notice(f"{hint}\n{text}"):
        return "DEPLOY"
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
        name_map = local_code_name_map()
        raw_title = (title or _title_from_body(text))[:160]
        row = {
            "ts": _now_kst_iso(),
            "category": cat,
            # 원문 보관(이후 종목명 해석용) — API 응답 시에만 코드 스크럽
            "title": raw_title[:160],
            "body": text[:8000],
            "tickers": extract_tickers(text),  # 내부 해석용(로드 시 종목명으로 변환)
            "names": resolve_names_for_text(text, name_map),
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
        # Supabase 동기화(설정 시에만). 큐에만 넣고 즉시 반환 — 네트워크 대기로 매매를 막지 않음.
        try:
            from utils.supabase_sync import push_event_best_effort

            push_event_best_effort(row)
        except Exception:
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
    # 검색어가 6자리 코드면 종목명으로 바꿔 필터 (표현·필터는 종목명 기준)
    name_map = local_code_name_map()
    if query and re.fullmatch(r"\d{6}", query):
        query = (name_map.get(query) or "").lower()
        if not query:
            return []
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
        raw_title = str(row.get("title") or "")
        raw_body = str(row.get("body") or "")
        stored_names = [str(n) for n in (row.get("names") or []) if n]
        names = stored_names or resolve_names_for_text(f"{raw_title}\n{raw_body}", name_map)
        stored_cat = str(row.get("category") or "INFO").upper()
        item = {
            "ts": str(row.get("ts") or ""),
            "category": display_category(stored_cat, f"{raw_title}\n{raw_body}"),
            "title": scrub_stock_codes(raw_title, name_map)[:160],
            "body": scrub_stock_codes(raw_body, name_map)[:8000],
            "names": names[:20],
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
            blob = f"{item['title']}\n{item['body']}\n{' '.join(item['names'])}".lower()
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
