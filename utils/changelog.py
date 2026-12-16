"""프로그램 변경 이력 — logs/changes/ (git 없이 소스 변경을 기록·조회).

  changelog.jsonl   : 이력 1건 = {id, at, kind, title, summary, details[], files[{path,status,added,removed}], patch}
  snapshot/         : 마지막으로 기록한 시점의 추적 파일 사본 (다음 변경의 diff 기준)
  manifest.json     : 추적 파일 → sha1 (빠른 변경 감지)
  patches/{id}.patch: 그 변경의 unified diff (상세 확인·텔레그램 파일 전송용)

kind: history(과거 작업 정리) · baseline(기준 스냅샷) · manual(작업 설명 + 그 사이 파일 변경) · auto(설명 없이 감지된 변경)
추적 대상: TRACK_DIRS 의 .py/.md/.mdc + TRACK_FILES. config/config.py(시크릿)·런타임 데이터(config/data/*.json)는 추적하지 않는다.

CLI (프로젝트 루트에서):
  python -m utils.changelog add --title "제목" --summary "요약" [--detail "상세"]...   작업 설명 + 변경 파일 기록
  python -m utils.changelog scan                                                     설명 없이 변경만 감지·기록
  python -m utils.changelog list [개수]  ·  python -m utils.changelog show {id}
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import shutil
import sys
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE_DIR = ROOT / "logs" / "changes"
TRACK_DIRS = ("api", "kis", "trading", "telegram", "utils", "realtime", "overseas", "tests", "scripts", ".cursor/rules")
TRACK_FILES = ("main.py", "command_guide.md", "config/data/settings-default.json", "config/config.example.py", ".gitignore")
TRACK_SUFFIXES = (".py", ".md", ".mdc")

KIND_HISTORY, KIND_BASELINE, KIND_MANUAL, KIND_AUTO = "history", "baseline", "manual", "auto"
KIND_LABELS = {KIND_HISTORY: "과거 작업", KIND_BASELINE: "기준", KIND_MANUAL: "수정", KIND_AUTO: "자동 감지"}
STATUS_LABELS = {"added": "추가", "modified": "수정", "deleted": "삭제"}

_lock = threading.Lock()


@dataclass
class FileChange:
    path: str
    status: str  # added · modified · deleted
    added: int = 0
    removed: int = 0


@dataclass
class Entry:
    id: int
    at: str  # ISO 시각
    kind: str
    title: str
    summary: str = ""
    details: list[str] = field(default_factory=list)
    files: list[FileChange] = field(default_factory=list)
    patch: str = ""  # logs/changes 기준 상대 경로

    @property
    def added(self) -> int:
        return sum(f.added for f in self.files)

    @property
    def removed(self) -> int:
        return sum(f.removed for f in self.files)


# ---------------------------------------------------------------------------
# 경로
# ---------------------------------------------------------------------------


def _paths(base: Path) -> tuple[Path, Path, Path, Path]:
    return base / "changelog.jsonl", base / "snapshot", base / "manifest.json", base / "patches"


def tracked_files(root: Path | None = None) -> list[str]:
    root = root or ROOT
    out: set[str] = set()
    for d in TRACK_DIRS:
        for p in (root / d).rglob("*"):
            if p.is_file() and p.suffix in TRACK_SUFFIXES and "__pycache__" not in p.parts:
                out.add(p.relative_to(root).as_posix())
    out.update(f for f in TRACK_FILES if (root / f).is_file())
    return sorted(out)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _sha1(path: Path) -> str:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# 변경 감지
# ---------------------------------------------------------------------------


def _manifest(base: Path) -> dict[str, str] | None:
    path = _paths(base)[2]
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def scan(root: Path | None = None, base: Path | None = None) -> tuple[list[FileChange], str, dict[str, str]]:
    """(마지막 기록 이후 변경 파일, unified diff 텍스트, 현재 manifest). 기준이 없으면 변경 없음으로 본다."""
    root, base = root or ROOT, base or BASE_DIR
    _, snap, _, _ = _paths(base)
    current = {rel: _sha1(root / rel) for rel in tracked_files(root)}
    prev = _manifest(base)
    if prev is None:
        return [], "", current
    changes: list[FileChange] = []
    diff_parts: list[str] = []
    for rel in sorted(set(prev) | set(current)):
        old_hash, new_hash = prev.get(rel), current.get(rel)
        if old_hash == new_hash:
            continue
        status = "added" if old_hash is None else "deleted" if new_hash is None else "modified"
        old = _read(snap / rel).splitlines(keepends=True) if old_hash else []
        new = _read(root / rel).splitlines(keepends=True) if new_hash else []
        diff = list(difflib.unified_diff(old, new, f"a/{rel}", f"b/{rel}", n=3))
        added = sum(1 for line in diff if line.startswith("+") and not line.startswith("+++"))
        removed = sum(1 for line in diff if line.startswith("-") and not line.startswith("---"))
        changes.append(FileChange(rel, status, added, removed))
        diff_parts.append("".join(line if line.endswith("\n") else line + "\n" for line in diff))
    return changes, "".join(diff_parts), current


def _update_snapshot(root: Path, base: Path, manifest: dict[str, str], changes: list[FileChange] | None) -> None:
    """changes=None 이면 전체 사본(기준 스냅샷), 아니면 바뀐 파일만 반영."""
    _, snap, man_path, _ = _paths(base)
    targets = [FileChange(rel, "added") for rel in manifest] if changes is None else changes
    for c in targets:
        dest = snap / c.path
        if c.status == "deleted":
            dest.unlink(missing_ok=True)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / c.path, dest)
    base.mkdir(parents=True, exist_ok=True)
    tmp = man_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=0), encoding="utf-8")
    tmp.replace(man_path)


# ---------------------------------------------------------------------------
# 기록·조회
# ---------------------------------------------------------------------------


def load_entries(base: Path | None = None) -> list[Entry]:
    log = _paths(base or BASE_DIR)[0]
    if not log.is_file():
        return []
    out = []
    for line in log.read_text(encoding="utf-8").splitlines():
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        raw["files"] = [FileChange(**f) for f in raw.get("files") or []]
        out.append(Entry(**{k: v for k, v in raw.items() if k in Entry.__dataclass_fields__}))
    return out


def get_entry(entry_id: int, base: Path | None = None) -> Entry | None:
    return next((e for e in load_entries(base) if e.id == entry_id), None)


def briefing_entries(*, days: int = 30, max_entries: int = 15, base: Path | None = None) -> list[dict]:
    """데일리 브리핑 LLM 입력용 — 최근 변경 이력 요약(신규→과거 순, 패치 본문 제외)."""
    base = base or BASE_DIR
    if days < 1 or max_entries < 1:
        return []
    since = datetime.now() - timedelta(days=days)
    out: list[dict] = []
    for e in reversed(load_entries(base)):
        try:
            at = datetime.fromisoformat(e.at)
        except ValueError:
            continue
        if at < since:
            continue
        out.append({
            "id": e.id,
            "at": e.at[:16],
            "kind": e.kind,
            "title": e.title,
            "summary": (e.summary or "")[:400],
            "details": list(e.details[:6]),
            "files": [f.path for f in e.files[:20]],
        })
        if len(out) >= max_entries:
            break
    out.reverse()
    return out


def pending_changes_summary(*, root: Path | None = None, base: Path | None = None) -> dict:
    """마지막 changelog 기록 이후 감지된 파일 변경(기록하지 않음) — 브리핑에서 미반영 작업 참고."""
    try:
        changes, _, _ = scan(root=root, base=base or BASE_DIR)
    except OSError:
        changes = []
    if not changes:
        return {"count": 0, "paths": []}
    return {"count": len(changes), "paths": [c.path for c in changes[:30]]}


def _append(entry: Entry, base: Path) -> None:
    log = _paths(base)[0]
    base.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")


def _next_id(base: Path) -> int:
    entries = load_entries(base)
    return (entries[-1].id + 1) if entries else 1


def record(
    title: str = "",
    summary: str = "",
    details: list[str] | None = None,
    kind: str = KIND_AUTO,
    *,
    root: Path | None = None,
    base: Path | None = None,
) -> Entry | None:
    """마지막 기록 이후의 파일 변경을 이력 1건으로 남기고 기준 스냅샷을 갱신한다.
    기준이 없으면 기준 스냅샷(baseline)을 만든다. auto 는 변경이 없으면 기록하지 않는다 (None).
    manual 은 변경 파일이 없어도 작업 설명만으로 기록한다."""
    root, base = root or ROOT, base or BASE_DIR
    with _lock:
        if _manifest(base) is None:
            _, _, current = scan(root, base)
            _update_snapshot(root, base, current, None)
            entry = Entry(_next_id(base), _now(), KIND_BASELINE, f"기준 스냅샷 (추적 파일 {len(current)}개)",
                          "이 시점부터 소스 변경을 자동 감지합니다.")
            _append(entry, base)
            if kind == KIND_AUTO:
                return entry
        changes, diff, current = scan(root, base)
        if not changes and kind == KIND_AUTO:
            return None
        entry_id = _next_id(base)
        patch = ""
        if diff:
            patch_path = _paths(base)[3] / f"{entry_id:04d}.patch"
            patch_path.parent.mkdir(parents=True, exist_ok=True)
            patch_path.write_text(diff, encoding="utf-8")
            patch = patch_path.relative_to(base).as_posix()
        if not title:
            title = "설명 없이 감지된 변경"
        entry = Entry(entry_id, _now(), kind, title, summary, list(details or []), changes, patch)
        _append(entry, base)
        if changes:
            _update_snapshot(root, base, current, changes)
        return entry


def add_history(items: list[dict], base: Path | None = None) -> int:
    """과거 작업 정리(파일 diff 없음) 일괄 기록. items: [{at, title, summary, details}]."""
    base = base or BASE_DIR
    with _lock:
        start = _next_id(base)
        for offset, item in enumerate(items):
            _append(Entry(start + offset, item["at"], KIND_HISTORY, item["title"], item.get("summary", ""),
                          list(item.get("details") or [])), base)
    return len(items)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 표시 (텔레그램·CLI 공용 평문)
# ---------------------------------------------------------------------------


def _when(at: str) -> str:
    try:
        return f"{datetime.fromisoformat(at):%m/%d %H:%M}"
    except ValueError:
        return at[:16]


def _brief_body(e: Entry, max_len: int = 120) -> str:
    """텔레그램 목록용 한 줄 변경 내용 (요약 → 없으면 첫 상세 → 없으면 파일 요약)."""
    body = (e.summary or "").strip()
    if not body and e.details:
        body = str(e.details[0]).strip()
    if not body and e.files:
        parts = [
            f"{f.path} (+{f.added}/-{f.removed})"
            for f in e.files[:3]
        ]
        body = ", ".join(parts)
        if len(e.files) > 3:
            body += f" 외 {len(e.files) - 3}개"
    if not body:
        return ""
    if len(body) > max_len:
        return body[: max_len - 1] + "…"
    return body


def summary_line(e: Entry, *, brief: bool = False, max_summary: int = 120) -> str:
    """'#12 10/20 22:54 [수정] 점수 상·하한 제거 · 파일 9개 (+120/-30)'.

    brief=True 이면 다음 줄에 요약(없으면 첫 상세·파일)을 간략히 붙인다.
    """
    files = f" · 파일 {len(e.files)}개 (+{e.added}/-{e.removed})" if e.files else ""
    head = f"#{e.id} {_when(e.at)} [{KIND_LABELS.get(e.kind, e.kind)}] {e.title}{files}"
    if not brief:
        return head
    body = _brief_body(e, max_summary)
    return f"{head}\n  {body}" if body else head


def _patch_excerpt(e: Entry, base: Path | None = None, max_lines: int = 24) -> list[str]:
    """unified diff 중 실제 +/- 내용 줄만 간략히 (헤더·@@ 제외)."""
    path = patch_path(e, base)
    if path is None:
        return []
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out: list[str] = []
    for line in raw:
        if not line or line.startswith(("+++", "---", "diff ", "index ", "@@")):
            continue
        if line[0] in "+-" and not line.startswith(("+++", "---")):
            out.append(line)
            if len(out) >= max_lines:
                out.append("…")
                break
    return out


_DEF_RE = re.compile(r"^\s*(?:async\s+)?def\s+(\w+)|^\s*class\s+(\w+)")
_SETTING_KEY_RE = re.compile(r'["\']([a-zA-Z_][\w]{2,})["\']\s*:')
# JSON/코드 조각만 있는 줄은 사람이 읽기 어려워 제외
_NOISE_LINE_RE = re.compile(
    r"^[\{\}\[\],]+$|"
    r'^["\']?[a-zA-Z_][\w]*["\']?\s*:\s*[\d.]+,?\s*$|'
    r"^[\d.\-]+,?\s*$|"
    r"^(true|false|null),?\s*$",
    re.I,
)
_AREA_LABELS = {
    "trading": "매매",
    "telegram": "텔레그램",
    "utils": "유틸",
    "api": "키움API",
    "kis": "한투",
    "tests": "테스트",
    "config": "설정",
    "scripts": "스크립트",
    "dashboard": "대시보드",
    "realtime": "실시간",
    "overseas": "해외",
    ".cursor": "규칙",
}


def _norm_notice_bit(text: str) -> str:
    """중복 판별용 정규화 (공백·말줄임 무시)."""
    t = " ".join((text or "").replace("…", "").split()).casefold()
    return t


def _is_dup_notice_bit(candidate: str, seen: list[str], *, title: str = "") -> bool:
    """이미 쓴 줄·제목과 같거나 한쪽이 다른 쪽을 포함하면 중복."""
    c = _norm_notice_bit(candidate)
    if not c or len(c) < 2:
        return True
    title_n = _norm_notice_bit(title)
    if title_n and (c == title_n or c in title_n or title_n in c):
        return True
    for prev in seen:
        p = _norm_notice_bit(prev)
        if not p:
            continue
        if c == p or c in p or p in c:
            return True
    return False


def _file_role_summaries(e: Entry, *, limit: int = 2) -> list[str]:
    """영역별 파일 변경을 한글로 요약 (예: 매매: auto_buy.py 수정)."""
    if not e.files:
        return []
    groups: dict[str, list[str]] = {}
    for f in e.files:
        parts = f.path.replace("\\", "/").split("/")
        root = parts[0] if parts else "기타"
        label = _AREA_LABELS.get(root, root)
        leaf = parts[-1] if parts else f.path
        st = STATUS_LABELS.get(f.status, f.status)
        groups.setdefault(label, []).append(f"{leaf} {st}")
    bits: list[str] = []
    for label, items in groups.items():
        shown = items[:3]
        extra = len(items) - len(shown)
        body = ", ".join(shown) + (f" 외 {extra}개" if extra > 0 else "")
        bits.append(f"{label}: {body}")
        if len(bits) >= limit:
            break
    return bits


def _patch_readable_highlights(e: Entry, base: Path | None = None, *, limit: int = 4) -> list[str]:
    """diff 에서 사람이 읽을 하이라이트만 추출 (설정 키·함수/클래스)."""
    path = patch_path(e, base)
    if path is None:
        return []
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    keys: list[str] = []
    defs: list[str] = []
    for line in raw:
        if not line.startswith("+") or line.startswith("+++"):
            continue
        body = line[1:]
        dm = _DEF_RE.match(body)
        if dm:
            name = dm.group(1) or dm.group(2)
            if name and name not in defs and not name.startswith("_"):
                defs.append(name)
            elif name and name not in defs:
                defs.append(name)
            continue
        for km in _SETTING_KEY_RE.finditer(body):
            key = km.group(1)
            if key in ("type", "default", "required", "items", "properties"):
                continue
            if key not in keys:
                keys.append(key)
    out: list[str] = []
    if keys:
        shown = keys[:5]
        extra = len(keys) - len(shown)
        out.append(
            "설정·키: "
            + ", ".join(shown)
            + (f" 외 {extra}개" if extra > 0 else "")
            + " 추가/변경"
        )
    if defs:
        shown = defs[:4]
        extra = len(defs) - len(shown)
        out.append(
            "코드: "
            + ", ".join(shown)
            + (f" 외 {extra}개" if extra > 0 else "")
            + " 추가"
        )
    return out[:limit]


def _three_line_content_summary(e: Entry, *, base: Path | None = None) -> list[str]:
    """변경 내용만 최대 3줄 — 사람이 읽을 요약 우선 (자동 감지는 raw JSON diff 금지)."""
    bits: list[str] = []
    candidates: list[str] = []
    body = (e.summary or "").strip()
    if body:
        candidates.append(body)
    for d in e.details or []:
        t = str(d).strip()
        if t:
            candidates.append(t)
    # 수동 설명이 부족하면: 영역 파일 요약 + diff 하이라이트 (raw 조각 대신)
    if len(candidates) < 3:
        candidates.extend(_file_role_summaries(e, limit=2))
        candidates.extend(_patch_readable_highlights(e, base=base, limit=3))
    # 최후: 의미 있는 +/- 줄만 (JSON 키:값 단독 줄은 제외)
    if len(candidates) < 3:
        for line in _patch_excerpt(e, base=base, max_lines=40):
            if line == "…":
                continue
            text = line[1:].strip() if line[:1] in "+-" else line.strip()
            if not text or _NOISE_LINE_RE.match(text):
                continue
            if text.startswith(("import ", "from ", "#", "//", '"""', "'''")):
                continue
            candidates.append(text)
            if len(candidates) >= 8:
                break
    for raw in candidates:
        if _is_dup_notice_bit(raw, bits, title=e.title or ""):
            continue
        bits.append(raw)
        if len(bits) >= 3:
            break
    if not bits and e.files:
        paths = [f.path for f in e.files[:3]]
        joined = ", ".join(paths) + (f" 외 {len(e.files) - 3}개" if len(e.files) > 3 else "")
        bits = [f"파일 {len(e.files)}개: {joined}"]
    if not bits:
        return []
    out: list[str] = []
    for b in bits[:3]:
        if len(b) > 120:
            b = b[:119] + "…"
        out.append(f" - {b}")
    return out


