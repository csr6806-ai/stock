"""승인된 고도화 과제 — Gemini 설계·패치·테스트·변경이력."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from utils.elevate_state import finish_run, get_pending, set_running
from utils.gemini import extract_text, post_gemini_async
from utils.safe_patch import apply_full_file, apply_search_replace

LOG = "[elevate-implement]"
_HISTORY = Path(__file__).resolve().parent.parent / "logs" / "review" / "elevate_implement.jsonl"

_IMPLEMENT_PROMPT = """당신은 ai-stock Python 저장소의 시니어 개발자입니다.
사용자가 승인한 고도화 과제를 **한 번에** 구현합니다.

규칙:
- 키움 API는 api/, 매매는 trading/, 텔레그램 명령은 telegram/commands/, 공통은 utils/
- config/config.py 수정 금지 · 시크릿 하드코딩 금지
- 변경 파일 최대 max_files개 · tests/ 에 unittest 추가 또는 갱신
- patches: search_replace는 old_string이 파일에 정확히 1번만 나오게
- full_file 은 신규 파일 또는 전면 교체가 필요할 때만

반드시 JSON 하나만 출력."""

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


async def _ask_implement(context: dict, *, timeout: float) -> tuple[dict | None, str]:
    config: dict = {
        "responseMimeType": "application/json",
        "responseSchema": _SCHEMA,
        "temperature": 0.2,
    }
    body = {
        "systemInstruction": {"parts": [{"text": _IMPLEMENT_PROMPT}]},
        "contents": [{"parts": [{"text": json.dumps(context, ensure_ascii=False)}]}],
        "generationConfig": config,
    }
    payload, error = await post_gemini_async(body, log_tag="elevate-implement", timeout=timeout, rounds=1)
    if error:
        return None, error[:200]
    text, error = extract_text(payload or {})
    if error:
        return None, error[:200]
    try:
        return json.loads(text or "{}"), ""
    except json.JSONDecodeError as exc:
        return None, str(exc)


def _run_tests(modules: list[str]) -> tuple[bool, str]:
    if not modules:
        return True, "테스트 생략"
    root = Path(__file__).resolve().parent.parent
    py = sys.executable
    args = [py, "-m", "unittest", *[m if "." in m else f"tests.{m}" for m in modules]]
    try:
        proc = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=180, encoding="utf-8")
    except subprocess.TimeoutExpired:
        return False, "unittest 시간 초과"
    out = (proc.stdout or "") + (proc.stderr or "")
    tail = "\n".join(out.strip().splitlines()[-8:])
    return proc.returncode == 0, tail or f"exit {proc.returncode}"


def _append_history(row: dict) -> None:
    _HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with _HISTORY.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _load_file_snippets(paths: list[str], max_chars: int = 12000) -> dict[str, str]:
    root = Path(__file__).resolve().parent.parent
    out: dict[str, str] = {}
    budget = max_chars
    for rel in paths:
        p = root / rel.replace("\\", "/")
        if not p.is_file() or budget < 500:
            continue
        text = p.read_text(encoding="utf-8")
        if len(text) > budget:
            text = text[: budget - 20] + "\n# ... truncated"
        out[rel] = text
        budget -= len(text)
    return out


def run_implementation(proposal: dict, cfg: dict) -> None:
    from telegram.tel_send import send_message

    set_running(True)
    send_message(f"[고도화 개발 시작] {proposal.get('title', '')} · AI 패치 적용 중…")
    timeout = float(cfg.get("implement_timeout_sec", 180))
    max_files = int(cfg.get("max_files", 3))
    context = {
        "task": proposal,
        "expert_review": proposal.get("expert") or {},
        "max_files": max_files,
        "project_rules": "api/ trading/ telegram/commands/ utils/ tests/",
        "priority": "매매·수익률 엣지 — 전문가 검토(profit_angle)에 부합하는 최소 변경",
    }
    # outline 에서 경로 추출 시도
    import re

    hints = re.findall(r"(?:trading|telegram|utils|api|tests)/[\w./\-]+\.py", proposal.get("outline", ""))
    context["file_snippets"] = _load_file_snippets(hints[:4])
    try:
        data, err = asyncio.run(asyncio.wait_for(_ask_implement(context, timeout=timeout), timeout + 60))
    except asyncio.TimeoutError:
        data, err = None, "구현 AI 시간 초과"
    except Exception as exc:
        data, err = None, str(exc)[:200]
    if not data:
        finish_run(result=f"실패: {err}")
        from utils.settings import get_elevate_cycle

        iv = int(get_elevate_cycle().get("interval_min", 10))
        send_message(f"[고도화 개발 실패] {err}\n> 다음 {iv}분 슬롯에 새 제안을 보냅니다.")
        _append_history({"at": datetime.now().isoformat(), "proposal": proposal, "ok": False, "error": err})
        return

    applied: list[str] = []
    errors: list[str] = []
    patches = (data.get("patches") or [])[:max_files]
    for p in patches:
        if not isinstance(p, dict):
            continue
        path = str(p.get("path") or "").strip()
        kind = str(p.get("kind") or "search_replace").lower()
        if kind == "full_file":
            ok, msg = apply_full_file(path, str(p.get("content") or ""))
        else:
            ok, msg = apply_search_replace(path, str(p.get("old_string") or ""), str(p.get("new_string") or ""))
        if ok:
            applied.append(msg)
        else:
            errors.append(msg)

    if not applied:
        finish_run(result="패치 없음")
        send_message(
            "[고도화 개발 실패] 적용된 파일 없음\n"
            + ("\n".join(f"* {e}" for e in errors[:5]) if errors else "")
            + "\n> Cursor에서 수동 진행하거나 다음 슬롯을 기다려 주세요."
        )
        _append_history({"at": datetime.now().isoformat(), "proposal": proposal, "ok": False, "errors": errors})
        return

    modules = [str(m).strip() for m in (data.get("test_modules") or []) if str(m).strip()]
    ok_test, test_out = _run_tests(modules[:5])

    ch_title = str(data.get("changelog_title") or proposal.get("title", "고도화"))[:80]
    ch_sum = str(data.get("changelog_summary") or proposal.get("summary", ""))[:240]
    details = data.get("changelog_details") or []
    if isinstance(details, list) and ok_test:
        try:
            import os

            detail_args = []
            for d in details[:6]:
                text = str(d).strip()
                if text:
                    detail_args.extend(["--detail", text[:200]])
            if detail_args:
                subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "utils.changelog",
                        "add",
                        "--title",
                        ch_title,
                        "--summary",
                        ch_sum,
                        *detail_args,
                    ],
                    cwd=Path(__file__).resolve().parent.parent,
                    timeout=60,
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                )
        except Exception as exc:
            errors.append(f"changelog: {exc}")

    result = f"파일 {len(applied)}개" + (" · 테스트 OK" if ok_test else " · 테스트 실패")
    finish_run(result=result)
    lines = [
        "[고도화 개발 완료]",
        f"* {proposal.get('title', '')}",
        f"* 적용: {', '.join(applied)}",
        f"* {result}",
    ]
    if errors:
        lines.append("* 일부 패치 실패:")
        lines.extend(f" - {e}" for e in errors[:4])
    if not ok_test:
        lines += ["```", test_out[:1500], "```"]
    iv = int(cfg.get("interval_min", 10))
    lines.append(f"> 다음 {iv}분 정각 슬롯에 새 제안을 보냅니다. (고도화 off 로 끌 수 있음)")
    send_message("\n".join(lines))
    _append_history(
        {
            "at": datetime.now().isoformat(),
            "proposal": proposal,
            "ok": ok_test,
            "applied": applied,
            "errors": errors,
        }
    )


def start_implementation_thread(cfg: dict | None = None) -> bool:
    from utils.settings import get_elevate_cycle

    proposal = get_pending()
    if not proposal:
        return False
    cfg = cfg or get_elevate_cycle()

    import threading

    threading.Thread(
        target=run_implementation,
        args=(proposal, cfg),
        name="elevate-implement",
        daemon=True,
    ).start()
    return True