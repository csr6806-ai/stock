"""보유기간 매도 시도 기록.

스케줄이 기한 종목을 팔 때마다 성공·실패와 증권사 응답을 남긴다.
대시보드는 이 파일만 읽어 실패 사유를 보여 준다. 주문은 하지 않는다.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

_ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = _ROOT / "logs" / "review" / "hold_expiry_sells.jsonl"
_LOCK = threading.RLock()
_KST = ZoneInfo("Asia/Seoul")
_KEEP = 400

_PHASE_LABEL = {
    "close": "보유기간 검증 15:15",
    "catchup": "보유기간 미매도 청산 10:00",
}

_FAIL_LINE = re.compile(
    r"\[hold_expiry\]\s+(?P<name>.+?)\s+매도 (?:실패|오류|예외):\s*(?P<msg>.+)$"
)


def explain_sell_failure(message: str) -> tuple[str, str]:
    """증권사·주문 오류를 쉬운 설명과 다음 확인으로 바꾼다."""
    text = str(message or "").strip() or "증권사 응답이 비어 있습니다."
    if "800033" in text or "매도가능수량" in text:
        return (
            "증권사가 지금 팔 수 있는 수량이 주문 수량보다 적다고 주문을 거절했습니다.",
            "미체결 매도 주문이 남아 있는지, 팔 수 있는 수량이 보유 수량과 같은지 확인하세요.",
        )
    if "토큰" in text or "8005" in text or "로그인" in text:
        return (
            "로그인 정보가 유효하지 않아 매도 주문을 넣지 못했습니다.",
            "봇 로그인을 다시 한 뒤 보유기간 점검을 다시 확인하세요.",
        )
    if "장" in text and ("아니" in text or "마감" in text or "시간" in text):
        return (
            "주문 가능한 장 시간이 아니라 매도 주문이 거절되었습니다.",
            "다음 거래일 10:00 미매도 청산에서 다시 시도되는지 확인하세요.",
        )
    return (
        "매도 주문이 실패했습니다.",
        "아래 증권사 응답을 확인하고, 수량이 남아 있으면 미체결 주문을 점검하세요.",
    )


def _now_iso(stamp: datetime | None = None) -> str:
    when = stamp or datetime.now(_KST)
    if when.tzinfo is None:
        when = when.replace(tzinfo=_KST)
    else:
        when = when.astimezone(_KST)
    return when.isoformat(timespec="seconds")


def record_hold_sell(row: dict[str, Any], *, path: Path | None = None) -> None:
    """한 종목의 보유기간 매도 결과를 추가한다. 기록 실패는 매도를 막지 않는다."""
    target = path or LOG_PATH
    payload = dict(row)
    payload.setdefault("at", _now_iso())
    try:
        with _LOCK:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
            _trim_unlocked(target)
    except OSError as exc:
        print(f"[hold_expiry] 매도 기록 실패: {exc}", flush=True)


def _trim_unlocked(path: Path) -> None:
    try:
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return
    if len(lines) <= _KEEP:
        return
    path.write_text("\n".join(lines[-_KEEP:]) + "\n", encoding="utf-8")


def load_hold_sells(*, path: Path | None = None) -> list[dict[str, Any]]:
    target = path or LOG_PATH
    if not target.is_file():
        return []
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def public_failure_rows(
    rows: list[dict[str, Any]],
    *,
    days: int,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """대시보드용 실패 목록. 종목코드는 넣지 않는다."""
    stamp = now or datetime.now(_KST)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=_KST)
    start = (stamp.astimezone(_KST).date() - timedelta(days=max(1, int(days)) - 1))
    out: list[dict[str, Any]] = []
    for row in rows:
        if row.get("ok"):
            continue
        at = str(row.get("at") or "")
        day = _row_date(at)
        if day is None or day < start:
            continue
        message = str(row.get("fail_message") or "").strip()
        explain, next_action = explain_sell_failure(message)
        phase = str(row.get("phase") or "")
        out.append(
            {
                "name": str(row.get("name") or "-"),
                "at": at.replace("T", " ")[:19],
                "phase": phase,
                "phase_label": _PHASE_LABEL.get(phase, phase or "보유기간 매도"),
                "qty": int(row.get("qty") or 0),
                "hold_reason": str(row.get("hold_reason") or ""),
                "fail_message": message or "증권사 응답이 비어 있습니다.",
                "fail_explain": str(row.get("fail_explain") or explain),
                "next_action": str(row.get("next_action") or next_action),
                "kind": "sell_fail",
            }
        )
    out.sort(key=lambda item: str(item.get("at") or ""), reverse=True)
    return out


def _row_date(at: str):
    text = str(at or "").replace("T", " ")[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def failures_near(
    rows: list[dict[str, Any]],
    *,
    phase: str,
    at: str,
    window_sec: int = 180,
) -> list[dict[str, Any]]:
    """스케줄 실행 시각 근처의 실패. 상세가 없으면 빈 목록."""
    when = _parse_at(at)
    if when is None:
        return []
    found: list[dict[str, Any]] = []
    for row in rows:
        if row.get("ok"):
            continue
        if phase and str(row.get("phase") or "") not in ("", phase):
            continue
        other = _parse_at(str(row.get("at") or ""))
        if other is None:
            continue
        if abs((other - when).total_seconds()) <= window_sec:
            found.append(row)
    return found


def failure_summary(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return ""
    bits = []
    for row in rows:
        name = str(row.get("name") or "-")
        message = str(row.get("fail_message") or "사유 없음").strip()
        bits.append(f"{name}: {message}")
    return " · ".join(bits)


def _parse_at(at: str) -> datetime | None:
    text = str(at or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=_KST)
    return parsed.astimezone(_KST)


def backfill_from_journal(
    text: str,
    *,
    year: int,
    phase: str,
    path: Path | None = None,
) -> int:
    """봇 로그의 `[hold_expiry] 종목 매도 실패:` 줄을 기록으로 옮긴다. 이미 있는 줄은 건너뛴다."""
    existing = {
        (str(row.get("at") or "")[:16], str(row.get("name") or ""), str(row.get("fail_message") or ""))
        for row in load_hold_sells(path=path)
    }
    added = 0
    month_day = re.compile(
        r"(?P<mon>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+"
        r"(?P<day>\d{1,2})\s+(?P<hms>\d{2}:\d{2}:\d{2})"
    )
    months = {
        "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
        "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
    }
    pending_name = ""
    pending_reason = ""
    pending_qty = 0
    reasons: dict[str, tuple[str, int]] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if "]: " in line:
            line = line.split("]: ", 1)[1].strip()
        notice = re.search(r"\[보유기간 매도\]\s+(?P<name>.+)$", line)
        if notice and "매도 실패" not in line:
            pending_name = notice.group("name").strip()
            pending_reason = ""
            pending_qty = 0
            continue
        if pending_name and line.startswith("사유:"):
            pending_reason = line.split(":", 1)[1].strip()
            continue
        qty_hit = re.match(r"수량:\s*(\d+)\s*주", line)
        if pending_name and qty_hit:
            pending_qty = int(qty_hit.group(1))
            reasons[pending_name] = (pending_reason, pending_qty)
            pending_name = ""
            continue
        matched = _FAIL_LINE.search(line)
        if not matched:
            continue
        stamp = ""
        head = month_day.search(raw)
        if head and head.group("mon") in months:
            stamp = (
                f"{year:04d}-{months[head.group('mon')]:02d}-{int(head.group('day')):02d}"
                f"T{head.group('hms')}+09:00"
            )
        name = matched.group("name").strip()
        message = matched.group("msg").strip()
        hold_reason, qty = reasons.get(name, ("", 0))
        key = (stamp[:16], name, message)
        if key in existing:
            continue
        explain, next_action = explain_sell_failure(message)
        record_hold_sell(
            {
                "at": stamp or _now_iso(),
                "phase": phase,
                "name": name,
                "qty": qty,
                "hold_reason": hold_reason,
                "ok": False,
                "fail_message": message,
                "fail_explain": explain,
                "next_action": next_action,
                "source": "journal",
            },
            path=path,
        )
        existing.add(key)
        added += 1
    return added