def detect_notice_text(
    e: Entry,
    *,
    base: Path | None = None,
    max_files: int = 2,
    max_diff_lines: int = 3,
) -> str:
    """재기동·scan 자동 감지 텔레그램용: 제목 + 변경 내용 최대 3줄(중복 제외).

    max_files / max_diff_lines 는 하위 호환용(호출부)이며, 실제 표시는 내용 3줄로 고정한다.
    """
    del max_files, max_diff_lines
    lines = [summary_line(e)]
    lines += _three_line_content_summary(e, base=base)
    lines.append(f"> 상세: 변경이력 {e.id}")
    text = "\n".join(lines)
    if len(text) > 3500:
        text = text[:3500] + "\n...(생략)"
    return text


def detail_lines(e: Entry, max_files: int = 40) -> list[str]:
    lines = [f"[변경 이력 #{e.id}] {e.title}", f"* 일시: {_when(e.at)} · 구분: {KIND_LABELS.get(e.kind, e.kind)}"]
    if e.summary:
        lines.append(f"* 요약: {e.summary}")
    if e.details:
        lines.append("* 상세")
        lines += [f" - {d}" for d in e.details]
    if e.files:
        lines.append(f"* 변경 파일 {len(e.files)}개 (+{e.added}/-{e.removed}줄)")
        for f in e.files[:max_files]:
            lines.append(f" - [{STATUS_LABELS.get(f.status, f.status)}] {f.path} (+{f.added}/-{f.removed})")
        if len(e.files) > max_files:
            lines.append(f" - … 외 {len(e.files) - max_files}개")
    if e.patch:
        lines.append(f"> 코드 diff: 변경이력 diff {e.id} (logs/changes/{e.patch})")
    return lines


