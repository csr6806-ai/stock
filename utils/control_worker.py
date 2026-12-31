"""Supabase control_commands 큐를 폴링해 허용된 원격 명령만 실행한다.

CLI:
  python -m utils.control_worker once
  python -m utils.control_worker loop
"""

from __future__ import annotations

import json
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from utils import supabase_sync as ss

_KST = ZoneInfo("Asia/Seoul")
_ROOT = Path(__file__).resolve().parent.parent
_FLAGS_PATH = _ROOT / "config" / "data" / "runtime_flags.json"
_ALLOW = (
    "PAUSE_AUTO_BUY",
    "RESUME_AUTO_BUY",
    "EMERGENCY_STOP",
    "RUN_PICK",
    "RUN_MORNING",
    "SYNC_NOW",
    "RUN_QUANT_LAB",
    "PROMOTE_WEIGHT_CANDIDATE",
    "ROLLBACK_WEIGHTS",
)
_EMOJI_RANGES = (
    (0x1F300, 0x1FAFF),
    (0x2700, 0x27BF),
    (0x1F1E6, 0x1F1FF),
)

_loop_thread: threading.Thread | None = None
_loop_stop = threading.Event()


def control_settings() -> dict[str, Any]:
    merged = {
        "enabled": True,
        "poll_interval_sec": 15,
        "command_ttl_sec": 300,
        "allow_emergency_stop": True,
        "allow_remote_pick": True,
    }
    for path in (
        _ROOT / "config" / "data" / "settings-default.json",
        _ROOT / "config" / "data" / "settings.json",
    ):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            continue
        block = raw.get("control_tower") if isinstance(raw, dict) else None
        if isinstance(block, dict):
            merged.update(block)
    return merged


def flags_path() -> Path:
    return _FLAGS_PATH


def load_runtime_flags(path: Path | None = None) -> dict[str, Any]:
    target = path or _FLAGS_PATH
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return {"auto_buy_paused": False, "emergency_stop": False}
    if not isinstance(data, dict):
        return {"auto_buy_paused": False, "emergency_stop": False}
    return {
        "auto_buy_paused": bool(data.get("auto_buy_paused")),
        "emergency_stop": bool(data.get("emergency_stop")),
    }


