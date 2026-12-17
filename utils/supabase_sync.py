"""Supabase REST 적재 — 대시보드 스냅샷·이벤트.

환경변수 (워커/서버 전용, git·클라이언트 노출 금지):
  SUPABASE_URL 또는 NEXT_PUBLIC_SUPABASE_URL
  SUPABASE_SERVICE_ROLE_KEY

CLI:
  python -m utils.supabase_sync push          # overview/positions/analytics/review + 최근 이벤트
  python -m utils.supabase_sync push-events   # 로컬 JSONL → dashboard_events
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

_KST = ZoneInfo("Asia/Seoul")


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


def _headers() -> dict[str, str]:
    return {
        "apikey": service_role_key(),
        "Authorization": f"Bearer {service_role_key()}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=minimal",
    }


def _request(method: str, path: str, *, json_body: Any = None, params: dict | None = None) -> tuple[bool, str]:
    if not is_configured():
        return False, "supabase not configured"
    url = f"{supabase_url()}/rest/v1/{path.lstrip('/')}"
    try:
        with httpx.Client(timeout=20.0) as client:
            resp = client.request(method, url, headers=_headers(), json=json_body, params=params)
        if resp.status_code >= 400:
            return False, f"{resp.status_code}: {resp.text[:300]}"
        return True, "ok"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def upsert_snapshot(key: str, payload: dict, *, data_warning: str = "") -> tuple[bool, str]:
    as_of = payload.get("as_of") or datetime.now(_KST).isoformat(timespec="seconds")
    row = {
        "key": key,
        "payload": payload,
        "data_warning": data_warning or str(payload.get("data_warning") or ""),
        "as_of": as_of,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    return _request("POST", "dashboard_snapshots", json_body=row, params={"on_conflict": "key"})


def insert_event(row: dict) -> tuple[bool, str]:
    body = {
        "ts": row.get("ts") or datetime.now(_KST).isoformat(timespec="seconds"),
        "category": str(row.get("category") or "")[:40],
        "title": str(row.get("title") or "")[:300],
        "body": str(row.get("body") or "")[:8000],
        "meta": {
            k: v
            for k, v in row.items()
            if k not in ("ts", "category", "title", "body")
        },
    }
    headers = _headers()
    headers["Prefer"] = "return=minimal"
    url = f"{supabase_url()}/rest/v1/dashboard_events"
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(url, headers=headers, json=body)
        if resp.status_code >= 400:
            return False, f"{resp.status_code}: {resp.text[:300]}"
        return True, "ok"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def push_event_best_effort(row: dict) -> None:
    """record_dashboard_event 훅용 — 실패해도 예외 없음."""
    if not is_configured():
        return
    try:
        insert_event(row)
    except Exception:
        pass


def push_all(*, events_limit: int = 200) -> dict[str, str]:
    """로컬 data_loader · dashboard_events → Supabase."""
    out: dict[str, str] = {}
    if not is_configured():
        return {"error": "SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY 필요"}

    from dashboard import data_loader as loader
    from utils.dashboard_events import load_dashboard_events

    overview = loader.load_overview()
    ok, msg = upsert_snapshot("overview", overview, data_warning=str(overview.get("data_warning") or ""))
    out["overview"] = "ok" if ok else msg

    positions = loader.load_positions()
    ok, msg = upsert_snapshot("positions", positions, data_warning=str(positions.get("data_warning") or ""))
    out["positions"] = "ok" if ok else msg

    analytics = loader.load_analytics(days=30)
    ok, msg = upsert_snapshot("analytics", analytics, data_warning=str(analytics.get("data_warning") or ""))
    out["analytics"] = "ok" if ok else msg

    # 웹 복기 탭 1/3/7일 전환용 windows 포함 (기본 payload는 7일)
    windows = {str(d): loader.load_trade_review(days=d) for d in (1, 3, 7)}
    review = {
        **windows["7"],
        "windows": windows,
    }
    ok, msg = upsert_snapshot("review", review, data_warning=str(review.get("data_warning") or ""))
    out["review"] = "ok" if ok else msg

    events = load_dashboard_events(limit=events_limit) or []
    ok_n = 0
    err = ""
    for ev in events:
        if not isinstance(ev, dict):
            continue
        ok, msg = insert_event(ev)
        if ok:
            ok_n += 1
        else:
            err = msg
    out["events"] = f"inserted~{ok_n}" + (f" last_err={err}" if err else "")
    return out


def push_events_only(*, limit: int = 500) -> dict[str, str]:
    if not is_configured():
        return {"error": "not configured"}
    from utils.dashboard_events import load_dashboard_events

    events = load_dashboard_events(limit=limit) or []
    ok_n = 0
    err = ""
    for ev in events:
        if not isinstance(ev, dict):
            continue
        ok, msg = insert_event(ev)
        if ok:
            ok_n += 1
        else:
            err = msg
    return {"events": f"inserted~{ok_n}", "error": err}


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m utils.supabase_sync")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("push", help="overview/positions/analytics/review + 최근 이벤트 적재")
    pe = sub.add_parser("push-events", help="로컬 이벤트만 적재")
    pe.add_argument("--limit", type=int, default=500)
    sub.add_parser("status", help="설정 여부만 확인 (시크릿 미출력)")
    args = parser.parse_args(argv)

    if args.cmd == "status":
        print(json.dumps({
            "configured": is_configured(),
            "url_set": bool(supabase_url()),
            "service_role_set": bool(service_role_key()),
        }, ensure_ascii=False))
        return 0
    if args.cmd == "push":
        print(json.dumps(push_all(), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "push-events":
        print(json.dumps(push_events_only(limit=args.limit), ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
