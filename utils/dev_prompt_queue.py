"""dev_prompts/ 고도화 md 대기열 — 날짜순 순차 처리용.

지금 이후 신규 .md 만 pending. 기존 파일은 baseline 으로 제외.

  python -m utils.dev_prompt_queue status
  python -m utils.dev_prompt_queue pending
  python -m utils.dev_prompt_queue next
  python -m utils.dev_prompt_queue done --file NAME.md [--changelog-id N]
  python -m utils.dev_prompt_queue skip --file NAME.md [--reason ...]
  python -m utils.dev_prompt_queue baseline   # 현재 폴더 전체를 기준선(대기 제외)
  python -m utils.dev_prompt_queue session-context  # Cursor sessionStart 주입용 텍스트
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_DIR = _ROOT / "dev_prompts"
_STATE = _ROOT / "logs" / "changes" / "dev_prompt_queue.json"

# 파일명 선두 YYYYMMDD 또는 YYYYMMDD_HHMM
_DATE_RE = re.compile(r"^(\d{8})(?:_(\d{4}))?")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _ensure() -> None:
    _STATE.parent.mkdir(parents=True, exist_ok=True)
    _DIR.mkdir(parents=True, exist_ok=True)


def _load() -> dict:
    _ensure()
    if not _STATE.exists():
        return {"baseline_at": None, "items": {}}
    try:
        return json.loads(_STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"baseline_at": None, "items": {}}


def _save(state: dict) -> None:
    _ensure()
    _STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def list_md_files() -> list[Path]:
    if not _DIR.is_dir():
        return []
    return sorted(
        (p for p in _DIR.iterdir() if p.is_file() and p.suffix.lower() == ".md"),
        key=_sort_key,
    )


def _sort_key(path: Path) -> tuple:
    m = _DATE_RE.match(path.name)
    if m:
        day = m.group(1)
        hm = m.group(2) or "0000"
        return (day, hm, path.name)
    try:
        ts = path.stat().st_mtime
    except OSError:
        ts = 0.0
    return ("99999999", "9999", f"{ts:020.0f}_{path.name}")


def sync_discover(state: dict | None = None) -> dict:
    """폴더의 새 .md 를 pending 으로 등록. baseline 이전 파일은 건드리지 않음."""
    state = state or _load()
    items: dict = state.setdefault("items", {})
    baseline_done = bool(state.get("baseline_at"))
    for path in list_md_files():
        name = path.name
        if name in items:
            continue
        if not baseline_done:
            items[name] = {
                "status": "discovered",
                "path": str(path.relative_to(_ROOT)).replace("\\", "/"),
                "seen_at": _now(),
            }
        else:
            items[name] = {
                "status": "pending",
                "path": str(path.relative_to(_ROOT)).replace("\\", "/"),
                "seen_at": _now(),
            }
    existing = {p.name for p in list_md_files()}
    for name, meta in list(items.items()):
        if name not in existing and meta.get("status") in ("pending", "discovered"):
            meta["status"] = "missing"
            meta["missing_at"] = _now()
    _save(state)
    return state


def baseline() -> dict:
    """현재 존재하는 모든 .md 를 baseline(대기 제외)으로 고정. 이후 신규만 pending."""
    state = _load()
    items: dict = state.setdefault("items", {})
    for path in list_md_files():
        name = path.name
        items[name] = {
            "status": "baseline",
            "path": str(path.relative_to(_ROOT)).replace("\\", "/"),
            "seen_at": items.get(name, {}).get("seen_at") or _now(),
            "baseline_at": _now(),
        }
    state["baseline_at"] = _now()
    _save(state)
    return state


def pending_files() -> list[dict]:
    state = sync_discover()
    out = []
    for path in list_md_files():
        meta = state["items"].get(path.name) or {}
        if meta.get("status") == "pending":
            out.append(
                {
                    "file": path.name,
                    "path": str(path.relative_to(_ROOT)).replace("\\", "/"),
                    "abs": str(path),
                    "seen_at": meta.get("seen_at"),
                }
            )
    return out


def next_pending() -> dict | None:
    items = pending_files()
    return items[0] if items else None


def mark(name: str, status: str, **extra) -> dict:
    state = sync_discover()
    items = state.setdefault("items", {})
    rel = f"dev_prompts/{name}" if not name.startswith("dev_prompts/") else name
    base = Path(name).name
    cur = items.get(base) or {"path": rel, "seen_at": _now()}
    cur["status"] = status
    cur.update(extra)
    cur[f"{status}_at"] = _now()
    items[base] = cur
    _save(state)
    return cur


def status_text() -> str:
    state = sync_discover()
    pending = pending_files()
    counts: dict[str, int] = {}
    for meta in state.get("items", {}).values():
        st = str(meta.get("status") or "?")
        counts[st] = counts.get(st, 0) + 1
    lines = [
        f"[dev_prompt_queue] baseline={state.get('baseline_at') or '(미설정)'}",
        f"* 집계: {', '.join(f'{k}={v}' for k, v in sorted(counts.items())) or '(없음)'}",
        f"* 대기: {len(pending)}건",
    ]
    for i, p in enumerate(pending[:20], 1):
        lines.append(f"  {i}. {p['file']}")
    if len(pending) > 20:
        lines.append(f"  … 외 {len(pending) - 20}건")
    return "\n".join(lines)


def session_context() -> str:
    """Cursor sessionStart additional_context."""
    state = _load()
    if not state.get("baseline_at"):
        return (
            "[dev_prompt_queue] 기준선(baseline) 미설정. "
            "기존 파일 재실행을 막으려면 `python -m utils.dev_prompt_queue baseline` 을 먼저 실행하세요."
        )
    pending = pending_files()
    if not pending:
        return "[dev_prompt_queue] 대기 중인 신규 고도화 md 없음."
    lines = [
        "[dev_prompt_queue] 신규 고도화 프롬프트 대기열이 있습니다. "
        "에이전트 모드에서는 사용자가 명시적으로 미루지 않는 한 "
        "아래 파일을 날짜(파일명) 오름차순으로 하나씩 순차 구현하세요.",
        f"* 대기 {len(pending)}건 (오래된 것부터 1건씩 완료 후 다음)",
    ]
    for i, p in enumerate(pending, 1):
        lines.append(f"  {i}. `{p['path']}`")
    lines += [
        "처리 절차:",
        "1) 맨 앞 파일 전체를 Read 로 읽고 지시대로 구현",
        "2) `.cursor/rules/dev-prompt-dedupe.mdc` 중복 검사 → 구현 → 테스트 → changelog → registry",
        "3) `python -m utils.dev_prompt_queue done --file <파일명>` 으로 완료 표시",
        "4) 대기열이 남으면 바로 다음 파일로 계속",
        "5) .gdoc 는 무시(.md 만)",
        "6) 완료 PR 은 `.cursor/rules/auto-merge-after-dev.mdc` 에 따라 main 즉시 머지",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="python -m utils.dev_prompt_queue")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="대기열 요약")
    sub.add_parser("pending", help="pending 목록 JSON")
    sub.add_parser("next", help="다음 처리할 파일 JSON")
    sub.add_parser("baseline", help="현재 md 전부 기준선으로 고정")
    sub.add_parser("session-context", help="sessionStart 주입 텍스트")
    sub.add_parser("sync", help="폴더 스캔만")

    done = sub.add_parser("done", help="처리 완료 표시")
    done.add_argument("--file", required=True)
    done.add_argument("--changelog-id", type=int, default=None)

    skip = sub.add_parser("skip", help="스킵 표시")
    skip.add_argument("--file", required=True)
    skip.add_argument("--reason", default="")

    args = p.parse_args(argv)
    if args.cmd == "status":
        print(status_text())
        return 0
    if args.cmd == "pending":
        print(json.dumps(pending_files(), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "next":
        nxt = next_pending()
        print(json.dumps(nxt or {}, ensure_ascii=False, indent=2))
        return 0 if nxt else 1
    if args.cmd == "baseline":
        st = baseline()
        n = sum(1 for m in st["items"].values() if m.get("status") == "baseline")
        print(f"baseline OK — {n} files locked at {st['baseline_at']}")
        return 0
    if args.cmd == "session-context":
        print(session_context())
        return 0
    if args.cmd == "sync":
        sync_discover()
        print(status_text())
        return 0
    if args.cmd == "done":
        extra = {}
        if args.changelog_id is not None:
            extra["changelog_id"] = args.changelog_id
        print(json.dumps(mark(args.file, "done", **extra), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "skip":
        print(json.dumps(mark(args.file, "skipped", reason=args.reason), ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
