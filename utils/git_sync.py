"""GitHub 프라이빗 레포 동기화 — 변경 감지 → 보안 검사 → add·commit·push (scripts/git_sync.py · 텔레그램 gitpush 공용).

  원격: REMOTE_URL (main 브랜치). git 이 PATH 에 없으면 Git for Windows 기본 설치 경로를 쓴다.
  보안 2중 차단: ① .gitignore ② 커밋 직전 스테이징 파일 검사 —
     민감 파일 이름(SENSITIVE_GLOBS) · 토큰/키 형태 문자열(SECRET_PATTERNS) ·
     config/config.py 에 있는 실제 시크릿 값이 그대로 들어간 파일 → 하나라도 있으면 스테이징을 되돌리고 중단.
     (사유에는 파일 이름만 쓰고 시크릿 값은 출력하지 않는다)
  인증: Git Credential Manager(Git for Windows 기본 포함) — 첫 push 때 브라우저로 GitHub 로그인 1회, 이후 자동.
"""

from __future__ import annotations

import fnmatch
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REMOTE_URL = "https://github.com/csr6806-ai/stock.git"
BRANCH = "main"
PUSH_TIMEOUT_SEC = 180
PULL_TIMEOUT_SEC = 120
SKIP_STARTUP_PULL_ENV = "AI_STOCK_SKIP_STARTUP_PULL"
SUCCESS_TEXT = "[OK] [Git Sync] 코드 변경 사항이 GitHub에 정상 업로드되었습니다."
NO_CHANGES_TEXT = "수정된 파일이 없습니다."
_GIT_FALLBACKS = (r"C:\Program Files\Git\cmd\git.exe", r"C:\Program Files (x86)\Git\cmd\git.exe")

