"""Drive 고도화 프롬프트 순차 적용 — Gemini 패치 · 테스트 · 변경이력 · git push."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

from telegram.tel_send import send_message
from utils.dev_prompt_registry import add as registry_add
from utils.drive_prompt_apply import classify, is_prompt_file, pending_sorted, sort_key
from utils.gemini import extract_text, post_gemini
from utils import google_drive

LOG = "[drive-apply]"
_ROOT = Path(__file__).resolve().parent.parent
_STATE = _ROOT / "logs" / "changes" / "drive_apply_state.json"
_MIRROR = _ROOT / "dev_prompts"
_lock = threading.Lock()
_stop = threading.Event()

_ALLOWED = re.compile(
    r"^(?:(?:trading|telegram|utils|api|kis|tests|overseas)/[A-Za-z0-9_./\-]+\.(?:py|md)"
    r"|config/data/settings-default\.json"
    r"|command_guide\.md)$"
)
_FORBIDDEN = ("config/config.py", "config/data/settings.json", ".env")

_IMPLEMENT_PROMPT = """당신은 ai-stock Python 저장소의 시니어 개발자입니다.
Google Drive 고도화 프롬프트 하나를 현재 코드에 맞게 구현합니다.

규칙:
- 키움 API는 api/, 한투는 kis/, 매매는 trading/, 텔레그램 명령은 telegram/commands/, 공통은 utils/
- config/config.py 와 config/data/settings.json 수정 금지. 기본값은 config/data/settings-default.json
- 프롬프트의 핵심 수정 대상을 우선하고, 기존 함수·설정 키를 재사용
- patches: search_replace 는 old_string 이 파일에 정확히 1번만 나오게
- full_file 은 신규 파일 또는 전면 교체가 필요할 때만
- 반드시 JSON 하나만 출력
"""

_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "changelog_title": {"type": "STRING"},
        "changelog_summary": {"type": "STRING"},
        "changelog_details": {"type": "ARRAY", "items": {"type": "STRING"}},
        "test_modules": {"type": "ARRAY", "items": {"type": "STRING"}},
        "patches": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "path": {"type": "STRING"},
                    "kind": {"type": "STRING"},
                    "old_string": {"type": "STRING"},
                    "new_string": {"type": "STRING"},
                    "content": {"type": "STRING"},
                },
                "required": ["path", "kind"],
            },
        },
    },
    "required": ["changelog_title", "changelog_summary", "patches"],
}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_state() -> dict:
    if not _STATE.exists():
        return {}
    try:
        data = json.loads(_STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(data: dict) -> None:
    _STATE.parent.mkdir(parents=True, exist_ok=True)
    _STATE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def is_running() -> bool:
    return bool(load_state().get("running"))


def request_stop() -> None:
    _stop.set()


def _drive_cfg() -> dict:
    defaults = {
        "folder_id": google_drive.DEFAULT_FOLDER_ID,
        "max_files": 8,
        "implement_timeout_sec": 180,
        "git_push": True,
    }
    try:
        from utils.settings import get_drive_apply

        return {**defaults, **get_drive_apply()}
    except Exception:
        return defaults


def scan_drive() -> list[dict]:
    cfg = _drive_cfg()
    folder_id = str(cfg.get("folder_id") or google_drive.DEFAULT_FOLDER_ID)
    rows: list[dict] = []
    for item in google_drive.list_folder(folder_id):
        if not is_prompt_file(item):
            continue
        name = str(item.get("name") or "")
        text = google_drive.download_text(str(item["id"]), str(item.get("mimeType") or ""))
        _mirror(name, text)
        info = classify(name, text)
        rows.append(
            {
                "name": name if name.lower().endswith(".md") else f"{name}.md",
                "id": item.get("id"),
                "text": text,
                **info,
            }
        )
    rows.sort(key=lambda r: sort_key(str(r.get("name") or "")))
    return rows


def _mirror(name: str, text: str) -> None:
    fname = name if name.lower().endswith(".md") else f"{name}.md"
    if fname.startswith(".") or "/" in fname or "\\" in fname:
        return
    try:
        _MIRROR.mkdir(parents=True, exist_ok=True)
        (_MIRROR / fname).write_text(text, encoding="utf-8")
    except OSError:
        pass


def format_list(rows: list[dict]) -> str:
    pending = pending_sorted(rows)
    lines = [
        "====================",
        "[1] Drive 고도화 파일",
        f"* 전체 {len(rows)}건 · 미적용 {len(pending)}건",
    ]
    for i, row in enumerate(rows, 1):
        mark = {"pending": "미적용", "applied": "적용됨", "skipped": "제외"}.get(str(row.get("status")), "?")
        lines.append(f"- {i}. [{mark}] {row.get('name')} · {row.get('reason')}")
    if pending:
        lines.append("> 적용: 드라이브적용  (미적용을 날짜순으로 1건씩)")
    else:
        lines.append("> 미적용 파일 없음")
    lines.append("====================")
    return "\n".join(lines)


def format_status() -> str:
    st = load_state()
    if not st:
        return "[드라이브적용] 아직 실행 기록이 없습니다. `드라이브적용 list` 로 목록을 확인하세요."
    lines = [
        "[드라이브적용 상태]",
        f"* 실행: {'진행 중' if st.get('running') else '대기'}",
        f"* 최근: {st.get('updated_at') or '-'}",
    ]
    if st.get("current"):
        lines.append(f"* 현재 파일: {st.get('current')}")
    if st.get("last_result"):
        lines.append(f"> {st.get('last_result')}")
    return "\n".join(lines)


def _validate_path(rel: str) -> str | None:
    rel = rel.replace("\\", "/").strip().lstrip("/")
    if not rel or any(rel == p or rel.startswith(p) for p in _FORBIDDEN):
        return None
    if not _ALLOWED.match(rel):
        return None
    return rel


def _snapshot(paths: list[str]) -> dict[str, str | None]:
    snap: dict[str, str | None] = {}
    for rel in paths:
        path = _ROOT / rel
        snap[rel] = path.read_text(encoding="utf-8") if path.is_file() else None
    return snap


def _restore(snap: dict[str, str | None]) -> None:
    for rel, text in snap.items():
        path = _ROOT / rel
        if text is None:
            if path.is_file():
                path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")


def _apply_patch(patch: dict) -> tuple[bool, str]:
    rel = _validate_path(str(patch.get("path") or ""))
    if not rel:
        return False, f"경로 거부: {patch.get('path')}"
    path = _ROOT / rel
    kind = str(patch.get("kind") or "search_replace").lower()
    if kind == "full_file":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(patch.get("content") or ""), encoding="utf-8", newline="\n")
        return True, rel
    if not path.is_file():
        return False, f"파일 없음: {rel}"
    old = str(patch.get("old_string") or "")
    new = str(patch.get("new_string") or "")
    text = path.read_text(encoding="utf-8")
    if not old or text.count(old) != 1:
        return False, f"치환 실패: {rel}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8", newline="\n")
    return True, rel


def _ask_implement(prompt_name: str, prompt_text: str, *, max_files: int) -> tuple[dict | None, str]:
    hints = re.findall(
        r"(?:trading|telegram|utils|api|kis|tests|overseas)/[\w./\-]+\.py|config/data/settings-default\.json",
        prompt_text,
    )
    snippets: dict[str, str] = {}
    budget = 16000
    for rel in hints:
        path = _ROOT / rel
        if not path.is_file() or budget < 400:
            continue
        body = path.read_text(encoding="utf-8")
        if len(body) > budget:
            body = body[: budget - 20] + "\n# ... truncated"
        snippets[rel] = body
        budget -= len(body)
    context = {
        "file": prompt_name,
        "prompt": prompt_text[:20000],
        "max_files": max_files,
        "file_snippets": snippets,
    }
    payload, error = post_gemini(
        {
            "systemInstruction": {"parts": [{"text": _IMPLEMENT_PROMPT}]},
            "contents": [{"parts": [{"text": json.dumps(context, ensure_ascii=False)}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": _SCHEMA,
                "temperature": 0.2,
            },
        },
        log_tag="drive-apply",
    )
    if error:
        return None, error[:200]
    text, error = extract_text(payload or {})
    if error:
        return None, error[:200]
    try:
        data = json.loads(text or "{}")
    except json.JSONDecodeError as exc:
        return None, str(exc)
    return data if isinstance(data, dict) else None, ""


def _run_tests(modules: list[str]) -> tuple[bool, str]:
    if not modules:
        return True, "테스트 생략"
    args = [sys.executable, "-m", "unittest", *[m if m.startswith("tests.") else f"tests.{m}" for m in modules]]
    try:
        proc = subprocess.run(args, cwd=_ROOT, capture_output=True, text=True, timeout=180, encoding="utf-8")
    except subprocess.TimeoutExpired:
        return False, "unittest 시간 초과"
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    tail = "\n".join(out.splitlines()[-8:])
    return proc.returncode == 0, tail or f"exit {proc.returncode}"


def _changelog(title: str, summary: str, details: list) -> None:
    detail_args: list[str] = []
    for item in details[:6]:
        text = str(item).strip()
        if text:
            detail_args.extend(["--detail", text[:200]])
    subprocess.run(
        [
            sys.executable,
            "-m",
            "utils.changelog",
            "add",
            "--title",
            title[:80],
            "--summary",
            summary[:240],
            *detail_args,
        ],
        cwd=_ROOT,
        timeout=60,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        check=False,
    )


def apply_one(row: dict) -> tuple[bool, str]:
    cfg = _drive_cfg()
    max_files = max(1, min(12, int(cfg.get("max_files") or 8)))
    name = str(row.get("name") or "")
    text = str(row.get("text") or "")
    data, err = _ask_implement(name, text, max_files=max_files)
    if not data:
        return False, err or "구현 응답 없음"
    patches = [p for p in (data.get("patches") or []) if isinstance(p, dict)][:max_files]
    paths = []
    for patch in patches:
        rel = _validate_path(str(patch.get("path") or ""))
        if rel and rel not in paths:
            paths.append(rel)
    if not paths:
        return False, "적용할 패치 없음"
    snap = _snapshot(paths)
    applied: list[str] = []
    errors: list[str] = []
    for patch in patches:
        ok, msg = _apply_patch(patch)
        if ok:
            applied.append(msg)
        else:
            errors.append(msg)
    if not applied:
        _restore(snap)
        return False, "; ".join(errors[:4]) or "패치 실패"

    modules = [str(m).strip() for m in (data.get("test_modules") or []) if str(m).strip()]
    if not modules:
        modules = [Path(p).stem for p in paths if p.startswith("tests/test_")]
    ok_test, test_out = _run_tests(modules[:6])
    if not ok_test:
        _restore(snap)
        return False, f"테스트 실패로 되돌림\n{test_out[:500]}"

    title = str(data.get("changelog_title") or name)[:80]
    summary = str(data.get("changelog_summary") or row.get("effect") or "")[:240]
    details = data.get("changelog_details") if isinstance(data.get("changelog_details"), list) else []
    try:
        _changelog(title, summary, details)
    except Exception as exc:
        errors.append(f"changelog: {exc}")
    try:
        registry_add(
            str(row.get("background") or ""),
            str(row.get("effect") or ""),
            title=title,
            files=applied,
        )
    except Exception as exc:
        errors.append(f"registry: {exc}")
    try:
        from utils.dev_prompt_queue import mark

        mark(name, "done")
    except Exception:
        pass

    push_note = ""
    if cfg.get("git_push", True):
        try:
            from utils import git_sync

            result = git_sync.sync(f"drive apply: {title}", notify=False)
            push_note = result.message.splitlines()[0] if result.message else "git push"
        except Exception as exc:
            push_note = f"git push 실패: {exc}"

    extra = f" · {push_note}" if push_note else ""
    warn = f" · 경고 {len(errors)}" if errors else ""
    return True, f"{name} 적용 · 파일 {len(applied)}개{extra}{warn}"


def run_apply() -> None:
    if not _lock.acquire(blocking=False):
        send_message("[드라이브적용] 이미 실행 중입니다.")
        return
    _stop.clear()
    _save_state({"running": True, "updated_at": _now(), "current": "", "last_result": "시작"})
    try:
        if not google_drive.credentials_ready():
            msg = "[드라이브적용] " + google_drive.auth_help()
            _save_state({"running": False, "updated_at": _now(), "last_result": "Drive 인증 없음"})
            send_message(msg)
            return
        send_message("[드라이브적용] Drive 폴더를 읽고 미적용 파일을 날짜순으로 적용합니다.")
        rows = scan_drive()
        pending = pending_sorted(rows)
        if not pending:
            msg = "[드라이브적용] 미적용 파일이 없습니다.\n" + format_list(rows)
            _save_state({"running": False, "updated_at": _now(), "last_result": "미적용 없음"})
            send_message(msg)
            return
        send_message(
            "[드라이브적용] 대기 "
            + str(len(pending))
            + "건\n"
            + "\n".join(f"- {r['name']}" for r in pending[:12])
        )
        done = 0
        for row in pending:
            if _stop.is_set():
                _save_state(
                    {
                        "running": False,
                        "updated_at": _now(),
                        "last_result": f"중지 · 완료 {done}건",
                    }
                )
                send_message(f"[드라이브적용] 중지했습니다. 완료 {done}건.")
                return
            name = str(row.get("name") or "")
            _save_state({"running": True, "updated_at": _now(), "current": name, "last_result": "적용 중"})
            send_message(f"[드라이브적용] 시작 · {name}")
            ok, detail = apply_one(row)
            if not ok:
                _save_state(
                    {
                        "running": False,
                        "updated_at": _now(),
                        "current": name,
                        "last_result": f"실패 · {detail[:180]}",
                    }
                )
                send_message(f"[드라이브적용] 실패 · {name}\n{detail[:800]}\n> 이후 파일은 적용하지 않았습니다.")
                return
            done += 1
            send_message(f"[드라이브적용] 완료 · {detail}")
        _save_state({"running": False, "updated_at": _now(), "last_result": f"완료 {done}건"})
        send_message(f"[드라이브적용] 미적용 파일 {done}건을 순서대로 적용했습니다.")
    except Exception as exc:
        _save_state({"running": False, "updated_at": _now(), "last_result": f"오류 · {exc}"[:200]})
        send_message(f"[드라이브적용] 오류: {exc}")
        print(f"{LOG} {exc}", flush=True)
    finally:
        st = load_state()
        if st.get("running"):
            st["running"] = False
            st["updated_at"] = _now()
            _save_state(st)
        _lock.release()


def start_apply_thread() -> bool:
    if is_running() or _lock.locked():
        return False
    threading.Thread(target=run_apply, name="drive-apply", daemon=True).start()
    return True
