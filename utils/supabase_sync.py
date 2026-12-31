"""Supabase REST 적재 — 대시보드 스냅샷·이벤트.

환경변수 (워커/서버 전용, git·클라이언트 노출 금지):
  SUPABASE_URL 또는 NEXT_PUBLIC_SUPABASE_URL
  SUPABASE_SERVICE_ROLE_KEY

CLI:
  python -m utils.supabase_sync status
  python -m utils.supabase_sync push [--force]
  python -m utils.supabase_sync push-events
  python -m utils.supabase_sync push-external
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import os
import queue
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

_KST = ZoneInfo("Asia/Seoul")
_ROOT = Path(__file__).resolve().parent.parent
_TRAILING_OUTCOME_PATH = _ROOT / "logs" / "trailing_stop" / "exit_outcomes.jsonl"
_HASH_PATH = _ROOT / "config" / "data" / "supabase_sync_hashes.json"
_SIGNAL_TAG_CACHE_PATH = _ROOT / "config" / "data" / "signal_tags_cache.json"
_EVENT_KEY_PATH = _ROOT / "config" / "data" / "supabase_synced_event_keys.json"
_EVENT_KEY_CACHE_MAX = 400
_VOLATILE_KEYS = frozenset({"as_of", "updated_at", "last_heartbeat", "memory"})
_OVERVIEW_REFRESH_SEC = 300
_EVENT_TITLE_MAX = 200
_EVENT_BODY_MAX = 800

_SYNC_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "async_event_worker": True,
    "queue_maxsize": 500,
    "event_batch_size": 20,
    "bulk_batch_size": 50,
    "flush_interval_sec": 2.0,
    "event_timeout_sec": 8.0,
    "snapshot_timeout_sec": 15.0,
    "max_retries": 2,
    "sync_external_accounts": False,
    "sync_trailing_review": False,
    "trailing_review_limit": 200,
    "snapshot_push_interval_sec": 60,
}

_RETRY_STATUS = {429, 500, 502, 503, 504}
_BACKOFF_SEC = (0.5, 1.5)

_queue: queue.Queue | None = None
_queue_maxsize = 0
_worker: threading.Thread | None = None
_worker_stop = threading.Event()
_worker_lock = threading.Lock()
_drop_count = 0
_last_success_at = ""
_event_key_supported: bool | None = None
_atexit_registered = False
_snapshot_thread: threading.Thread | None = None
_snapshot_stop = threading.Event()


def _env(name: str, *alts: str) -> str:
    for key in (name, *alts):
        val = (os.environ.get(key) or "").strip()
        if val:
            return val
    try:
        import config.config as cfg  # type: ignore

        for key in (name, *alts):
            val = str(getattr(cfg, key, "") or "").strip()
            if val:
                return val
    except Exception:
        pass
    return ""


def supabase_url() -> str:
    return _env("SUPABASE_URL", "NEXT_PUBLIC_SUPABASE_URL").rstrip("/")


def service_role_key() -> str:
    return _env("SUPABASE_SERVICE_ROLE_KEY")


def is_configured() -> bool:
    url, key = supabase_url(), service_role_key()
    return bool(url.startswith("http") and key and "YOUR_" not in url and "YOUR_" not in key)


def _redact(text: str) -> str:
    out = str(text or "")
    key = service_role_key()
    if key:
        out = out.replace(key, "***")
    return out


def sync_settings() -> dict[str, Any]:
    """settings-default 의 supabase_sync 위에 settings.json 값을 덮는다. 파일은 쓰지 않는다."""
    merged = dict(_SYNC_DEFAULTS)
    for path in (
        _ROOT / "config" / "data" / "settings-default.json",
        _ROOT / "config" / "data" / "settings.json",
    ):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            continue
        block = raw.get("supabase_sync") if isinstance(raw, dict) else None
        if isinstance(block, dict):
            merged.update(block)
    return merged


def _headers(*, prefer: str = "resolution=merge-duplicates,return=minimal") -> dict[str, str]:
    return {
        "apikey": service_role_key(),
        "Authorization": f"Bearer {service_role_key()}",
        "Content-Type": "application/json",
        "Prefer": prefer,
    }


def _client(timeout: float) -> httpx.Client:
    return httpx.Client(timeout=timeout)


def _request(
    method: str,
    path: str,
    *,
    json_body: Any = None,
    params: dict | None = None,
    timeout: float = 15.0,
    prefer: str = "resolution=merge-duplicates,return=minimal",
    client: httpx.Client | None = None,
) -> tuple[bool, str, int]:
    if not is_configured():
        return False, "supabase not configured", 0
    url = f"{supabase_url()}/rest/v1/{path.lstrip('/')}"
    retries = max(0, int(sync_settings().get("max_retries") or 0))
    owns = client is None
    http = client or _client(timeout)
    last_status = 0
    last_msg = "request failed"
    try:
        for attempt in range(retries + 1):
            try:
                resp = http.request(
                    method,
                    url,
                    headers=_headers(prefer=prefer),
                    json=json_body,
                    params=params,
                )
                last_status = int(resp.status_code)
                if last_status < 400:
                    return True, "ok", last_status
                last_msg = _redact(f"{last_status}: {resp.text[:300]}")
                if last_status not in _RETRY_STATUS or attempt >= retries:
                    return False, last_msg, last_status
            except httpx.TransportError as exc:
                last_status = 0
                last_msg = _redact(f"{type(exc).__name__}: {exc}")
                if attempt >= retries:
                    return False, last_msg, last_status
            except Exception as exc:
                return False, _redact(f"{type(exc).__name__}: {exc}"), last_status
            delay = _BACKOFF_SEC[min(attempt, len(_BACKOFF_SEC) - 1)]
            time.sleep(delay)
        return False, last_msg, last_status
    finally:
        if owns:
            http.close()


def _hash_path() -> Path:
    override = (os.environ.get("SUPABASE_SYNC_HASH_PATH") or "").strip()
    return Path(override) if override else _HASH_PATH


def _signal_tag_cache_path() -> Path:
    override = (os.environ.get("SIGNAL_TAG_CACHE_PATH") or "").strip()
    return Path(override) if override else _SIGNAL_TAG_CACHE_PATH


def signal_tag_source_stamp(days: int = 30) -> str:
    """체결 CSV·주문 저널 수정 시각과 조회 창을 한 지문으로 묶는다."""
    from datetime import date, timedelta

    from trading.trade_journal import JOURNAL_PATH
    from trading.trade_review import ENTRY_LOOKBACK_DAYS
    from utils.trade_log_paths import legacy_log_csv_path, log_csv_path, mode_file_tag

    mode = mode_file_tag()
    end = date.today()
    start = end - timedelta(days=max(1, int(days)) - 1) - timedelta(days=ENTRY_LOOKBACK_DAYS)
    parts = [end.isoformat(), str(int(days)), mode]
    paths = [JOURNAL_PATH]
    day = start
    while day <= end:
        key = f"{day:%Y%m%d}"
        paths.append(log_csv_path(key, mode))
        paths.append(legacy_log_csv_path(key))
        day += timedelta(days=1)
    for path in paths:
        try:
            st = path.stat()
            parts.append(f"{path.name}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append(f"{path.name}:missing")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def signal_tags_snapshot(*, days: int = 30, force: bool = False) -> dict[str, Any]:
    """원본 파일 지문이 같으면 이전 신호 태그 요약을 재사용한다. 체결 원본은 저장하지 않는다."""
    stamp = signal_tag_source_stamp(days)
    path = _signal_tag_cache_path()
    if not force:
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            cached = None
        if isinstance(cached, dict) and cached.get("stamp") == stamp and isinstance(cached.get("payload"), dict):
            return dict(cached["payload"])
    from trading.trade_review import signal_tag_metrics

    payload = signal_tag_metrics(days=days)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"stamp": stamp, "payload": payload}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass
    return payload


def _load_sync_hashes() -> dict[str, str]:
    path = _hash_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if isinstance(v, str) and v}


def _save_sync_hashes(hashes: dict[str, str]) -> None:
    path = _hash_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(hashes, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _strip_volatile(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip_volatile(v) for k, v in value.items() if k not in _VOLATILE_KEYS}
    if isinstance(value, list):
        return [_strip_volatile(item) for item in value]
    return value


def _snapshot_hash_fresh(key: str, digest: str) -> bool:
    cached = _load_sync_hashes()
    if cached.get(key) != digest:
        return False
    if key != "overview":
        return True
    stamp = cached.get("overview@synced_at") or ""
    if not stamp:
        return False
    try:
        synced = datetime.fromisoformat(stamp)
    except ValueError:
        return False
    if synced.tzinfo is None:
        synced = synced.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - synced.astimezone(timezone.utc)).total_seconds()
    return age < _OVERVIEW_REFRESH_SEC


def snapshot_payload_hash(key: str, payload: dict, data_warning: str = "") -> str:
    """updated_at·as_of 같은 시각 필드를 뺀 정규화 해시."""
    canonical = {
        "key": key,
        "data_warning": data_warning or "",
        "payload": _strip_volatile(payload),
    }
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def upsert_snapshot(
    key: str,
    payload: dict,
    *,
    data_warning: str = "",
    client: httpx.Client | None = None,
    force: bool = False,
) -> tuple[bool, str]:
    warning = data_warning or str(payload.get("data_warning") or "")
    digest = snapshot_payload_hash(key, payload, warning)
    if not force and _snapshot_hash_fresh(key, digest):
        return True, "skip: unchanged"
    as_of = payload.get("as_of") or datetime.now(_KST).isoformat(timespec="seconds")
    row = {
        "key": key,
        "payload": payload,
        "data_warning": warning,
        "as_of": as_of,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    timeout = float(sync_settings().get("snapshot_timeout_sec") or 15.0)
    ok, msg, _status = _request(
        "POST",
        "dashboard_snapshots",
        json_body=row,
        params={"on_conflict": "key"},
        timeout=timeout,
        client=client,
    )
    if ok:
        _mark_success()
        cached = _load_sync_hashes()
        cached[key] = digest
        if key == "overview":
            cached["overview@synced_at"] = datetime.now(timezone.utc).isoformat()
        _save_sync_hashes(cached)
    return ok, msg


def _make_event_key(row: dict) -> str:
    ts = str(row.get("ts") or row.get("created_at") or "")
    category = str(row.get("category") or "")
    title = str(row.get("title") or "")
    body = str(row.get("body") or "")[:500]
    raw = f"{ts}|{category}|{title}|{body}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _clip(text: str, limit: int) -> str:
    value = str(text or "")
    if len(value) <= limit:
        return value
    if limit <= 1:
        return value[:limit]
    return value[: limit - 1] + "…"


def _event_payload(row: dict, *, include_key: bool) -> dict:
    body = {
        "ts": row.get("ts") or datetime.now(_KST).isoformat(timespec="seconds"),
        "category": str(row.get("category") or "")[:40],
        "title": _clip(str(row.get("title") or ""), _EVENT_TITLE_MAX),
        "body": _clip(str(row.get("body") or ""), _EVENT_BODY_MAX),
        "meta": {},
    }
    if include_key:
        body["event_key"] = str(row.get("event_key") or _make_event_key(row))
    return body


def _missing_event_key(status: int, message: str) -> bool:
    if status != 400:
        return False
    text = (message or "").lower()
    return "event_key" in text or "pgrst204" in text


def _missing_conflict_target(status: int, message: str) -> bool:
    if status != 400:
        return False
    text = (message or "").lower()
    return "on conflict" in text or "no unique" in text or "exclusion constraint" in text


def insert_events_batch(
    rows: list[dict],
    *,
    client: httpx.Client | None = None,
    batch_size: int | None = None,
    force: bool = False,
) -> tuple[int, int, str]:
    """이벤트 배열을 batch_size 단위로 POST. 반환: (성공 건수, 실패 건수, 마지막 오류)."""
    global _event_key_supported
    clean = [row for row in rows if isinstance(row, dict)]
    if not force and clean:
        known = set(_load_synced_event_keys())
        clean = [
            row
            for row in clean
            if str(row.get("event_key") or _make_event_key(row)) not in known
        ]
    if not clean:
        return 0, 0, ""
    if not is_configured():
        return 0, len(clean), "supabase not configured"
    cfg = sync_settings()
    size = int(batch_size or cfg.get("bulk_batch_size") or 50)
    size = max(1, size)
    timeout = float(cfg.get("event_timeout_sec") or 8.0)
    owns = client is None
    http = client or _client(timeout)
    ok_n = 0
    fail_n = 0
    last_err = ""
    try:
        for start in range(0, len(clean), size):
            chunk = clean[start : start + size]
            include_key = _event_key_supported is not False
            prefer = (
                "resolution=ignore-duplicates,return=minimal"
                if include_key
                else "return=minimal"
            )
            params = {"on_conflict": "event_key"} if include_key else None
            payload = [_event_payload(row, include_key=include_key) for row in chunk]
            ok, msg, status = _request(
                "POST",
                "dashboard_events",
                json_body=payload,
                params=params,
                timeout=timeout,
                prefer=prefer,
                client=http,
            )
            if not ok and include_key and _missing_event_key(status, msg):
                _event_key_supported = False
                print("[supabase_sync] event_key 컬럼 없음 — 일반 배치 적재로 폴백", flush=True)
                payload = [_event_payload(row, include_key=False) for row in chunk]
                ok, msg, status = _request(
                    "POST",
                    "dashboard_events",
                    json_body=payload,
                    params=None,
                    timeout=timeout,
                    prefer="return=minimal",
                    client=http,
                )
            elif not ok and include_key and _missing_conflict_target(status, msg):
                print("[supabase_sync] event_key 유니크 제약 없음 — 키만 포함해 재전송", flush=True)
                ok, msg, status = _request(
                    "POST",
                    "dashboard_events",
                    json_body=payload,
                    params=None,
                    timeout=timeout,
                    prefer="return=minimal",
                    client=http,
                )
            elif ok and include_key:
                _event_key_supported = True
            if ok:
                ok_n += len(chunk)
                _mark_success()
                _remember_synced_event_keys(
                    [str(item.get("event_key") or _make_event_key(item)) for item in chunk]
                )
            else:
                fail_n += len(chunk)
                last_err = msg
        return ok_n, fail_n, last_err
    finally:
        if owns:
            http.close()


def insert_event(row: dict) -> tuple[bool, str]:
    ok_n, fail_n, err = insert_events_batch([row], batch_size=1)
    if ok_n and not fail_n:
        return True, "ok"
    return False, err or "insert failed"


def _mark_success() -> None:
    global _last_success_at
    _last_success_at = datetime.now(_KST).isoformat(timespec="seconds")


def _ensure_worker() -> None:
    global _queue, _queue_maxsize, _worker, _atexit_registered
    if not is_configured():
        return
    cfg = sync_settings()
    if not cfg.get("enabled", True):
        return
    with _worker_lock:
        maxsize = max(1, int(cfg.get("queue_maxsize") or 500))
        if _queue is None or _queue_maxsize != maxsize:
            _queue = queue.Queue(maxsize=maxsize)
            _queue_maxsize = maxsize
        if _worker is None or not _worker.is_alive():
            _worker_stop.clear()
            _worker = threading.Thread(target=_worker_loop, name="supabase-event-worker", daemon=True)
            _worker.start()
        if not _atexit_registered:
            atexit.register(lambda: flush_event_queue(timeout=3.0))
            _atexit_registered = True


def _worker_loop() -> None:
    cfg = sync_settings()
    batch_size = max(1, int(cfg.get("event_batch_size") or 20))
    flush_interval = max(0.2, float(cfg.get("flush_interval_sec") or 2.0))
    timeout = float(cfg.get("event_timeout_sec") or 8.0)
    pending: list[dict] = []
    last_flush = time.monotonic()
    client = _client(timeout)
    try:
        while not _worker_stop.is_set():
            wait = max(0.05, flush_interval - (time.monotonic() - last_flush))
            try:
                item = _queue.get(timeout=wait) if _queue is not None else None
            except queue.Empty:
                item = None
            if isinstance(item, dict):
                pending.append(item)
            due = pending and (
                len(pending) >= batch_size or (time.monotonic() - last_flush) >= flush_interval or item is None
            )
            if due:
                try:
                    insert_events_batch(pending, client=client, batch_size=batch_size)
                except Exception:
                    pass
                pending = []
                last_flush = time.monotonic()
        if pending:
            try:
                insert_events_batch(pending, client=client, batch_size=batch_size)
            except Exception:
                pass
    finally:
        client.close()


def push_event_best_effort(row: dict) -> None:
    """record_dashboard_event 훅용 — 큐에만 넣고 즉시 반환. HTTP 는 워커가 처리."""
    global _drop_count
    if not isinstance(row, dict):
        return
    if not is_configured() or not sync_settings().get("enabled", True):
        return
    try:
        _ensure_worker()
        if _queue is None:
            return
        _queue.put_nowait(dict(row))
    except queue.Full:
        _drop_count += 1
    except Exception:
        pass


def prune_old_records_if_due(*, today: str | None = None) -> str:
    """하루 한 번 prune_old_records RPC 를 호출한다. 함수가 없으면 건너뛴다."""
    if not is_configured():
        return "skip: unconfigured"
    day = today or datetime.now(_KST).strftime("%Y-%m-%d")
    cached = _load_sync_hashes()
    if cached.get("prune@day") == day:
        return "skip: already"
    ok, msg, status = _request(
        "POST",
        "rpc/prune_old_records",
        json_body={},
        prefer="return=minimal",
        timeout=float(sync_settings().get("snapshot_timeout_sec") or 15.0),
    )
    cached = _load_sync_hashes()
    cached["prune@day"] = day
    _save_sync_hashes(cached)
    if ok:
        return "ok"
    if status in (404, 400) or "prune_old_records" in (msg or "").lower() or "pgrst202" in (msg or "").lower():
        return "skip: missing"
    return _redact(msg or "prune failed")


def start_snapshot_sync_loop() -> bool:
    """설정된 경우에만 스냅샷을 주기적으로 올린다. 해시가 같으면 push_all 이 업로드를 건너뛴다."""
    global _snapshot_thread
    if not is_configured() or not sync_settings().get("enabled", True):
        return False
    interval = float(sync_settings().get("snapshot_push_interval_sec") or 0)
    if interval <= 0:
        return False
    with _worker_lock:
        if _snapshot_thread is not None and _snapshot_thread.is_alive():
            return True
        _snapshot_stop.clear()
        _snapshot_thread = threading.Thread(
            target=_snapshot_sync_loop,
            args=(max(5.0, interval),),
            name="supabase-snapshot-sync",
            daemon=True,
        )
        _snapshot_thread.start()
    return True


def _snapshot_sync_loop(interval: float) -> None:
    while not _snapshot_stop.is_set():
        try:
            push_all()
        except Exception:
            pass
        try:
            prune_old_records_if_due()
        except Exception:
            pass
        if _snapshot_stop.wait(interval):
            break


def flush_event_queue(*, timeout: float = 3.0) -> bool:
    """큐에 남은 이벤트를 제한 시간 안에 비운다."""
    deadline = time.monotonic() + max(0.1, float(timeout))
    q = _queue
    if q is None:
        return True
    while time.monotonic() < deadline:
        if q.empty():
            return True
        time.sleep(0.05)
    return q.empty()


def _reset_runtime_for_tests() -> None:
    global _queue, _queue_maxsize, _worker, _drop_count, _event_key_supported, _last_success_at, _snapshot_thread
    _snapshot_stop.set()
    snap = _snapshot_thread
    if snap is not None and snap.is_alive() and snap is not threading.current_thread():
        snap.join(timeout=1.0)
    _snapshot_thread = None
    _worker_stop.set()
    worker = _worker
    if worker is not None and worker.is_alive() and worker is not threading.current_thread():
        worker.join(timeout=1.0)
    _worker_stop.clear()
    _queue = None
    _queue_maxsize = 0
    _worker = None
    _drop_count = 0
    _event_key_supported = None
    _last_success_at = ""


def queue_status() -> dict[str, Any]:
    worker = _worker
    return {
        "queue_size": _queue.qsize() if _queue is not None else 0,
        "queue_maxsize": _queue_maxsize,
        "dropped": _drop_count,
        "worker_alive": bool(worker is not None and worker.is_alive()),
        "last_success_at": _last_success_at,
    }


def _event_key_path() -> Path:
    override = (os.environ.get("SUPABASE_SYNC_EVENT_KEYS_PATH") or "").strip()
    return Path(override) if override else _EVENT_KEY_PATH


def _load_synced_event_keys() -> list[str]:
    try:
        raw = json.loads(_event_key_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    return [str(item) for item in raw if isinstance(item, str) and item]


def _remember_synced_event_keys(keys: list[str]) -> None:
    if not keys:
        return
    merged = _load_synced_event_keys()
    seen = set(merged)
    for key in keys:
        if key and key not in seen:
            merged.append(key)
            seen.add(key)
    merged = merged[-_EVENT_KEY_CACHE_MAX:]
    path = _event_key_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


_ANALYTICS_KEEP = (
    "days",
    "n_trips",
    "win_rate",
    "total_pnl",
    "daily_pnl",
    "guard_reasons",
    "data_warning",
    "as_of",
)


def _lean_overview(payload: dict) -> dict:
    """웹 개요 화면이 그리는 필드만 스냅샷에 남긴다."""
    bot = payload.get("bot") if isinstance(payload.get("bot"), dict) else {}
    memory = payload.get("memory") if isinstance(payload.get("memory"), dict) else {}
    return {
        "bot": {"active": bot.get("active") or "unknown"},
        "memory": {
            "mem_available_mb": memory.get("mem_available_mb"),
            "mem_total_mb": memory.get("mem_total_mb"),
        },
        "active_stop_count": payload.get("active_stop_count", 0),
        "buys_today": payload.get("buys_today", 0),
        "sells_today": payload.get("sells_today", 0),
        "guard_blocks_today": payload.get("guard_blocks_today", 0),
        "latest_briefing": str(payload.get("latest_briefing") or ""),
        "as_of": payload.get("as_of") or "",
        "data_warning": str(payload.get("data_warning") or ""),
    }


_POSITION_KEEP = ("name", "pnl_pct", "stage", "status")


def _lean_positions(payload: dict) -> dict:
    """웹 포지션 표와 CSV 가 쓰는 필드만 스냅샷에 남긴다."""
    rows = payload.get("positions")
    slim_rows = []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            slim_rows.append({key: row.get(key) for key in _POSITION_KEEP})
    return {
        "positions": slim_rows,
        "data_warning": str(payload.get("data_warning") or ""),
        "as_of": payload.get("as_of") or "",
    }


def _lean_analytics(payload: dict) -> dict:
    """웹 분석 화면이 쓰지 않는 필드를 스냅샷에서 뺀다."""
    out = {key: payload[key] for key in _ANALYTICS_KEEP if key in payload}
    rows = out.get("guard_reasons")
    if isinstance(rows, list):
        slim_rows = []
        for row in rows[:10]:
            if not isinstance(row, dict):
                continue
            slim_rows.append({k: v for k, v in row.items() if k != "sample_body"})
        out["guard_reasons"] = slim_rows
    return out


_REVIEW_DROP_KEYS = frozenset(
    {"closed_trades", "hold_review", "lessons", "guide", "warning_labels"}
)


def _lean_review_window(window: dict) -> dict:
    """웹 복기 화면이 쓰지 않는 청산·보유기간 상세를 뺀다."""
    return {k: v for k, v in window.items() if k not in _REVIEW_DROP_KEYS}


_REVIEW_RECORD_KEEP = (
    "at",
    "date",
    "name",
    "status",
    "status_label",
    "detail",
    "reason",
    "reason_detail",
    "next_action",
    "priority",
    "budget_blocked_krw",
    "chase_pct",
    "effective_rr",
    "qty",
    "steps",
    "close_vs_plan_pct",
    "blocked_notional",
)
_REVIEW_DETAIL_MAX = 400
_REVIEW_SUMMARY_MAX_LINES = 30
_REVIEW_SUMMARY_LINE_MAX = 240


def _clip_review_summary(
    window: dict,
    max_lines: int = _REVIEW_SUMMARY_MAX_LINES,
    line_limit: int = _REVIEW_SUMMARY_LINE_MAX,
) -> dict:
    """복기 요약 줄 수와 줄 길이를 저장 전에 자른다."""
    lines = window.get("summary_lines")
    if not isinstance(lines, list):
        return window
    clipped: list[Any] = []
    changed = len(lines) > max_lines
    for line in lines[:max_lines]:
        if isinstance(line, str) and len(line) > line_limit:
            clipped.append(_clip(line, line_limit))
            changed = True
        else:
            clipped.append(line)
    if not changed:
        return window
    out = dict(window)
    out["summary_lines"] = clipped
    return out


def _slim_review_records(window: dict) -> dict:
    """복기 표와보내기가 쓰는 기록 필드만 남긴다."""
    out = dict(window)
    for side in ("buy", "sell", "deferred"):
        block = out.get(side)
        if not isinstance(block, dict):
            continue
        records = block.get("records")
        if not isinstance(records, list):
            continue
        slim_block = dict(block)
        slim_block["records"] = [
            {key: row[key] for key in _REVIEW_RECORD_KEEP if key in row} if isinstance(row, dict) else row
            for row in records
        ]
        out[side] = slim_block
    return out


def _clip_review_records(window: dict, limit: int = _REVIEW_DETAIL_MAX) -> dict:
    """복기 표가 보여 주는 상세 문구를 저장 전에 자른다."""
    out = dict(window)
    for side in ("buy", "sell", "deferred"):
        block = out.get(side)
        if not isinstance(block, dict):
            continue
        records = block.get("records")
        if not isinstance(records, list):
            continue
        clipped = []
        changed = False
        for row in records:
            if not isinstance(row, dict):
                clipped.append(row)
                continue
            slim = dict(row)
            for key in ("detail", "reason_detail"):
                value = slim.get(key)
                if isinstance(value, str) and len(value) > limit:
                    slim[key] = _clip(value, limit)
                    changed = True
            clipped.append(slim)
        if changed:
            slim_block = dict(block)
            slim_block["records"] = clipped
            out[side] = slim_block
    return out


def _cap_review_window(window: dict, limit: int = 80) -> dict:
    out = dict(window)
    for side in ("buy", "sell", "deferred"):
        block = out.get(side)
        if not isinstance(block, dict):
            continue
        records = block.get("records")
        if not isinstance(records, list) or len(records) <= limit:
            continue
        slim = dict(block)
        slim["records"] = records[:limit]
        out[side] = slim
    return out


def _review_snapshot(loader: Any) -> dict:
    windows: dict[str, Any] = {}
    for days in (1, 3, 7):
        windows[str(days)] = _clip_review_summary(
            _clip_review_records(
                _slim_review_records(
                    _lean_review_window(_cap_review_window(loader.load_trade_review(days=days)))
                )
            )
        )
    base = windows.get("7") or {}
    return {
        "default_window": "7",
        "windows": windows,
        "as_of": base.get("as_of") or datetime.now(_KST).isoformat(timespec="seconds"),
        "data_warning": str(base.get("data_warning") or ""),
    }


def _safe_upsert(
    out: dict[str, str],
    key: str,
    payload: dict,
    client: httpx.Client,
    *,
    force: bool = False,
) -> None:
    try:
        ok, msg = upsert_snapshot(
            key,
            payload,
            data_warning=str(payload.get("data_warning") or ""),
            client=client,
            force=force,
        )
        out[key] = msg if ok and msg.startswith("skip:") else ("ok" if ok else msg)
    except Exception as exc:
        out[key] = _redact(f"{type(exc).__name__}: {exc}")


def _push_external(
    out: dict[str, str],
    client: httpx.Client,
    *,
    force: bool = False,
    required: bool = False,
) -> None:
    cfg = sync_settings()
    if not required and not cfg.get("sync_external_accounts", False):
        out["external_accounts"] = "skip: disabled"
        return
    try:
        from dashboard.data_loader import load_external_accounts_analysis
    except Exception as exc:
        out["external_accounts"] = _redact(f"skip: {type(exc).__name__}")
        return
    for account, key in (
        ("all", "external_accounts_all"),
        ("삼증", "external_accounts_삼증"),
        ("한투", "external_accounts_한투"),
    ):
        try:
            payload = load_external_accounts_analysis(account=account)
            if not isinstance(payload, dict):
                out[key] = "skip: empty"
                continue
            _safe_upsert(out, key, payload, client, force=force)
        except Exception as exc:
            out[key] = _redact(f"skip: {type(exc).__name__}: {exc}")


def _trailing_snapshot(limit: int) -> dict | None:
    path = _TRAILING_OUTCOME_PATH
    if not path.is_file():
        return None
    rows: list[dict] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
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
        safe = {k: v for k, v in row.items() if k != "code"}
        rows.append(safe)
    recent = rows[-max(1, int(limit)) :]
    summary: dict[str, Any] = {}
    try:
        from trading.trailing_stop import summarize_trailing_outcomes

        summary = summarize_trailing_outcomes(days=30)
    except Exception:
        summary = {"total": len(recent)}
    return {
        "as_of": datetime.now(_KST).isoformat(timespec="seconds"),
        "count": len(recent),
        "summary": summary,
        "records": recent,
        "data_warning": "",
    }


def _push_trailing(
    out: dict[str, str],
    client: httpx.Client,
    *,
    force: bool = False,
    required: bool = False,
) -> None:
    cfg = sync_settings()
    if not required and not cfg.get("sync_trailing_review", False):
        out["trailing_mfe_review"] = "skip: disabled"
        return
    try:
        limit = int(cfg.get("trailing_review_limit") or 200)
        payload = _trailing_snapshot(limit)
        if payload is None:
            out["trailing_mfe_review"] = "skip: missing"
            return
        _safe_upsert(out, "trailing_mfe_review", payload, client, force=force)
    except Exception as exc:
        out["trailing_mfe_review"] = _redact(f"skip: {type(exc).__name__}: {exc}")


def push_external_snapshots(*, force: bool = False) -> dict[str, str]:
    out: dict[str, str] = {}
    if not is_configured():
        return {"error": "SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY 필요"}
    timeout = float(sync_settings().get("snapshot_timeout_sec") or 15.0)
    with _client(timeout) as client:
        _push_external(out, client, force=force, required=True)
        _push_trailing(out, client, force=force, required=True)
    return out


def push_all(*, events_limit: int = 200, batch_size: int | None = None, force: bool = False) -> dict[str, str]:
    """로컬 data_loader · dashboard_events → Supabase."""
    out: dict[str, str] = {}
    if not is_configured():
        return {"error": "SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY 필요"}

    from dashboard import data_loader as loader
    from utils.dashboard_events import load_dashboard_events

    cfg = sync_settings()
    timeout = float(cfg.get("snapshot_timeout_sec") or 15.0)
    size = int(batch_size or cfg.get("bulk_batch_size") or 50)
    with _client(timeout) as client:
        overview = _lean_overview(loader.load_overview())
        _safe_upsert(out, "overview", overview, client, force=force)

        positions = _lean_positions(loader.load_positions())
        _safe_upsert(out, "positions", positions, client, force=force)

        analytics = _lean_analytics(loader.load_analytics(days=30))
        _safe_upsert(out, "analytics", analytics, client, force=force)

        review = _review_snapshot(loader)
        _safe_upsert(out, "review", review, client, force=force)

        try:
            from overseas.sector_map import heatmap_snapshot

            _safe_upsert(out, "us_sectors", heatmap_snapshot(), client, force=force)
        except Exception as exc:
            out["us_sectors"] = _redact(f"skip: {type(exc).__name__}")
        try:
            _safe_upsert(out, "signal_tags", signal_tags_snapshot(days=30, force=force), client, force=force)
        except Exception as exc:
            out["signal_tags"] = _redact(f"skip: {type(exc).__name__}")
        try:
            from trading.quant_lab import snapshot_payload

            _safe_upsert(out, "quant_lab", snapshot_payload(), client, force=force)
        except Exception as exc:
            out["quant_lab"] = _redact(f"skip: {type(exc).__name__}")

        _push_external(out, client, force=force)
        _push_trailing(out, client, force=force)

        events = [ev for ev in (load_dashboard_events(limit=events_limit) or []) if isinstance(ev, dict)]
        ok_n, fail_n, err = insert_events_batch(events, client=client, batch_size=size, force=force)
        skipped = max(0, len(events) - ok_n - fail_n)
        out["events"] = f"inserted~{ok_n}" + (f" skip~{skipped}" if skipped else "") + (f" failed~{fail_n}" if fail_n else "") + (f" last_err={err}" if err else "")
    return out


def push_events_only(*, limit: int = 500, batch_size: int | None = None, force: bool = False) -> dict[str, str]:
    if not is_configured():
        return {"error": "not configured"}
    from utils.dashboard_events import load_dashboard_events

    cfg = sync_settings()
    size = int(batch_size or cfg.get("bulk_batch_size") or 50)
    events = [ev for ev in (load_dashboard_events(limit=limit) or []) if isinstance(ev, dict)]
    timeout = float(cfg.get("event_timeout_sec") or 8.0)
    with _client(timeout) as client:
        ok_n, fail_n, err = insert_events_batch(events, client=client, batch_size=size, force=force)
    skipped = max(0, len(events) - ok_n - fail_n)
    return {"events": f"inserted~{ok_n}", "skipped": skipped, "failed": fail_n, "error": err}


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m utils.supabase_sync")
    sub = parser.add_subparsers(dest="cmd", required=True)
    push = sub.add_parser("push", help="스냅샷 전체 + 최근 이벤트 배치 적재")
    push.add_argument("--events-limit", type=int, default=200)
    push.add_argument("--batch-size", type=int, default=50)
    push.add_argument("--force", action="store_true", help="해시 캐시를 무시하고 스냅샷을 다시 올린다")
    pe = sub.add_parser("push-events", help="로컬 이벤트만 배치 적재")
    pe.add_argument("--limit", type=int, default=500)
    pe.add_argument("--batch-size", type=int, default=50)
    sub.add_parser("push-external", help="외부계좌·트레일링 복기 스냅샷만 업서트")
    sub.add_parser("status", help="설정·큐 상태 확인 (시크릿 미출력)")
    args = parser.parse_args(argv)

    if args.cmd == "status":
        state = queue_status()
        print(json.dumps({
            "configured": is_configured(),
            "url_set": bool(supabase_url()),
            "service_role_set": bool(service_role_key()),
            **state,
        }, ensure_ascii=False))
        return 0
    if args.cmd == "push":
        print(json.dumps(push_all(events_limit=args.events_limit, batch_size=args.batch_size, force=args.force), ensure_ascii=False, indent=2))
        flush_event_queue(timeout=3.0)
        return 0
    if args.cmd == "push-events":
        print(json.dumps(push_events_only(limit=args.limit, batch_size=args.batch_size), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "push-external":
        print(json.dumps(push_external_snapshots(), ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