SENSITIVE_GLOBS = (
    "config/config.py", "config/google_drive*.json", "appkey.txt", "app_secret.txt", "*secret*", "*credentials*",
    "*token*.json", "*token*.txt", "*_token*", "kis_token*",
    "*.env", ".env", ".env.*", "*.key", "*.pem", "*.p12", "*.pfx",
    "*.xlsx", "*.xls", "*.csv", "*.log", "*.bak", "*.jsonl", "logs/*",
    "snapshot/*", "patches/*", "changelog.jsonl", "manifest.json", "BALANCE_*", "*_lots.txt",
    "config/data/settings.json", "config/data/external_*", "config/data/samsung/*", "config/data/hantu/*",
    "config/data/*_state.json", "config/data/watchlist.json",
    "init_samsung_portfolio.py", "init_hantu_portfolio.py",
    "get_chat_id.py", "send-test.py", "chat-test.py",
)
SECRET_PATTERNS = {
    "텔레그램 봇 토큰": re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b"),
    "Google API 키": re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    "OpenAI API 키": re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    "GitHub PAT": re.compile(r"\b(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    "한투 AppKey 형태": re.compile(r"\bP[ST][A-Za-z0-9]{20,}\b"),
}
# 계좌번호(8)·텔레그램 chat_id(약 10)까지 config.py 값 유출을 잡기 위해 8자부터 비교
_SECRET_MIN_LEN = 8


@dataclass
class SyncResult:
    ok: bool
    message: str
    commit: str = ""
    files: list[str] = field(default_factory=list)
    pushed: bool = False


@dataclass
class PullResult:
    ok: bool
    updated: bool
    message: str
    before: str = ""
    after: str = ""


class GitError(RuntimeError):
    pass


def git_exe() -> str:
    found = shutil.which("git") or next((p for p in _GIT_FALLBACKS if Path(p).is_file()), "")
    if not found:
        raise GitError("git 이 설치되어 있지 않습니다. (winget install --id Git.Git)")
    return found


def git(*args: str, timeout: float = 60, check: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C.UTF-8"}
    proc = subprocess.run(
        [git_exe(), "-c", "core.quotepath=false", *args], cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, env=env, stdin=subprocess.DEVNULL,
    )
    if check and proc.returncode != 0:
        raise GitError((proc.stderr or proc.stdout).strip() or f"git {args[0]} 실패 (코드 {proc.returncode})")
    return proc


# ---------------------------------------------------------------------------
# 저장소 준비
# ---------------------------------------------------------------------------


def ensure_repo() -> list[str]:
    """git 저장소·원격·브랜치·커밋 작성자 설정을 맞춘다. 반환: 수행한 작업 안내."""
    notes = []
    if not (ROOT / ".git").is_dir():
        git("init", "-b", BRANCH)
        notes.append("git init (main)")
    remotes = git("remote").stdout.split()
    if "origin" not in remotes:
        git("remote", "add", "origin", REMOTE_URL)
        notes.append(f"원격 추가 {REMOTE_URL}")
    elif git("remote", "get-url", "origin").stdout.strip() != REMOTE_URL:
        git("remote", "set-url", "origin", REMOTE_URL)
        notes.append(f"원격 주소 갱신 {REMOTE_URL}")
    if not git("config", "user.name", check=False).stdout.strip():
        git("config", "user.name", "csr6806-ai")
        git("config", "user.email", "csr6806-ai@users.noreply.github.com")
    head = git("symbolic-ref", "--short", "HEAD", check=False).stdout.strip()
    if head and head != BRANCH:
        git("branch", "-M", BRANCH)
        notes.append(f"브랜치 이름 {head} → {BRANCH}")
    return notes


def changed_files() -> list[str]:
    """git status --porcelain 기준 변경·신규·삭제 파일 (.gitignore 제외분은 나오지 않음)."""
    out = git("status", "--porcelain", "-uall").stdout
    return [line[3:].split(" -> ")[-1].strip().strip('"') for line in out.splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# 보안 검사
# ---------------------------------------------------------------------------


def _secret_values() -> list[str]:
    """config/config.py 의 문자열 시크릿 값 (16자 이상, 공백·URL 제외). 값은 비교에만 쓰고 출력하지 않는다."""
    try:
        from config import config as cfg
    except Exception:
        return []
    values: list[str] = []

    def walk(obj) -> None:
        if isinstance(obj, str):
            if len(obj) >= _SECRET_MIN_LEN and " " not in obj and "://" not in obj:
                values.append(obj)
        elif isinstance(obj, dict):
            for v in obj.values():
                walk(v)
        elif isinstance(obj, (list, tuple)):
            for v in obj:
                walk(v)

    for name in dir(cfg):
        if not name.startswith("__"):
            walk(getattr(cfg, name))
    return values


def staged_files() -> list[str]:
    out = git("diff", "--cached", "--name-only", "--diff-filter=ACMR").stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def find_problems(files: list[str], root: Path | None = None, secrets: list[str] | None = None) -> list[str]:
    """올리면 안 되는 파일 사유 목록 (빈 목록이면 안전). 시크릿 값 자체는 사유에 넣지 않는다."""
    root = root or ROOT
    secrets = _secret_values() if secrets is None else secrets
    problems = []
    for rel in files:
        name = rel.replace("\\", "/")
        if any(fnmatch.fnmatch(name, g) or fnmatch.fnmatch(Path(name).name, g) for g in SENSITIVE_GLOBS):
            problems.append(f"{name}: 민감 파일 이름 규칙에 해당")
            continue
        try:
            text = (root / name).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        hits = [label for label, pat in SECRET_PATTERNS.items() if pat.search(text)]
        if any(s in text for s in secrets):
            hits.append("config.py 시크릿 값")
        if hits:
            problems.append(f"{name}: {', '.join(hits)} 포함")
    return problems


# ---------------------------------------------------------------------------
# 동기화
# ---------------------------------------------------------------------------


def default_message(now: datetime | None = None) -> str:
    return f"auto: sync source code {(now or datetime.now()):%Y-%m-%d %H:%M}"


def sync(message: str | None = None, *, notify: bool = True, push: bool = True) -> SyncResult:
    """변경 감지 → add → 보안 검사 → commit → push origin main. 예외를 던지지 않는다."""
    try:
        result = _sync(message, push=push)
    except GitError as exc:
        result = SyncResult(False, f"[Git Sync] 실패: {exc}")
    except subprocess.TimeoutExpired:
        result = SyncResult(False, "[Git Sync] 시간 초과 — GitHub 로그인 창이 떠 있으면 로그인 후 다시 실행하세요.")
    if notify and (result.pushed or not result.ok):
        try:
            from telegram.tel_send import send_message

            send_message(result.message)
        except Exception as exc:
            print(f"[git_sync] 텔레그램 알림 실패: {exc}", flush=True)
    return result


def _sync(message: str | None, *, push: bool) -> SyncResult:
    ensure_repo()
    files = changed_files()
    unpushed = _unpushed_commits()
    if not files and not unpushed:
        return SyncResult(True, NO_CHANGES_TEXT)
    commit = ""
    if files:
        git("add", "-A")
        problems = find_problems(staged_files())
        if problems:
            git("reset", "-q")
            return SyncResult(
                False,
                "[Git Sync] 보안 검사에서 업로드를 중단했습니다 (커밋하지 않음).\n"
                + "\n".join(f"- {p}" for p in problems)
                + "\n> .gitignore 에 추가하거나 시크릿을 config/config.py 로 옮긴 뒤 다시 실행하세요.",
                files=files,
            )
        git("commit", "-q", "-m", message or default_message())
        commit = git("rev-parse", "--short", "HEAD").stdout.strip()
    if not push:
        return SyncResult(True, f"[Git Sync] 커밋 {commit} (push 생략) · 파일 {len(files)}개", commit, files)
    try:
        proc = git("push", "-u", "origin", BRANCH, timeout=PUSH_TIMEOUT_SEC, check=False)
    except subprocess.TimeoutExpired:
        # 인증 도우미(GCM)가 출력 파이프를 붙잡아 끝나지 않아도 push 자체는 끝났을 수 있다 → 원격 추적 브랜치로 확인
        if not _pushed_to_remote():
            raise
        proc = subprocess.CompletedProcess([], 0, "", "")
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        hint = _auth_hint(err)
        return SyncResult(
            False,
            f"[Git Sync] 커밋 {commit or '(기존)'} 은 로컬에 저장됐지만 push 실패.\n{err[-400:]}" + (f"\n> {hint}" if hint else ""),
            commit, files,
        )
    head = commit or git("rev-parse", "--short", "HEAD").stdout.strip()
    detail = f"\n- 커밋 {head} · 파일 {len(files)}개" + (f" · 미전송 커밋 {len(unpushed)}건 포함" if unpushed and not files else "")
    detail += f"\n- {message or default_message()}" if files else ""
    return SyncResult(True, SUCCESS_TEXT + detail, head, files, pushed=True)


def _pushed_to_remote() -> bool:
    """로컬 origin/main 이 HEAD 와 같으면 push 완료 (push 성공 시에만 갱신되는 원격 추적 브랜치)."""
    head = git("rev-parse", "HEAD", check=False).stdout.strip()
    remote = git("rev-parse", f"origin/{BRANCH}", check=False).stdout.strip()
    return bool(head) and head == remote


def _unpushed_commits() -> list[str]:
    if git("rev-parse", "--verify", "HEAD", check=False).returncode != 0:
        return []
    if git("rev-parse", "--verify", f"origin/{BRANCH}", check=False).returncode != 0:
        return git("rev-list", "HEAD").stdout.split()
    return git("rev-list", f"origin/{BRANCH}..HEAD").stdout.split()


def _auth_hint(err: str) -> str:
    low = err.lower()
    if any(k in low for k in ("authentication", "could not read username", "403", "401", "terminal prompts disabled")):
        return (
            "GitHub 인증이 필요합니다. PC 터미널에서 한 번 직접 실행해 브라우저 로그인(또는 PAT 입력)을 마치세요: "
            "python scripts/git_sync.py"
        )
    if "repository not found" in low:
        return f"레포지토리를 찾을 수 없습니다 — {REMOTE_URL} 주소와 접근 권한(프라이빗 레포 초대)을 확인하세요."
    if "rejected" in low or "fetch first" in low:
        return "원격에 로컬에 없는 커밋이 있습니다 — 원격 README 등 초기 커밋이 있으면 git pull --rebase origin main 후 다시 실행."
    return ""


def status_text() -> str:
    """텔레그램 gitpush status — 원격·브랜치·미커밋 파일·미전송 커밋."""
    try:
        ensure_repo()
        files = changed_files()
        unpushed = _unpushed_commits()
        last = git("log", "-1", "--format=%h %cd %s", "--date=format:%m/%d %H:%M", check=False).stdout.strip() or "커밋 없음"
    except GitError as exc:
        return f"[Git] 상태 확인 실패: {exc}"
    lines = [f"[Git] {REMOTE_URL} ({BRANCH})", f"* 마지막 커밋: {last}", f"* 업로드 대기: 변경 파일 {len(files)}개 · 미전송 커밋 {len(unpushed)}건"]
    lines += [f" - {f}" for f in files[:15]]
    if len(files) > 15:
        lines.append(f" - … 외 {len(files) - 15}개")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 기동 시 최신 소스 pull (PC main.py 감독 프로세스)
# ---------------------------------------------------------------------------


def pull_latest_on_start(*, timeout: float = PULL_TIMEOUT_SEC) -> PullResult:
    """origin/main 을 ff-only 로 가져와 최신 소스로 맞춘다. 실패해도 예외를 올리지 않는다.

    AI_STOCK_SKIP_STARTUP_PULL=1 이면 생략. git 미설치·네트워크 오류·로컬 충돌 시
    경고 메시지만 남기고 기존 로컬 코드로 기동을 이어가게 한다.
    """
    skip = os.environ.get(SKIP_STARTUP_PULL_ENV, "").strip().lower()
    if skip in ("1", "true", "yes", "on"):
        return PullResult(True, False, f"[startup-pull] 생략 ({SKIP_STARTUP_PULL_ENV})")
    if not (ROOT / ".git").is_dir():
        return PullResult(True, False, "[startup-pull] git 저장소 아님 — 생략")
    try:
        before = git("rev-parse", "--short", "HEAD", check=False).stdout.strip()
        git("fetch", "origin", BRANCH, timeout=timeout)
        remote = git("rev-parse", "--short", f"origin/{BRANCH}", check=False).stdout.strip()
        if before and remote and before == remote:
            return PullResult(True, False, f"[startup-pull] 이미 최신 ({before})", before, before)
        proc = git("pull", "--ff-only", "origin", BRANCH, timeout=timeout, check=False)
        after = git("rev-parse", "--short", "HEAD", check=False).stdout.strip() or before
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip().replace("\n", " ")[:240]
            return PullResult(
                False,
                False,
                f"[startup-pull] 실패 — 로컬 코드로 기동 계속 ({err})",
                before,
                after,
            )
        if before and after and before != after:
            subject = git(
                "log", "-1", "--format=%s", check=False,
            ).stdout.strip()
            detail = f" ({subject})" if subject else ""
            return PullResult(
                True,
                True,
                f"[startup-pull] 갱신 {before} → {after}{detail}",
                before,
                after,
            )
        return PullResult(True, False, f"[startup-pull] 이미 최신 ({after or before})", before, after)
    except GitError as exc:
        return PullResult(False, False, f"[startup-pull] 실패 — 로컬 코드로 기동 계속 ({exc})")
    except subprocess.TimeoutExpired:
        return PullResult(False, False, "[startup-pull] 시간 초과 — 로컬 코드로 기동 계속")
    except Exception as exc:  # noqa: BLE001 — 기동 차단 방지
        return PullResult(False, False, f"[startup-pull] 예외 — 로컬 코드로 기동 계속 ({exc})")


def print_startup_pull() -> PullResult:
    """콘솔에 기동 pull 결과를 출력하고 반환한다."""
    result = pull_latest_on_start()
    print(result.message, flush=True)
    return result