def save_runtime_flags(flags: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    target = path or _FLAGS_PATH
    clean = {
        "auto_buy_paused": bool(flags.get("auto_buy_paused")),
        "emergency_stop": bool(flags.get("emergency_stop")),
        "updated_at": datetime.now(_KST).strftime("%Y-%m-%d %H:%M:%S"),
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    return clean


def auto_buy_paused(path: Path | None = None) -> bool:
    flags = load_runtime_flags(path)
    return bool(flags.get("auto_buy_paused") or flags.get("emergency_stop"))


def _has_emoji(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if any(lo <= code <= hi for lo, hi in _EMOJI_RANGES):
            return True
    return False


def format_command_notice(command_type: str, status: str, requested_by: str, result_msg: str) -> str:
    stamp = datetime.now(_KST).strftime("%Y-%m-%d %H:%M:%S")
    text = "\n".join(
        [
            "====================",
            "[1] 원격 제어 명령 실행 완료",
            f"* 명령: {command_type}",
            f"* 상태: {status}",
            f"* 요청 출처: {requested_by or 'web_admin'}",
            f"* 결과: {result_msg}",
            f"* 시각: {stamp}",
            "====================",
        ]
    )
    if _has_emoji(text):
        raise ValueError("원격 제어 알림에 이모지를 넣을 수 없습니다.")
    return text


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _parse_ts(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def _request_json(method: str, path: str, *, params: dict | None = None, body: Any = None, prefer: str = "return=representation") -> tuple[bool, Any, str]:
    if not ss.is_configured():
        return False, None, "supabase not configured"
    timeout = 12.0
    try:
        with ss._client(timeout) as client:
            response = client.request(
                method,
                f"{ss.supabase_url()}/rest/v1/{path}",
                headers=ss._headers(prefer=prefer),
                params=params,
                json=body,
            )
    except Exception as exc:
        return False, None, ss._redact(f"{type(exc).__name__}: {exc}")
    if response.status_code >= 400:
        return False, None, ss._redact(f"http {response.status_code}")
    if not response.text:
        return True, [], ""
    try:
        return True, response.json(), ""
    except ValueError:
        return False, None, "invalid json"


class CommandStore:
    """테스트에서 바꿔 끼울 수 있는 명령 저장소."""

    def list_pending(self, *, limit: int = 5) -> list[dict]:
        ok, data, err = _request_json(
            "GET",
            "control_commands",
            params={
                "select": "id,command_type,payload,status,requested_by,result_msg,created_at,expires_at,executed_at",
                "status": "eq.PENDING",
                "order": "created_at.asc",
                "limit": str(limit),
            },
        )
        if not ok:
            raise RuntimeError(err or "pending query failed")
        return [row for row in (data or []) if isinstance(row, dict)]

    def update(self, command_id: str, fields: dict, *, expected_status: str | None = None) -> bool:
        params = {"id": f"eq.{command_id}"}
        if expected_status:
            params["status"] = f"eq.{expected_status}"
        ok, data, err = _request_json("PATCH", "control_commands", params=params, body=fields)
        if not ok:
            raise RuntimeError(err or "update failed")
        return bool(data)


def _cancel_pending_buys() -> str:
    from api.ka10075 import fn_ka10075
    from api.kt10003 import fn_kt10003
    from utils.helpers import login_host

    host = login_host()
    if not host:
        return "로그인 없어 미체결 매수 취소는 건너뜀"
    try:
        result = fn_ka10075(host, trde_tp="2")
    except Exception as exc:
        return f"미체결 매수 조회 실패: {type(exc).__name__}"
    rows = result.get("oso") if isinstance(result, dict) else None
    if not isinstance(rows, list):
        return "미체결 매수 목록 없음"
    cancelled = 0
    failed = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        ord_no = str(row.get("ord_no") or "").strip()
        code = str(row.get("stk_cd") or "").strip()
        if not ord_no or not code:
            continue
        try:
            fn_kt10003(host, ord_no, code)
            cancelled += 1
        except Exception:
            failed += 1
    return f"미체결 매수 취소 {cancelled}건" + (f" · 실패 {failed}건" if failed else "")


def execute_command(command_type: str, *, flags_file: Path | None = None, payload: dict | None = None) -> tuple[bool, str]:
    cfg = control_settings()
    kind = str(command_type or "").strip().upper()
    if kind not in _ALLOW:
        return False, "허용되지 않은 명령"
    if kind == "PAUSE_AUTO_BUY":
        save_runtime_flags({"auto_buy_paused": True, "emergency_stop": False}, flags_file)
        return True, "자동매매 신규 진입 일시정지 플래그 활성화"
    if kind == "RESUME_AUTO_BUY":
        save_runtime_flags({"auto_buy_paused": False, "emergency_stop": False}, flags_file)
        return True, "자동매매 신규 진입 일시정지 해제"
    if kind == "EMERGENCY_STOP":
        if not bool(cfg.get("allow_emergency_stop", True)):
            return False, "긴급 정지 비활성"
        save_runtime_flags({"auto_buy_paused": True, "emergency_stop": True}, flags_file)
        cancel_msg = _cancel_pending_buys()
        return True, f"신규 매수 중단 · 보유 종목은 유지 · {cancel_msg}"
    if kind in {"RUN_PICK", "RUN_MORNING"}:
        if not bool(cfg.get("allow_remote_pick", True)):
            return False, "원격 추천 실행 비활성"
        from telegram.analysis_gate import analysis_lock
        from telegram.commands.pick_cmd import execute_morning, execute_pick
        from utils.settings import get_nextday_pick

        if analysis_lock.locked():
            return False, "다른 분석이 진행 중"
        pick_cfg = get_nextday_pick()
        if kind == "RUN_PICK":
            execute_pick(str(pick_cfg.get("cond_seq") or "0"), int(pick_cfg.get("top_n") or 3), scheduled=False)
            return True, "익일 추천 실행"
        execute_morning(scheduled=False)
        return True, "오전 추천 실행"
    if kind == "SYNC_NOW":
        out = ss.push_all()
        if out.get("error"):
            return False, str(out.get("error"))
        return True, "스냅샷 동기화 완료"
    if kind == "RUN_QUANT_LAB":
        from telegram.analysis_gate import analysis_lock
        from trading.quant_lab import run_lab

        if analysis_lock.locked():
            return False, "다른 분석이 진행 중"
        report = run_lab(notify=False)
        if not report.get("ok"):
            return False, str(report.get("error") or "퀀트 랩 실행 실패")
        return True, f"퀀트 랩 검증 완료 · 표본 {report.get('sample_count', 0)}건"
    if kind == "PROMOTE_WEIGHT_CANDIDATE":
        from trading.quant_lab import promote_candidate

        body = payload if isinstance(payload, dict) else {}
        candidate_id = str(body.get("candidate_id") or "").strip()
        if not candidate_id:
            return False, "candidate_id 필요"
        return promote_candidate(candidate_id)
    if kind == "ROLLBACK_WEIGHTS":
        from trading.quant_lab import rollback_last_promotion

        return rollback_last_promotion()
    return False, "허용되지 않은 명령"


def process_once(
    *,
    store: CommandStore | None = None,
    executor: Callable[[str], tuple[bool, str]] | None = None,
    notify: Callable[[str], Any] | None = None,
    flags_file: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """대기 명령을 최대 5건 처리한다. DB 오류면 실행하지 않고 닫는다."""
    cfg = control_settings()
    if not bool(cfg.get("enabled", True)):
        return {"ok": True, "skipped": "disabled", "done": 0}
    book = store or CommandStore()
    def _default_run(kind: str, payload: dict | None = None) -> tuple[bool, str]:
        return execute_command(kind, flags_file=flags_file, payload=payload)

    run = executor or _default_run
    stamp = now or _now_utc()
    try:
        pending = book.list_pending(limit=5)
    except Exception as exc:
        return {"ok": False, "error": ss._redact(str(exc)), "done": 0}

    done = 0
    expired = 0
    failed = 0
    for row in pending:
        command_id = str(row.get("id") or "")
        kind = str(row.get("command_type") or "").strip().upper()
        expires = _parse_ts(row.get("expires_at"))
        if not command_id:
            continue
        if expires is not None and expires <= stamp:
            try:
                book.update(
                    command_id,
                    {"status": "EXPIRED", "result_msg": "만료", "executed_at": stamp.isoformat()},
                    expected_status="PENDING",
                )
                expired += 1
            except Exception as exc:
                return {"ok": False, "error": ss._redact(str(exc)), "done": done, "expired": expired}
            continue
        if kind not in _ALLOW:
            try:
                book.update(
                    command_id,
                    {"status": "FAILED", "result_msg": "허용되지 않은 명령", "executed_at": stamp.isoformat()},
                    expected_status="PENDING",
                )
                failed += 1
            except Exception as exc:
                return {"ok": False, "error": ss._redact(str(exc)), "done": done}
            continue
        try:
            claimed = book.update(command_id, {"status": "RUNNING"}, expected_status="PENDING")
        except Exception as exc:
            return {"ok": False, "error": ss._redact(str(exc)), "done": done}
        if not claimed:
            continue
        try:
            try:
                ok, msg = run(kind, row.get("payload") if isinstance(row.get("payload"), dict) else {})
            except TypeError:
                ok, msg = run(kind)
        except Exception as exc:
            ok, msg = False, f"{type(exc).__name__}"
        status = "DONE" if ok else "FAILED"
        try:
            book.update(
                command_id,
                {
                    "status": status,
                    "result_msg": str(msg or "")[:300],
                    "executed_at": datetime.now(timezone.utc).isoformat(),
                },
                expected_status="RUNNING",
            )
        except Exception as exc:
            return {"ok": False, "error": ss._redact(str(exc)), "done": done}
        notice = format_command_notice(kind, status, str(row.get("requested_by") or "web_admin"), str(msg or ""))
        sender = notify
        if sender is None:
            try:
                from telegram.tel_send import send_message

                sender = send_message
            except Exception:
                sender = None
        if sender is not None:
            try:
                sender(notice)
            except Exception as exc:
                print(f"[control] 텔레그램 알림 실패: {type(exc).__name__}", flush=True)
        if ok:
            done += 1
        else:
            failed += 1
    return {"ok": True, "done": done, "expired": expired, "failed": failed}


def start_control_loop() -> bool:
    global _loop_thread
    cfg = control_settings()
    if not bool(cfg.get("enabled", True)) or not ss.is_configured():
        return False
    if _loop_thread and _loop_thread.is_alive():
        return True
    _loop_stop.clear()

    def _run() -> None:
        interval = max(5, int(cfg.get("poll_interval_sec") or 15))
        while not _loop_stop.is_set():
            try:
                process_once()
            except Exception as exc:
                print(f"[control] 폴링 실패: {type(exc).__name__}", flush=True)
            _loop_stop.wait(interval)

    _loop_thread = threading.Thread(target=_run, name="control-worker", daemon=True)
    _loop_thread.start()
    return True


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = (args[0] if args else "once").strip().lower()
    if cmd == "loop":
        if not start_control_loop():
            print(json.dumps({"ok": False, "error": "control loop not started"}, ensure_ascii=False))
            return 1
        try:
            while True:
                time.sleep(30)
        except KeyboardInterrupt:
            _loop_stop.set()
        return 0
    result = process_once()
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
