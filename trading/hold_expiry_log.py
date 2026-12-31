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
                "_code": str(row.get("code") or ""),
            }
        )
    out.sort(key=lambda item: str(item.get("at") or ""), reverse=True)
    return out


_FOLLOW_LABEL = {
    "cleared": "이후 전량 매도",
    "partial": "이후 일부 매도",
    "still_held": "아직 보유",
    "unknown": "이후 기록 없음",
}


def _event_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        stamp = value
    else:
        text = str(value or "").replace("T", " ")[:19]
        try:
            stamp = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if stamp.tzinfo is None:
        return stamp.replace(tzinfo=_KST)
    return stamp.astimezone(_KST)


def _same_stock(name: str, code: str, other_name: str, other_code: str) -> bool:
    if code and other_code:
        return code == other_code
    return bool(name) and name == other_name


def attach_followups(
    failures: list[dict[str, Any]],
    *,
    fills: list[dict[str, Any]],
    holdings: list[dict[str, Any]],
    attempts: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """실패 이후 같은 종목이 어떻게 처리됐는지 붙인다. 종목코드는 결과에 남기지 않는다."""
    ordered = sorted(failures, key=lambda row: str(row.get("at") or ""))
    for index, row in enumerate(ordered):
        failed_at = _event_time(row.get("at"))
        name = str(row.get("name") or "")
        code = str(row.pop("_code", "") or "")
        next_buy = None
        later_fills: list[dict[str, Any]] = []
        near_fills: list[dict[str, Any]] = []
        near_start = failed_at - timedelta(seconds=180) if failed_at is not None else None
        if failed_at is not None:
            for fill in fills:
                if not _same_stock(name, code, str(fill.get("name") or ""), str(fill.get("code") or "")):
                    continue
                when = _event_time(fill.get("time"))
                if when is None or when < failed_at:
                    continue
                side = str(fill.get("side") or "")
                if side == "매수" and (next_buy is None or when < next_buy):
                    next_buy = when
            for fill in fills:
                if str(fill.get("side") or "") != "매도":
                    continue
                if not _same_stock(name, code, str(fill.get("name") or ""), str(fill.get("code") or "")):
                    continue
                when = _event_time(fill.get("time"))
                if when is None:
                    continue
                if next_buy is not None and when >= next_buy:
                    continue
                if when >= failed_at:
                    later_fills.append(fill)
                elif near_start is not None and when >= near_start:
                    near_fills.append(fill)
        later_fills.sort(key=lambda fill: _event_time(fill.get("time")) or datetime.min.replace(tzinfo=_KST))
        near_fills.sort(key=lambda fill: _event_time(fill.get("time")) or datetime.min.replace(tzinfo=_KST))
        sold = 0
        near_sold = 0
        events = []
        near_events = []
        for fill, bucket, counter_name in (
            *((fill, events, "sold") for fill in later_fills),
            *((fill, near_events, "near") for fill in near_fills),
        ):
            try:
                qty = int(fill.get("qty") or 0)
            except (TypeError, ValueError):
                qty = 0
            try:
                price = int(fill.get("price") or 0)
            except (TypeError, ValueError):
                price = 0
            if counter_name == "sold":
                sold += max(0, qty)
            else:
                near_sold += max(0, qty)
            when = _event_time(fill.get("time"))
            bucket.append(
                {
                    "at": when.strftime("%Y-%m-%d %H:%M:%S") if when else "",
                    "qty": qty,
                    "price": price,
                    "strategy": str(fill.get("strategy_label") or fill.get("strategy") or ""),
                }
            )
        held = 0
        for item in holdings:
            if _same_stock(name, code, str(item.get("name") or ""), str(item.get("code") or "")):
                try:
                    held += int(item.get("qty") or 0)
                except (TypeError, ValueError):
                    pass
        retries = []
        for attempt in attempts or []:
            if not _same_stock(name, code, str(attempt.get("name") or ""), str(attempt.get("code") or "")):
                continue
            when = _event_time(attempt.get("at"))
            if failed_at is None or when is None or when <= failed_at:
                continue
            retries.append(
                {
                    "at": when.strftime("%Y-%m-%d %H:%M:%S"),
                    "ok": bool(attempt.get("ok")),
                    "phase_label": _PHASE_LABEL.get(str(attempt.get("phase") or ""), "보유기간 매도"),
                    "fail_message": "" if attempt.get("ok") else str(attempt.get("fail_message") or ""),
                }
            )
        try:
            need = int(row.get("qty") or 0)
        except (TypeError, ValueError):
            need = 0
        handled = sold + near_sold
        covered = handled > 0 and (need <= 0 or handled >= need)
        rebought = next_buy is not None
        if covered and (held <= 0 or rebought):
            outcome = "cleared"
            if near_sold and sold:
                summary = f"실패 직전 {near_sold}주, 실패 뒤 {sold}주가 매도되어 잔량이 없습니다."
            elif near_sold and not sold:
                summary = f"실패 기록 직전 {near_sold}주가 이미 매도되어, 실패 이후 잔량이 없었습니다."
            else:
                summary = f"실패 뒤 {sold}주가 매도되어 잔량이 없습니다."
            if rebought and held > 0:
                summary += " 이후 다시 매수한 보유가 있습니다."
                action = "당시 실패 건은 매도로 정리됐습니다. 지금 보유는 그 뒤 매수분인지 확인하세요."
            else:
                action = "추가 매도는 필요 없습니다. 아래 체결이 실패 전후 처리 내역입니다."
        elif handled > 0 and held > 0:
            outcome = "partial"
            summary = f"실패 전후 {handled}주가 매도됐고, 아직 {held}주가 남아 있습니다."
            action = "남은 수량과 미체결 매도 주문을 확인하세요."
        elif handled > 0:
            outcome = "partial" if need and handled < need else "cleared"
            summary = f"실패 전후 {handled}주 매도 체결이 있습니다. 현재 보유 기록은 없습니다."
            action = "잔량이 없는지 보유 목록에서 한 번 더 확인하세요."
        elif held > 0:
            outcome = "still_held"
            summary = f"실패 뒤 매도 체결이 없고, 아직 {held}주를 보유 중입니다."
            action = "미체결 매도 주문과 팔 수 있는 수량을 확인하세요."
        else:
            outcome = "unknown"
            summary = "실패 뒤 매도 체결과 현재 보유 기록을 찾지 못했습니다."
            action = "보유 목록과 체결 기록을 확인하세요."
        if events:
            summary += f" 실패 이후 마지막 체결 {events[-1]['at']}."
        elif near_events:
            summary += f" 실패 직전 마지막 체결 {near_events[-1]['at']}."
        row["follow_status"] = outcome
        row["follow_label"] = _FOLLOW_LABEL[outcome]
        row["follow_summary"] = summary
        row["follow_sold_qty"] = sold
        row["follow_near_qty"] = near_sold
        row["follow_held_qty"] = held
        row["follow_events"] = events[:12]
        row["follow_near_events"] = near_events[:12]
        row["follow_retries"] = retries[:6]
        row["next_action"] = action
        row.pop("_code", None)
    return failures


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
