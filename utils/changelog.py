"""프로그램 변경 이력 — logs/changes/ (로컬) + config/data/change_notices.jsonl (git 동기).

  changelog.jsonl   : 로컬 이력 1건 = {id, at, kind, title, summary, details[], files[], patch, pr?}
  snapshot/         : 마지막으로 기록한 시점의 추적 파일 사본 (다음 변경의 diff 기준)
  manifest.json     : 추적 파일 → sha1 (빠른 변경 감지)
  patches/{id}.patch: 그 변경의 unified diff (상세 확인·텔레그램 파일 전송용)
  change_notices.jsonl (git): 개발 요건 요약·PR 번호 — 배포 머신 재기동 알림이 파일 목록 대신 이 내용을 씀

kind: history(과거 작업 정리) · baseline(기준 스냅샷) · manual(작업 설명 + 그 사이 파일 변경) · auto(설명 없이 감지된 변경)
추적 대상: TRACK_DIRS 의 .py/.md/.mdc + TRACK_FILES. config/config.py(시크릿)·런타임 데이터(config/data/*.json)는 추적하지 않는다.

CLI (프로젝트 루트에서):
  python -m utils.changelog add --title "제목" --summary "요약" [--detail "상세"]... [--pr N]
  python -m utils.changelog set-pr --pr N [--notice-id ID]   최근(또는 지정) 동기 알림에 PR 번호 연결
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
NOTICES_REL = "config/data/change_notices.jsonl"
TRACK_DIRS = (
    "api",
    "kis",
    "trading",
    "telegram",
    "utils",
    "realtime",
    "overseas",
    "tests",
    "scripts",
    ".cursor/rules",
    "web",
    "supabase",
    "docs",
    "dashboard",
)
TRACK_FILES = (
    "main.py",
    "command_guide.md",
    "config/data/settings-default.json",
    "config/config.example.py",
    ".gitignore",
    "project_structure_guide.md",
)
TRACK_SUFFIXES = (".py", ".md", ".mdc", ".sql", ".ts", ".tsx", ".css", ".mjs", ".json")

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
    pr: int | None = None  # GitHub PR 번호 (있으면 알림·목록에 PR #N 우선 표시)
    notice_id: str = ""  # 동기화된 change_notice id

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


def notices_path(root: Path | None = None) -> Path:
    """git 추적 요건 알림 파일 (배포 머신이 pull 후 재기동 때 사용)."""
    return (root or ROOT) / NOTICES_REL


def _applied_path(base: Path) -> Path:
    return base / "applied_notices.json"


def _announced_path(base: Path) -> Path:
    return base / "announced_notices.json"


def load_change_notices(root: Path | None = None) -> list[dict]:
    path = notices_path(root)
    if not path.is_file():
        return []
    out: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        if isinstance(raw, dict) and raw.get("id"):
            out.append(raw)
    return out


def _load_applied_notice_ids(base: Path) -> set[str]:
    path = _applied_path(base)
    if not path.is_file():
        return set()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if isinstance(raw, list):
        return {str(x) for x in raw}
    if isinstance(raw, dict):
        return {str(x) for x in (raw.get("ids") or [])}
    return set()


def _load_announced_notice_ids(base: Path) -> set[str] | None:
    path = _announced_path(base)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if isinstance(raw, list):
        return {str(x) for x in raw}
    if isinstance(raw, dict):
        return {str(x) for x in (raw.get("ids") or [])}
    return set()


def _save_announced_notice_ids(ids: set[str], base: Path) -> None:
    base.mkdir(parents=True, exist_ok=True)
    path = _announced_path(base)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"ids": sorted(ids)}, ensure_ascii=False, indent=0), encoding="utf-8")
    tmp.replace(path)


def _mark_notice_applied(notice_id: str, base: Path) -> None:
    if not notice_id:
        return
    base.mkdir(parents=True, exist_ok=True)
    ids = _load_applied_notice_ids(base)
    ids.add(notice_id)
    path = _applied_path(base)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"ids": sorted(ids)}, ensure_ascii=False, indent=0), encoding="utf-8")
    tmp.replace(path)


def publish_change_notice(
    *,
    title: str,
    summary: str = "",
    details: list[str] | None = None,
    files: list[str] | None = None,
    pr: int | None = None,
    notice_id: str | None = None,
    root: Path | None = None,
) -> dict:
    """개발 요건 요약을 git 추적 파일에 추가 (재기동 알림·PR 번호 동기화용)."""
    root = root or ROOT
    path = notices_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    nid = notice_id or f"n{_now().replace(':', '').replace('-', '')}_{hashlib.sha1((title + str(files)).encode()).hexdigest()[:8]}"
    notice = {
        "id": nid,
        "at": _now(),
        "title": title,
        "summary": summary or "",
        "details": list(details or []),
        "files": list(files or []),
        "pr": int(pr) if pr else None,
    }
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(notice, ensure_ascii=False) + "\n")
    return notice


def set_notice_pr(pr: int, notice_id: str | None = None, *, root: Path | None = None, base: Path | None = None) -> dict | None:
    """동기 알림에 GitHub PR 번호를 붙인다. notice_id 없으면 가장 건."""
    root = root or ROOT
    path = notices_path(root)
    notices = load_change_notices(root)
    if not notices:
        return None
    target_id = notice_id or str(notices[-1]["id"])
    updated: dict | None = None
    lines: list[str] = []
    for n in notices:
        if str(n.get("id")) == str(target_id):
            n = dict(n)
            n["pr"] = int(pr)
            updated = n
        lines.append(json.dumps(n, ensure_ascii=False))
    if updated is None:
        return None
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(path)
    _stamp_local_entries_with_notice_pr(target_id, int(pr), base=base)
    return updated


def _stamp_local_entries_with_notice_pr(notice_id: str, pr: int, base: Path | None = None) -> None:
    """set-pr 이후 같은 notice_id 로컬 이력에도 PR 번호를 남긴다."""
    base = base or BASE_DIR
    if not notice_id:
        return
    with _lock:
        entries = load_entries(base)
        changed = False
        for entry in entries:
            if str(entry.notice_id or "") == str(notice_id) and entry.pr != pr:
                entry.pr = int(pr)
                changed = True
        if changed:
            _rewrite_entries(entries, base)


def git_changed_tracked_files(root: Path | None = None) -> list[str]:
    """작업트리·스테이징·origin/main 대비 바뀐 추적 파일. git 이 없으면 빈 목록."""
    import subprocess

    root = root or ROOT
    tracked = set(tracked_files(root))
    names: set[str] = set()
    commands = (
        ["git", "diff", "--name-only", "HEAD"],
        ["git", "diff", "--name-only", "--cached"],
        ["git", "diff", "--name-only", "origin/main"],
        ["git", "ls-files", "--others", "--exclude-standard"],
    )
    for cmd in commands:
        try:
            proc = subprocess.run(
                cmd,
                cwd=root,
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode != 0:
            continue
        for line in (proc.stdout or "").splitlines():
            rel = line.strip().replace("\\", "/")
            if rel in tracked:
                names.add(rel)
    return sorted(names)


def _clock_skew_seconds(left: datetime, right: datetime) -> float:
    """UTC 기록과 KST 기록처럼 시간대만 다른 시각도 가깝게 본다."""
    raw = abs((left - right).total_seconds())
    skewed = abs((left - right).total_seconds() - 9 * 3600)
    skewed_back = abs((left - right).total_seconds() + 9 * 3600)
    return min(raw, skewed, skewed_back)


def _notice_recent(notice: dict, *, now: datetime | None = None, hours: int = 48) -> bool:
    notice_at = _parse_at(notice.get("at") or "")
    if notice_at is None:
        return True
    return _clock_skew_seconds(now or datetime.now(), notice_at) <= hours * 3600


def matching_change_notices(
    changes: list[FileChange],
    *,
    root: Path | None = None,
    base: Path | None = None,
) -> list[dict]:
    """미적용 동기 알림 중 변경 파일과 겹치는 건을 오래된 순으로 반환."""
    if not changes:
        return []
    root, base = root or ROOT, base or BASE_DIR
    applied = _load_applied_notice_ids(base)
    change_paths = {c.path for c in changes}
    hits: list[dict] = []
    empty_pr_notices: list[dict] = []
    for notice in load_change_notices(root):
        nid = str(notice.get("id") or "")
        if not nid or nid in applied:
            continue
        if not _notice_recent(notice, hours=7 * 24):
            continue
        nfiles = {str(p) for p in (notice.get("files") or []) if p}
        if not nfiles:
            if notice.get("pr"):
                empty_pr_notices.append(notice)
            continue
        if nfiles & change_paths:
            hits.append(notice)
    if hits:
        return hits
    return empty_pr_notices[-1:] if empty_pr_notices else []


def _used_prs(base: Path | None = None) -> set[int]:
    return {int(e.pr) for e in load_entries(base) if e.pr}


def unused_pr_notices(*, root: Path | None = None, base: Path | None = None, hours: int = 7 * 24) -> list[dict]:
    """아직 로컬 이력에 붙지 않은 PR 알림. 적용 표시가 있어도 번호가 비어 있으면 다시 쓴다."""
    root, base = root or ROOT, base or BASE_DIR
    used = _used_prs(base)
    out: list[dict] = []
    for notice in load_change_notices(root):
        pr = notice.get("pr")
        if not pr or not _notice_recent(notice, hours=hours):
            continue
        try:
            pr_n = int(pr)
        except (TypeError, ValueError):
            continue
        if pr_n not in used:
            out.append(notice)
    return out


def match_change_notice(
    changes: list[FileChange],
    *,
    root: Path | None = None,
    base: Path | None = None,
) -> dict | None:
    """미적용 동기 알림 중 변경 파일과 겹치는 가장 최근 건을 고른다.

    여러 PR 이 한 번의 재기동에 묶이면 최신 PR 번호를 쓴다.
    파일 목록이 비어 있으면 PR 번호가 있는 가장 최근 빈 알림으로 폴백한다.
    """
    hits = matching_change_notices(changes, root=root, base=base)
    if hits:
        return hits[-1]
    # 배포 직후 파일 목록이 어긋나거나 적용 표시만 남은 경우에도, 아직 안 붙은 최근 PR 을 쓴다
    root, base = root or ROOT, base or BASE_DIR
    unused = unused_pr_notices(root=root, base=base, hours=7 * 24)
    if changes and unused:
        change_paths = {c.path for c in changes}
        overlapped = [
            n for n in unused
            if {str(p) for p in (n.get("files") or []) if p} & change_paths
        ]
        return (overlapped or unused)[-1]
    return None


_SKIP_DIR_PARTS = {
    "__pycache__",
    "node_modules",
    ".next",
    ".venv",
    "venv",
    ".git",
    ".vercel",
}


def tracked_files(root: Path | None = None) -> list[str]:
    root = root or ROOT
    out: set[str] = set()
    for d in TRACK_DIRS:
        for p in (root / d).rglob("*"):
            if not p.is_file() or p.suffix not in TRACK_SUFFIXES:
                continue
            if any(part in _SKIP_DIR_PARTS for part in p.parts):
                continue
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
        if raw.get("pr") in ("", 0, "0"):
            raw["pr"] = None
        elif raw.get("pr") is not None:
            try:
                raw["pr"] = int(raw["pr"])
            except (TypeError, ValueError):
                raw["pr"] = None
        raw.setdefault("notice_id", "")
        out.append(Entry(**{k: v for k, v in raw.items() if k in Entry.__dataclass_fields__}))
    return out


def get_entry(entry_id: int, base: Path | None = None) -> Entry | None:
    return next((e for e in load_entries(base) if e.id == entry_id), None)


def find_entry_by_user_number(number: int, base: Path | None = None, root: Path | None = None) -> Entry | None:
    """텔레그램 조회 번호: GitHub PR 번호를 우선하고, 없으면 로컬 이력 번호."""
    attach_missing_prs_from_notices(root=root, base=base)
    entries = load_entries(base)
    by_pr = [e for e in entries if e.pr == number]
    if by_pr:
        return by_pr[-1]
    return next((e for e in entries if e.id == number), None)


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


def _rewrite_entries(entries: list[Entry], base: Path) -> None:
    log = _paths(base)[0]
    base.mkdir(parents=True, exist_ok=True)
    tmp = log.with_suffix(".tmp")
    tmp.write_text(
        "".join(json.dumps(asdict(entry), ensure_ascii=False) + "\n" for entry in entries),
        encoding="utf-8",
    )
    tmp.replace(log)


def _parse_at(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _notice_near_entry(notice: dict, entry: Entry, hours: int = 7 * 24) -> bool:
    notice_at, entry_at = _parse_at(notice.get("at") or ""), _parse_at(entry.at)
    if notice_at is None or entry_at is None:
        return False
    return _clock_skew_seconds(entry_at, notice_at) <= hours * 3600


def _notice_overlaps_entry(notice: dict, entry: Entry) -> bool:
    nfiles = {str(p) for p in (notice.get("files") or []) if p}
    if not nfiles or not entry.files:
        return False
    paths = {f.path for f in entry.files}
    return bool(nfiles & paths)


def _apply_notice_to_entry(entry: Entry, notice: dict) -> None:
    if notice.get("pr"):
        entry.pr = int(notice["pr"])
    entry.notice_id = str(notice.get("id") or entry.notice_id or "")
    generic = {
        "",
        "설명 없이 감지된 변경",
        "자동 감지 (프로그램 시작 시)",
        "수동 감지 (변경이력 scan)",
    }
    if entry.kind == KIND_AUTO or entry.title in generic:
        if notice.get("title"):
            entry.title = str(notice["title"])
        if notice.get("summary"):
            entry.summary = str(notice["summary"])
        if notice.get("details"):
            entry.details = list(notice["details"])
        entry.kind = KIND_MANUAL


def _pending_change_paths(root: Path, base: Path) -> set[str]:
    try:
        changes, _, _ = scan(root=root, base=base)
    except OSError:
        return set()
    return {c.path for c in changes}


def attach_missing_prs_from_notices(*, root: Path | None = None, base: Path | None = None) -> int:
    """로컬 이력에 PR이 없으면 동기 알림 파일 겹침으로 GitHub PR 번호를 붙인다."""
    root, base = root or ROOT, base or BASE_DIR
    pending_paths = _pending_change_paths(root, base)
    with _lock:
        entries = load_entries(base)
        if not entries:
            return 0
        used_prs = {int(e.pr) for e in entries if e.pr}
        used_notice_ids = {str(e.notice_id) for e in entries if e.notice_id}
        attached = 0
        notices = load_change_notices(root)
        notices_by_id = {str(n.get("id") or ""): n for n in notices if n.get("id")}
        applied = _load_applied_notice_ids(base)
        # 이미 notice_id 가 있으면 파일 겹침 없이 PR 만 채운다
        for entry in entries:
            nid = str(entry.notice_id or "")
            notice = notices_by_id.get(nid)
            if not notice or not notice.get("pr"):
                continue
            pr_n = int(notice["pr"])
            if entry.pr != pr_n:
                entry.pr = pr_n
                used_prs.add(pr_n)
                used_notice_ids.add(nid)
                attached += 1
        applied_times = [
            _parse_at(n.get("at") or "")
            for n in notices
            if str(n.get("id") or "") in applied
        ]
        applied_times = [t for t in applied_times if t is not None]
        cutoff = max(applied_times) if applied_times else None
        unapplied_pr = [
            n for n in notices
            if str(n.get("id") or "") not in applied and n.get("pr")
        ]
        if cutoff is not None:
            candidates = [
                n for n in unapplied_pr
                if (_parse_at(n.get("at") or "") or cutoff) >= cutoff
            ]
        else:
            candidates = unapplied_pr[-1:]
        # 적용 표시만 되고 PR 이 안 붙은 알림도 다시 후보에 넣는다
        unused = []
        for notice in notices:
            try:
                pr_n = int(notice.get("pr"))
            except (TypeError, ValueError):
                continue
            if pr_n not in used_prs:
                unused.append(notice)
        recent_notices = list(reversed(candidates or unused[-1:] or unapplied_pr[-1:]))
        for notice in reversed(unused):
            if notice not in recent_notices:
                recent_notices.append(notice)
        for entry in reversed(entries):
            if entry.pr:
                continue
            matched = None
            for notice in recent_notices:
                nid = str(notice.get("id") or "")
                pr = notice.get("pr")
                if not nid or nid in used_notice_ids or not pr:
                    continue
                try:
                    pr_n = int(pr)
                except (TypeError, ValueError):
                    continue
                if pr_n in used_prs:
                    continue
                # 아직 기록하지 않은 배포 파일과 겹치면, 이전 자동 감지에 붙이지 않는다
                nfiles = {str(p) for p in (notice.get("files") or []) if p}
                if pending_paths and (not nfiles or nfiles & pending_paths):
                    continue
                if not _notice_near_entry(notice, entry, hours=48):
                    continue
                generic_auto = entry.kind == KIND_AUTO or entry.title in {
                    "설명 없이 감지된 변경",
                    "자동 감지 (프로그램 시작 시)",
                    "수동 감지 (변경이력 scan)",
                }
                if entry.files and _notice_overlaps_entry(notice, entry):
                    matched = notice
                    break
                if generic_auto and _notice_recent(notice, hours=7 * 24):
                    matched = notice
                    break
            if matched is None:
                continue
            _apply_notice_to_entry(entry, matched)
            used_prs.add(int(entry.pr))
            used_notice_ids.add(str(entry.notice_id))
            if entry.notice_id:
                _mark_notice_applied(entry.notice_id, base)
            attached += 1
        if attached:
            _rewrite_entries(entries, base)
        return attached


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
    pr: int | None = None,
    publish_notice: bool | None = None,
) -> Entry | None:
    """마지막 기록 이후의 파일 변경을 이력 1건으로 남기고 기준 스냅샷을 갱신한다.
    기준이 없으면 기준 스냅샷(baseline)을 만든다. auto 는 변경이 없으면 기록하지 않는다 (None).
    manual 은 변경 파일이 없어도 작업 설명만으로 기록한다.
    auto 이고 git 동기 알림(change_notices)과 파일이 겹치면 그 요건 제목·요약·PR 을 채운다.
    manual 이면 같은 요건을 change_notices.jsonl 에 남겨 배포 머신이 읽게 한다."""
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

        notice_id = ""
        matched: dict | None = None
        matched_all: list[dict] = []
        if kind == KIND_AUTO and changes:
            matched = match_change_notice(changes, root=root, base=base)
            matched_all = matching_change_notices(changes, root=root, base=base)
            if matched:
                title = str(matched.get("title") or title or "배포된 개발 변경")
                summary = str(matched.get("summary") or summary or "")
                details = list(matched.get("details") or details or [])
                if matched.get("pr"):
                    pr = int(matched["pr"])
                notice_id = str(matched.get("id") or "")
                kind = KIND_MANUAL

        entry_id = _next_id(base)
        patch = ""
        if diff:
            patch_path = _paths(base)[3] / f"{entry_id:04d}.patch"
            patch_path.parent.mkdir(parents=True, exist_ok=True)
            patch_path.write_text(diff, encoding="utf-8")
            patch = patch_path.relative_to(base).as_posix()
        if not title:
            title = "설명 없이 감지된 변경"
        do_publish = publish_notice if publish_notice is not None else (kind == KIND_MANUAL and not matched)
        if do_publish and (summary or details or changes):
            notice_files = [f.path for f in changes] or git_changed_tracked_files(root)
            published = publish_change_notice(
                title=title,
                summary=summary or "",
                details=list(details or []),
                files=notice_files,
                pr=int(pr) if pr else None,
                root=root,
            )
            notice_id = str(published.get("id") or notice_id)
        entry = Entry(
            entry_id,
            _now(),
            kind,
            title,
            summary,
            list(details or []),
            changes,
            patch,
            pr=int(pr) if pr else None,
            notice_id=notice_id,
        )
        _append(entry, base)
        if changes:
            _update_snapshot(root, base, current, changes)
        if matched and notice_id:
            _mark_notice_applied(notice_id, base)
            for extra in matched_all:
                extra_id = str(extra.get("id") or "")
                if extra_id and extra_id != notice_id:
                    _mark_notice_applied(extra_id, base)
    attach_missing_prs_from_notices(root=root, base=base)
    if entry.pr is None:
        refreshed = get_entry(entry.id, base)
        if refreshed is not None:
            return refreshed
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
    """텔레그램 목록용 한 줄 변경 내용 (요약 → 없으면 첫 상세). 파일 경로는 쓰지 않는다."""
    body = (e.summary or "").strip()
    if not body and e.details:
        body = str(e.details[0]).strip()
    if not body:
        return ""
    if len(body) > max_len:
        return body[: max_len - 1] + "…"
    return body


def summary_line(
    e: Entry,
    *,
    brief: bool = False,
    max_summary: int = 120,
    for_notice: bool = False,
) -> str:
    """목록: '#12 … [수정] 제목' 또는 PR 있으면 'PR #33 … [수정] 제목'.
    for_notice=True 이면 파일 개수 생략(텔레그램 알림용).
    brief=True 이면 다음 줄에 요약(없으면 첫 상세)을 간략히 붙인다.
    """
    label = KIND_LABELS.get(e.kind, e.kind)
    if e.pr:
        head = f"#{e.pr} {_when(e.at)} [{label}] {e.title}"
    else:
        head = f"#{e.id} {_when(e.at)} [{label}] {e.title}"
    if e.files and not for_notice:
        head += f" · 파일 {len(e.files)}개 (+{e.added}/-{e.removed})"
    if not brief:
        return head
    body = _brief_body(e, max_summary)
    # 알림·목록 brief 에서는 파일 경로 나열 대신 요건 요약만
    if for_notice and body and ("/" in body and ".py" in body):
        body = (e.summary or (e.details[0] if e.details else "") or "").strip()
        if len(body) > max_summary:
            body = body[: max_summary - 1] + "…"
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
    """개발 요건 내용만 최대 3줄 — 파일 경로·raw JSON diff 금지."""
    bits: list[str] = []
    candidates: list[str] = []
    body = (e.summary or "").strip()
    if body:
        candidates.append(body)
    for d in e.details or []:
        t = str(d).strip()
        if t:
            candidates.append(t)
    # 대시보드 고도화 이력과 같이 요건 문장만 보여 주고, 함수명·설정 키는 넣지 않는다
    del base
    for raw in candidates:
        if _is_dup_notice_bit(raw, bits, title=e.title or ""):
            continue
        # 경로처럼 보이는 줄은 알림에서 제외
        if re.search(r"[\w.-]+\.py\b", raw) and ("/" in raw or raw.count(".py") == 1 and ":" in raw):
            if raw.startswith(("매매:", "텔레그램:", "유틸:", "설정:", "테스트:", "규칙:")):
                continue
        bits.append(raw)
        if len(bits) >= 3:
            break
    if not bits:
        bits = ["개발 요건 요약이 없습니다."]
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
    """재기동·scan 텔레그램용: PR·제목 + 개발 요건 최대 3줄(파일 목록 없음).

    max_files / max_diff_lines 는 하위 호환용(호출부)이며, 실제 표시는 내용 3줄로 고정한다.
    """
    del max_files, max_diff_lines
    lines = [summary_line(e, for_notice=True)]
    lines += _three_line_content_summary(e, base=base)
    try:
        from utils.app_version import version_label

        lines.append(f"> 버전: {version_label()}")
    except Exception:
        pass
    shown = e.pr or e.id
    lines.append(f"> 상세: 변경이력 {shown}")
    text = "\n".join(lines)
    if len(text) > 3500:
        text = text[:3500] + "\n...(생략)"
    return text


def _notice_pr(notice: dict) -> int | None:
    try:
        pr = notice.get("pr")
        if pr in (None, "", 0, "0"):
            return None
        return int(pr)
    except (TypeError, ValueError):
        return None


def notice_user_lines(notice: dict) -> list[str]:
    """대시보드 고도화 이력과 같은 제목·요약·상세. 파일·함수명은 넣지 않는다."""
    pr = _notice_pr(notice)
    title = str(notice.get("title") or "").strip() or "제목 없음"
    when = _when(str(notice.get("at") or ""))
    head = f"PR #{pr} {when} {title}" if pr else f"{when} {title}"
    lines = [head]
    summary = str(notice.get("summary") or "").strip()
    if summary:
        lines.append(f"  {summary}")
    for item in notice.get("details") or []:
        text = str(item).strip()
        if text and text != summary:
            lines.append(f" - {text}")
    return lines


def notice_detail_lines(notice: dict) -> list[str]:
    pr = _notice_pr(notice)
    title = str(notice.get("title") or "").strip() or "제목 없음"
    head = f"[변경 이력 PR #{pr}] {title}" if pr else f"[변경 이력] {title}"
    lines = [head, f"* 일시: {_when(str(notice.get('at') or ''))}"]
    summary = str(notice.get("summary") or "").strip()
    if summary:
        lines.append(f"* 요약: {summary}")
    details = [str(x).strip() for x in (notice.get("details") or []) if str(x).strip()]
    if details:
        lines.append("* 상세")
        lines += [f" - {d}" for d in details]
    return lines


def find_notice_by_pr(number: int, root: Path | None = None) -> dict | None:
    hits = [n for n in load_change_notices(root) if _notice_pr(n) == int(number)]
    return hits[-1] if hits else None


def user_history_notices(*, count: int = 15, root: Path | None = None) -> list[dict]:
    """대시보드와 같은 배포 요건 목록. 최신 순."""
    notices = [n for n in load_change_notices(root) if str(n.get("title") or "").strip() or _notice_pr(n)]
    notices.sort(key=lambda n: str(n.get("at") or ""), reverse=True)
    return notices[: max(1, count)]


def _notice_after_previous(notice: dict, previous_at: str) -> bool:
    """이전 재기동 이후에 올라온 배포 알림인지. UTC·KST 9시간 차이를 보정한다."""
    notice_at = _parse_at(notice.get("at") or "")
    entry_at = _parse_at(previous_at)
    if notice_at is None or entry_at is None:
        return True
    raw = (notice_at - entry_at).total_seconds()
    if abs(abs(raw) - 9 * 3600) <= 2 * 3600:
        aligned = notice_at + timedelta(hours=9) if raw < 0 else notice_at - timedelta(hours=9)
        return aligned > entry_at
    return raw > 0


def pending_deploy_notices(
    *,
    previous_at: str = "",
    root: Path | None = None,
    base: Path | None = None,
) -> list[dict]:
    """아직 텔레그램에 알리지 않은 PR 배포 알림. 오래된 순."""
    root, base = root or ROOT, base or BASE_DIR
    notices = [n for n in load_change_notices(root) if _notice_pr(n) and n.get("id")]
    announced = _load_announced_notice_ids(base)
    if announced is None:
        announced = set()
        for notice in notices:
            recent = _notice_recent(notice, hours=36)
            fresh = (not previous_at) or _notice_after_previous(notice, previous_at)
            if not (recent and fresh):
                announced.add(str(notice["id"]))
        _save_announced_notice_ids(announced, base)
    pending = [
        n for n in notices
        if str(n.get("id")) not in announced and _notice_recent(n, hours=36)
    ]
    pending.sort(key=lambda n: str(n.get("at") or ""))
    return pending


def mark_notices_announced(notices: list[dict], base: Path | None = None) -> None:
    base = base or BASE_DIR
    ids = _load_announced_notice_ids(base) or set()
    for notice in notices:
        nid = str(notice.get("id") or "")
        if nid:
            ids.add(nid)
    _save_announced_notice_ids(ids, base)


def deploy_notice_text(notices: list[dict]) -> str:
    """재기동 알림 본문. 대시보드 고도화 이력과 같은 내용."""
    blocks = ["\n".join(notice_user_lines(n)) for n in notices]
    body = "\n\n".join(blocks)
    tail: list[str] = []
    try:
        from utils.app_version import version_label

        tail.append(f"> 버전: {version_label()}")
    except Exception:
        pass
    latest_pr = _notice_pr(notices[-1]) if notices else None
    if latest_pr:
        tail.append(f"> 상세: 변경이력 {latest_pr}")
    text = body if not tail else body + "\n" + "\n".join(tail)
    if len(text) > 3500:
        text = text[:3500] + "\n...(생략)"
    return text


def prepare_startup_changelog(*, root: Path | None = None, base: Path | None = None) -> str | None:
    """시작 시 소스 스냅샷을 갱신하고, 대시보드와 같은 배포 알림 본문을 만든다."""
    root, base = root or ROOT, base or BASE_DIR
    before = load_entries(base)
    previous_at = before[-1].at if before else ""
    entry = record(title="자동 감지 (프로그램 시작 시)", root=root, base=base)
    attach_missing_prs_from_notices(root=root, base=base)
    pending = pending_deploy_notices(previous_at=previous_at, root=root, base=base)
    if entry is not None and pending and not entry.pr:
        latest = pending[-1]
        entries = load_entries(base)
        for item in entries:
            if item.id == entry.id:
                _apply_notice_to_entry(item, latest)
                if item.notice_id:
                    _mark_notice_applied(item.notice_id, base)
                break
        _rewrite_entries(entries, base)
    if not pending:
        return None
    text = deploy_notice_text(pending)
    mark_notices_announced(pending, base)
    return text


def detail_lines(e: Entry, max_files: int = 40) -> list[str]:
    head = f"[변경 이력 #{e.id}] {e.title}"
    if e.pr:
        head = f"[변경 이력 #{e.pr}] {e.title}"
    lines = [head, f"* 일시: {_when(e.at)} · 구분: {KIND_LABELS.get(e.kind, e.kind)}"]
    if e.pr:
        lines.append(f"* GitHub PR: #{e.pr}")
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
        shown = e.pr or e.id
        lines.append(f"> 코드 diff: 변경이력 diff {shown} (logs/changes/{e.patch})")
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
    add = sub.add_parser("add", help="작업 설명 + 그 사이 변경 파일 기록 (+ git 동기 알림)")
    add.add_argument("--title", required=True)
    add.add_argument("--summary", default="")
    add.add_argument("--detail", action="append", default=[])
    add.add_argument("--pr", type=int, default=None, help="GitHub PR 번호 (알림에 PR #N 표시)")
    add.add_argument("--no-publish", action="store_true", help="change_notices.jsonl 에 남기지 않음")
    set_pr = sub.add_parser("set-pr", help="동기 알림에 PR 번호 연결 (머지 직전)")
    set_pr.add_argument("--pr", type=int, required=True)
    set_pr.add_argument("--notice-id", default=None, help="없으면 가장 최근 알림")
    sub.add_parser("scan", help="설명 없이 변경만 감지·기록")
    lst = sub.add_parser("list", help="최근 이력")
    lst.add_argument("count", nargs="?", type=int, default=15)
    show = sub.add_parser("show", help="이력 상세")
    show.add_argument("id", type=int)
    args = parser.parse_args(argv)

    if args.cmd == "add":
        entry = record(
            args.title,
            args.summary,
            args.detail,
            KIND_MANUAL,
            pr=args.pr,
            publish_notice=not args.no_publish,
        )
        print(summary_line(entry))
        if entry and entry.notice_id:
            print(f"notice: {entry.notice_id} → {NOTICES_REL}")
    elif args.cmd == "set-pr":
        notice = set_notice_pr(args.pr, args.notice_id)
        if notice is None:
            print("동기 알림이 없습니다. 먼저 changelog add 로 기록하세요.")
            return 1
        print(f"PR #{args.pr} ← notice {notice.get('id')} · {notice.get('title')}")
    elif args.cmd == "scan":
        entry = record()
        print(summary_line(entry) if entry else "변경 없음")
    elif args.cmd == "list":
        attach_missing_prs_from_notices()
        for e in reversed(load_entries()[-args.count:]):
            print(summary_line(e))
    elif args.cmd == "show":
        entry = find_entry_by_user_number(args.id)
        print("\n".join(detail_lines(entry)) if entry else f"#{args.id} 이력이 없습니다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
