"""고도화 개발 프롬프트(선정 배경·기대 개선 효과) 중복 감지 레지스트리.

동일·유사 프롬프트가 다시 오면 이전 개발분임을 안내하기 위해 사용한다.
저장: logs/changes/dev_prompts.jsonl

  python -m utils.dev_prompt_registry find --background "..." --effect "..."
  python -m utils.dev_prompt_registry add --background "..." --effect "..." --title "..." [--changelog-id N]
  python -m utils.dev_prompt_registry list [개수]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_PATH = _ROOT / "logs" / "changes" / "dev_prompts.jsonl"
_SIM_THRESHOLD = 0.88  # SequenceMatcher 비율 — 이 이상이면 동일 계열로 본다


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalize(text: str) -> str:
    """비교용 정규화: 공백·구두점 축소."""
    t = str(text or "").strip().lower()
    t = re.sub(r"\s+", "", t)
    t = re.sub(r"[`'\"“”‘’]", "", t)
    return t


def fingerprint(background: str, effect: str) -> str:
    raw = f"{normalize(background)}\n{normalize(effect)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _ensure_parent() -> None:
    _PATH.parent.mkdir(parents=True, exist_ok=True)


def load_entries() -> list[dict]:
    if not _PATH.exists():
        return []
    out: list[dict] = []
    try:
        for line in _PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("fp"):
                out.append(obj)
    except OSError:
        return []
    return out


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def find_matches(
    background: str,
    effect: str,
    *,
    threshold: float = _SIM_THRESHOLD,
) -> list[dict]:
    """지문 일치 또는 배경·효과 유사도 ≥ threshold 인 기존 항목 (최신순)."""
    fp = fingerprint(background, effect)
    nb, ne = normalize(background), normalize(effect)
    hits: list[tuple[float, dict]] = []
    for e in load_entries():
        score = 1.0 if e.get("fp") == fp else 0.0
        if score < 1.0:
            sb = _similarity(nb, normalize(e.get("background", "")))
            se = _similarity(ne, normalize(e.get("effect", "")))
            score = min(sb, se)  # 둘 다 비슷해야 동일 요청으로 본다
        if score >= threshold:
            hits.append((score, {**e, "match_score": round(score, 3)}))
    hits.sort(key=lambda x: (x[0], str(x[1].get("at", ""))), reverse=True)
    return [e for _, e in hits]


def add(
    background: str,
    effect: str,
    *,
    title: str = "",
    changelog_id: int | None = None,
    files: list[str] | None = None,
) -> dict:
    """신규 등록. 동일 지문이 이미 있으면 갱신하지 않고 기존 항목 반환."""
    fp = fingerprint(background, effect)
    existing = [e for e in load_entries() if e.get("fp") == fp]
    if existing:
        return existing[-1]
    entry = {
        "fp": fp,
        "at": _now(),
        "title": str(title or "").strip(),
        "background": str(background or "").strip(),
        "effect": str(effect or "").strip(),
        "changelog_id": changelog_id,
        "files": list(files or []),
    }
    _ensure_parent()
    with _PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def format_match_notice(matches: list[dict]) -> str:
    """에이전트·사용자용 안내 문구."""
    if not matches:
        return ""
    m = matches[0]
    lines = [
        "이전에 동일한(또는 매우 유사한) 고도화 프롬프트로 이미 개발한 내용입니다.",
        f"* 기록: {m.get('at', '-')} · 제목: {m.get('title') or '(제목 없음)'}",
    ]
    if m.get("changelog_id"):
        lines.append(f"* 변경이력: #{m['changelog_id']} (변경이력 show {m['changelog_id']})")
    if m.get("files"):
        lines.append("* 관련 파일: " + ", ".join(m["files"][:8]))
    score = m.get("match_score")
    if score is not None and score < 1.0:
        lines.append(f"* 유사도: {float(score):.0%}")
    lines.append("재구현 전에 위 이력을 확인하거나, 다른 개선 포인트를 지정해 주세요.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="python -m utils.dev_prompt_registry")
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("find", help="선정 배경·기대 효과로 기존 개발분 검색")
    f.add_argument("--background", required=True)
    f.add_argument("--effect", required=True)
    f.add_argument("--threshold", type=float, default=_SIM_THRESHOLD)

    a = sub.add_parser("add", help="개발 완료 프롬프트 등록")
    a.add_argument("--background", required=True)
    a.add_argument("--effect", required=True)
    a.add_argument("--title", default="")
    a.add_argument("--changelog-id", type=int, default=None)
    a.add_argument("--file", action="append", default=[])

    lst = sub.add_parser("list", help="최근 등록 목록")
    lst.add_argument("count", nargs="?", type=int, default=10)

    args = p.parse_args(argv)
    if args.cmd == "find":
        hits = find_matches(args.background, args.effect, threshold=args.threshold)
        if not hits:
            print("NO_MATCH")
            return 1
        print(format_match_notice(hits))
        print("---")
        print(json.dumps(hits[0], ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "add":
        entry = add(
            args.background,
            args.effect,
            title=args.title,
            changelog_id=args.changelog_id,
            files=args.file,
        )
        print(json.dumps(entry, ensure_ascii=False))
        return 0
    if args.cmd == "list":
        for e in load_entries()[-args.count :]:
            print(
                f"{e.get('at', '-')} [{e.get('fp')}] {e.get('title') or '(제목 없음)'}"
                + (f" · #{e['changelog_id']}" if e.get("changelog_id") else "")
            )
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
