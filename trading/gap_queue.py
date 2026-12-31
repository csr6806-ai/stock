"""시초가 갭 과열 대기 큐 — 장전/익일 추천이 gap_pct 초과로 출발하면 즉시 매수 대신 보류.

상태 파일: config/data/pending_gap_queue.json
전이:
  waiting → ready : 09:30 이후 VWAP·체결강도(조기 115+) 확인, 또는 gap_wait_until 이후 기존 재검증
  waiting|ready → expired : gap_queue_expire 시각까지 미충족·미진입
  ready → consumed : 진입 소비(기록만, 주문은 호출측)
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from utils.settings import get_entry_guard

_ROOT = Path(__file__).resolve().parent.parent
_STATE_FILE = _ROOT / "config" / "data" / "pending_gap_queue.json"
_lock = threading.Lock()
logger = logging.getLogger(__name__)

STATUS_WAITING = "waiting"
STATUS_READY = "ready"
STATUS_EXPIRED = "expired"
STATUS_CONSUMED = "consumed"


@dataclass
class GapItem:
    code: str
    name: str = ""
    gap_pct: float = 0.0
    score: int = 0
    source: str = "morning"  # morning | nextday | recm
    enqueued_at: str = ""
    status: str = STATUS_WAITING
    detail: str = ""
    ready_at: str = ""
    demoted_count: int = 0
    last_reason: str = ""

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})" if self.name else self.code


@dataclass
class GapSplit:
    """즉시 진입 vs 갭 대기 분류 결과."""

    immediate: list[Any] = field(default_factory=list)
    deferred: list[tuple[Any, float]] = field(default_factory=list)  # (item, gap_pct)


def gap_pct(open_price: float | int, prev_close: float | int) -> float:
    """시초가(또는 장초 현재가) 대비 전일 종가 갭 %."""
    o, p = float(open_price or 0), float(prev_close or 0)
    if o <= 0 or p <= 0:
        return 0.0
    return (o / p - 1.0) * 100.0


def should_defer_gap(gap: float, cut: float | None = None) -> bool:
    cut = float(get_entry_guard().get("gap_pct", 4.0) if cut is None else cut)
    return gap >= cut


def _hhmm(cfg_key: str, default: str) -> str:
    cfg = get_entry_guard()
    return _norm_hhmm(cfg.get(cfg_key), default)


def _norm_hhmm(raw, default: str) -> str:
    text = str(raw or "").strip()
    try:
        hour_s, minute_s = text.split(":")[:2]
        hour, minute = int(hour_s), int(minute_s)
    except (TypeError, ValueError):
        return default
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return default
    return f"{hour:02d}:{minute:02d}"


def _strength_series(strength) -> list[float] | None:
    if strength is None:
        return None
    if isinstance(strength, (int, float)):
        return [float(strength)]
    if isinstance(strength, (list, tuple)):
        try:
            return [float(v) for v in strength]
        except (TypeError, ValueError):
            return None
    return None


def _strength_value(strength) -> float | None:
    series = _strength_series(strength)
    if not series:
        return None
    return sum(series) / len(series)


def _strength_stats(samples) -> tuple[float | None, float | None]:
    """유한한 양수만으로 (평균, 최근값). 샘플이 없으면 (None, None)."""
    series = _strength_series(samples)
    if not series:
        return None, None
    vals = [v for v in series if v == v and v > 0]
    if not vals:
        return None, None
    return sum(vals) / len(vals), vals[-1]


def _before(now: datetime, hhmm: str) -> bool:
    try:
        h, m = (int(x) for x in hhmm.split(":")[:2])
    except (TypeError, ValueError):
        return False
    return (now.hour, now.minute) < (h, m)


def _today_key(now: datetime | None = None) -> str:
    return (now or datetime.now()).strftime("%Y%m%d")


def _empty_state(now: datetime | None = None) -> dict:
    return {"date": _today_key(now), "items": []}


def _load(now: datetime | None = None) -> dict:
    now = now or datetime.now()
    try:
        data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _empty_state(now)
    except (OSError, json.JSONDecodeError, TypeError) as exc:
        logger.warning("gap_queue 상태 로드 실패: %s", exc)
        return _empty_state(now)
    if str(data.get("date") or "") != _today_key(now):
        return _empty_state(now)
    data.setdefault("items", [])
    return data


def _save(data: dict) -> None:
    _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=_STATE_FILE.parent,
            prefix=".gap_queue_",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = fh.name
            fh.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, _STATE_FILE)
    except Exception:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _as_item(row: dict) -> GapItem:
    return GapItem(
        code=str(row.get("code") or ""),
        name=str(row.get("name") or ""),
        gap_pct=float(row.get("gap_pct") or 0),
        score=int(row.get("score") or 0),
        source=str(row.get("source") or "morning"),
        enqueued_at=str(row.get("enqueued_at") or ""),
        status=str(row.get("status") or STATUS_WAITING),
        detail=str(row.get("detail") or ""),
        ready_at=str(row.get("ready_at") or ""),
        demoted_count=int(row.get("demoted_count") or 0),
        last_reason=str(row.get("last_reason") or ""),
    )


def list_items(*, now: datetime | None = None, active_only: bool = True) -> list[GapItem]:
    with _lock:
        data = _load(now)
        items = [_as_item(r) for r in data.get("items") or []]
    if active_only:
        return [i for i in items if i.status in (STATUS_WAITING, STATUS_READY)]
    return items


def enqueue(
    code: str,
    *,
    name: str = "",
    gap: float = 0.0,
    score: int = 0,
    source: str = "morning",
    now: datetime | None = None,
) -> GapItem:
    """갭 과열 종목을 대기 큐에 넣는다 (같은 종목은 갱신)."""
    now = now or datetime.now()
    item = GapItem(
        code=code,
        name=name or code,
        gap_pct=round(float(gap), 2),
        score=int(score),
        source=source,
        enqueued_at=now.isoformat(timespec="seconds"),
        status=STATUS_WAITING,
        detail=f"시초가 갭 {gap:+.2f}% ≥ 기준 → 대기 큐",
    )
    with _lock:
        data = _load(now)
        rows = [r for r in (data.get("items") or []) if str(r.get("code")) != code]
        rows.append(asdict(item))
        data["items"] = rows
        _save(data)
    return item


def mark_status(
    code: str,
    status: str,
    *,
    detail: str = "",
    now: datetime | None = None,
    expected_status: str | tuple[str, ...] | None = None,
) -> bool:
    """상태를 바꾼다. expected_status가 있으면 현재 상태가 일치할 때만 저장한다."""
    now = now or datetime.now()
    allowed = None
    if expected_status is not None:
        allowed = (expected_status,) if isinstance(expected_status, str) else tuple(expected_status)
    with _lock:
        data = _load(now)
        found = False
        for row in data.get("items") or []:
            if str(row.get("code")) != code:
                continue
            current = str(row.get("status") or "")
            if allowed is not None and current not in allowed:
                return False
            row["status"] = status
            if detail:
                row["detail"] = detail
                row["last_reason"] = detail
            if status == STATUS_READY:
                row["ready_at"] = now.isoformat(timespec="seconds")
            elif status == STATUS_WAITING and current == STATUS_READY:
                row["ready_at"] = ""
                row["demoted_count"] = int(row.get("demoted_count") or 0) + 1
            found = True
            break
        if found:
            _save(data)
        return found


def consume(code: str, *, now: datetime | None = None) -> GapItem | None:
    if not mark_status(code, STATUS_CONSUMED, detail="진입 소비", now=now):
        return None
    for item in list_items(now=now, active_only=False):
        if item.code == code:
            return item
    return None


def expire_due(*, now: datetime | None = None) -> list[GapItem]:
    """만료 시각이 지났는데 아직 waiting/ready 인 항목을 expired 로 전환."""
    now = now or datetime.now()
    expire_at = _hhmm("gap_queue_expire", "11:30")
    if _before(now, expire_at):
        return []
    expired: list[GapItem] = []
    with _lock:
        data = _load(now)
        changed = False
        for row in data.get("items") or []:
            if str(row.get("status")) not in (STATUS_WAITING, STATUS_READY):
                continue
            row["status"] = STATUS_EXPIRED
            row["detail"] = f"{expire_at} 만료 — 미충족 폐기"
            expired.append(_as_item(row))
            changed = True
        if changed:
            _save(data)
    return expired


def classify_by_gap(
    items: list[Any],
    *,
    gap_of,
    cut: float | None = None,
) -> GapSplit:
    """items 를 즉시 진입 / 갭 대기로 분리. gap_of(item) → float gap%."""
    cut = float(get_entry_guard().get("gap_pct", 4.0) if cut is None else cut)
    split = GapSplit()
    for item in items:
        try:
            g = float(gap_of(item))
        except (TypeError, ValueError):
            g = 0.0
        if should_defer_gap(g, cut):
            split.deferred.append((item, g))
        else:
            split.immediate.append(item)
    return split


def _at_or_after(now: datetime, hhmm: str) -> bool:
    return not _before(now, hhmm)


def evaluate_gap_queue_entry(
    *,
    now: datetime | None = None,
    price: int = 0,
    minutes: list[dict] | None = None,
    strength: list[float] | float | None = None,
    cfg: dict | None = None,
    host: str = "",
    code: str = "",
) -> tuple[str, str]:
    """대기 큐 종목 재검증 — ('ready'|'waiting'|'expired', detail).

    09:30 이전 → waiting
    09:30~gap_wait_until: VWAP·체결강도 확인 + 강도 115 이상이면 조기 ready
    gap_wait_until 이후 → 기존 VWAP·체결강도 재검증
    gap_queue_expire 이후 → expired
    """
    from trading.entry_guard import check_strength, check_vwap

    cfg = cfg or get_entry_guard()
    now = now or datetime.now()
    wait_until = _norm_hhmm(cfg.get("gap_wait_until"), "10:00")
    expire_at = _norm_hhmm(cfg.get("gap_queue_expire"), "11:30")
    early_from = _norm_hhmm(cfg.get("gap_early_release_from"), "09:30")
    early_on = bool(cfg.get("gap_early_release_enabled", True))
    try:
        min_strength = float(cfg.get("gap_early_release_min_strength", 115.0))
    except (TypeError, ValueError):
        min_strength = 115.0
    if host and code:
        try:
            from trading.us_open_bias import queue_release_strength

            min_strength = queue_release_strength(host, code, min_strength, now=now)
        except Exception as exc:
            print(f"[gap-queue] 미국 섹터 조기해제 기준 생략: {exc}", flush=True)
    try:
        last_min_strength = float(cfg.get("gap_early_release_last_min_strength", 100.0))
    except (TypeError, ValueError):
        last_min_strength = 100.0

    if _at_or_after(now, expire_at):
        return STATUS_EXPIRED, "만료시각 경과"

    if _before(now, early_from):
        return STATUS_WAITING, "개장초반 보호대기"

    series = _strength_series(strength)
    strength_value, latest_strength = _strength_stats(strength)
    if strength_value is None:
        strength_value = _strength_value(strength)

    if _before(now, wait_until):
        if (not early_on) or early_from >= wait_until:
            return STATUS_WAITING, f"{wait_until} 이전 — 갭 대기 중"
        vwap = check_vwap(minutes, int(price), cfg)
        strength_chk = check_strength(series, cfg)
        if (
            vwap.ok is True
            and strength_chk.ok is True
            and strength_value is not None
            and strength_value >= min_strength
            and latest_strength is not None
            and latest_strength >= last_min_strength
        ):
            return STATUS_READY, "조기해제 통과"
        if (
            strength_value is not None
            and strength_value >= min_strength
            and latest_strength is not None
            and latest_strength < last_min_strength
        ):
            return STATUS_WAITING, f"최근 체결강도 약화({latest_strength:.1f} < {last_min_strength:.1f})"
        return STATUS_WAITING, "조기해제 조건미달 대기"

    vwap = check_vwap(minutes, int(price), cfg)
    strength_chk = check_strength(series, cfg)
    if vwap.ok is False:
        return STATUS_WAITING, f"VWAP 미충족 — {vwap.detail}"
    if strength_chk.ok is False:
        return STATUS_WAITING, f"체결강도 미충족 — {strength_chk.detail}"
    if vwap.ok is None and strength_chk.ok is None:
        return STATUS_WAITING, "VWAP·체결강도 확인 불가 — 대기 유지"
    parts = [c.detail for c in (vwap, strength_chk) if c.ok]
    return STATUS_READY, "안착 확인 — " + (" · ".join(parts) if parts else "재검증 통과")


def should_demote_ready(item: GapItem, quote: dict | None, cfg: dict | None, now: datetime) -> str:
    """ready TTL 이후 VWAP 이탈 또는 최근 강도 하한 미달이면 강등 사유를 반환한다."""
    cfg = cfg or get_entry_guard()
    if not quote:
        return ""
    from trading.entry_guard import check_vwap

    try:
        floor = float(cfg.get("gap_ready_recheck_min_strength", 95.0))
    except (TypeError, ValueError):
        floor = 95.0
    price = int(quote.get("price") or 0)
    vwap = check_vwap(quote.get("minutes"), price, cfg)
    _avg, latest = _strength_stats(quote.get("strength"))
    if vwap.ok is False:
        return "ready 재검증 VWAP 이탈"
    if latest is not None and latest < floor:
        return f"ready 재검증 최근 체결강도 약화({latest:.1f} < {floor:.1f})"
    return ""


def _ready_age_min(item: GapItem, now: datetime) -> float | None:
    text = str(item.ready_at or "").strip()
    if not text:
        return None
    try:
        started = datetime.fromisoformat(text)
    except ValueError:
        return None
    if started.tzinfo and now.tzinfo is None:
        started = started.replace(tzinfo=None)
    return (now - started).total_seconds() / 60.0


def _quote_of(item: GapItem, host: str | None, quote_fn) -> tuple[dict | None, bool]:
    if quote_fn:
        try:
            q = quote_fn(item.code)
        except Exception as exc:
            logger.warning("gap_queue 시세 조회 실패 %s: %s", item.code, exc)
            return None, False
        if not q:
            logger.warning("gap_queue 시세 조회 실패 %s: 빈 응답", item.code)
            return None, False
        return q, True
    if host:
        price, minutes, strength = _fetch_quote(host, item.code)
        if price <= 0 and minutes is None and strength is None:
            return None, False
        return {"price": price, "minutes": minutes, "strength": strength}, True
    return {"price": 0, "minutes": None, "strength": None}, True


def refresh_queue(
    host: str | None = None,
    *,
    now: datetime | None = None,
    quote_fn=None,
) -> list[GapItem]:
    """대기 항목 만료·재검증. quote_fn(code)->{price, minutes, strength} 주입 가능(테스트)."""
    now = now or datetime.now()
    expire_due(now=now)
    cfg = get_entry_guard()
    try:
        ttl = float(cfg.get("gap_ready_ttl_min", 20))
    except (TypeError, ValueError):
        ttl = 20.0
    recheck = bool(cfg.get("gap_ready_recheck_enabled", True))
    updated: list[GapItem] = []
    for item in list_items(now=now, active_only=True):
        if item.status == STATUS_READY:
            if not recheck:
                updated.append(item)
                continue
            age = _ready_age_min(item, now)
            if age is None:
                mark_status(item.code, STATUS_READY, detail=item.detail or "ready 시각 보정", now=now, expected_status=STATUS_READY)
                refreshed = next((row for row in list_items(now=now, active_only=False) if row.code == item.code), item)
                updated.append(refreshed)
                continue
            if age < ttl:
                updated.append(item)
                continue
            quote, ok = _quote_of(item, host, quote_fn)
            if not ok:
                logger.warning("gap_queue ready 재검증 시세 실패 — ready 유지 %s", item.code)
                updated.append(item)
                continue
            reason = should_demote_ready(item, quote, cfg, now)
            if reason:
                mark_status(
                    item.code,
                    STATUS_WAITING,
                    detail=reason,
                    now=now,
                    expected_status=STATUS_READY,
                )
            else:
                mark_status(
                    item.code,
                    STATUS_READY,
                    detail="ready 재검증 통과",
                    now=now,
                    expected_status=STATUS_READY,
                )
            refreshed = next((row for row in list_items(now=now, active_only=False) if row.code == item.code), item)
            updated.append(refreshed)
            continue
        quote, ok = _quote_of(item, host, quote_fn)
        if not ok:
            updated.append(item)
            continue
        status, detail = evaluate_gap_queue_entry(
            now=now,
            price=int(quote.get("price") or 0),
            minutes=quote.get("minutes"),
            strength=quote.get("strength"),
            cfg=cfg,
            host=host,
            code=item.code,
        )
        mark_status(item.code, status, detail=detail, now=now, expected_status=STATUS_WAITING)
        refreshed = next((row for row in list_items(now=now, active_only=False) if row.code == item.code), item)
        updated.append(refreshed)
    return updated


def _fetch_quote(host: str, code: str) -> tuple[int, list | None, list | None]:
    from api.ka10001 import fn_ka10001
    from api.ka10003 import fetch_trade_strength
    from api.ka10080 import fetch_today_minutes
    from utils.formatters import to_int

    try:
        info = fn_ka10001(host, code)
        price = abs(to_int(info.get("cur_prc")))
    except Exception as exc:
        logger.warning("gap_queue 현재가 조회 실패 %s: %s", code, exc)
        price = 0
    try:
        minutes = fetch_today_minutes(host, code)
    except Exception as exc:
        logger.warning("gap_queue 분봉 조회 실패 %s: %s", code, exc)
        minutes = None
    try:
        strength = fetch_trade_strength(host, code)
    except Exception as exc:
        logger.warning("gap_queue 체결강도 조회 실패 %s: %s", code, exc)
        strength = None
    return price, minutes, strength


def format_gap_early_release_report(
    *,
    total: int,
    early_n: int,
    regular_n: int,
    waiting_n: int,
    expired_n: int,
    early_lines: list[str] | None = None,
    wait_lines: list[str] | None = None,
    expire_at: str = "11:30",
    weak_latest_n: int = 0,
    demoted_n: int = 0,
) -> str:
    """갭 대기큐 조기해제 현황 (이모지 없음)."""
    from trading.report_format import SEP

    lines = [
        SEP,
        "[1] 갭 대기큐 조기해제 현황",
        (
            f"* 대기큐 대상: {total}종목 "
            f"(조기해제 {early_n} / 정규통과 {regular_n} / 대기 {waiting_n} / 만료 {expired_n})"
        ),
    ]
    for row in early_lines or []:
        lines.append(f"- {row}")
    for row in wait_lines or []:
        lines.append(f"- {row}")
    lines.append(f"* 최근 체결강도 약화 보류: {weak_latest_n}종목")
    lines.append(f"* ready 재검증 강등(waiting 복귀): {demoted_n}종목")
    lines.append(f"- 만료기준: {expire_at} (기존 11:00 대비 오전 눌림목 +30분 수용)")
    lines.append("> 요약: 강세 주도주 조기 진입 허용 및 개장초반(09:00~09:29) 노이즈 방어 유지")
    lines.append(SEP)
    return "\n".join(lines)


def format_gap_filter_report(
    *,
    total: int,
    immediate_n: int,
    deferred: list[tuple[str, float]],
    swaps: list[str] | None = None,
    early_released: int = 0,
) -> str:
    """텔레그램 리포트 블록 (이모지 없음)."""
    lines = [
        "====================",
        "[1] 장전 추천 및 시초가 갭 필터 현황",
        "====================",
        f"* 추천 후보: 총 {total}종목 (즉시 진입 가능 {immediate_n}건 / 갭 대기 큐 {len(deferred)}건)",
    ]
    if early_released:
        lines.append(f"* 조기해제: {early_released}건 (09:30 이후 VWAP·체결강도 확인)")
    if deferred:
        for label, g in deferred:
            lines.append(f"* 갭 보류 종목: {label}(시초가 갭 {g:+.2f}% -> 대기 큐 전환)")
    else:
        lines.append("* 갭 보류 종목: 없음")
    if swaps:
        for s in swaps:
            lines.append(f"- 교체 매매 후보: {s}")
    else:
        lines.append("- 교체 매매 후보: 없음")
    lines.append("> 요약: 시초가 과열 추격 차단 및 고점수 종목 교체 준비 완료")
    lines.append("====================")
    return "\n".join(lines)