def patch_path(e: Entry, base: Path | None = None) -> Path | None:
    if not e.patch:
        return None
    path = (base or BASE_DIR) / e.patch
    return path if path.is_file() else None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m utils.changelog", description="프로그램 변경 이력")
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add", help="작업 설명 + 그 사이 변경 파일 기록")
    add.add_argument("--title", required=True)
    add.add_argument("--summary", default="")
    add.add_argument("--detail", action="append", default=[])
    sub.add_parser("scan", help="설명 없이 변경만 감지·기록")
    lst = sub.add_parser("list", help="최근 이력")
    lst.add_argument("count", nargs="?", type=int, default=15)
    show = sub.add_parser("show", help="이력 상세")
    show.add_argument("id", type=int)
    args = parser.parse_args(argv)

    if args.cmd == "add":
        entry = record(args.title, args.summary, args.detail, KIND_MANUAL)
        print(summary_line(entry))
    elif args.cmd == "scan":
        entry = record()
        print(summary_line(entry) if entry else "변경 없음")
    elif args.cmd == "list":
        for e in reversed(load_entries()[-args.count:]):
            print(summary_line(e))
    elif args.cmd == "show":
        entry = get_entry(args.id)
        print("\n".join(detail_lines(entry)) if entry else f"#{args.id} 이력이 없습니다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
