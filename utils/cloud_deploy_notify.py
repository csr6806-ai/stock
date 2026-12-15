"""Oracle cloud_update 텔레그램 배포 알림 본문 조합·전송.

이모지 없음. 배포 성공·롤백 시에만 쓰며, 변경 없음(스킵)은 알리지 않는다.
텔레그램 전송 실패는 콘솔 + logs/deploy_notify.log 에 남긴다 (배포는 막지 않음).
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from pathlib import Path

_LOG_FILE = Path(__file__).resolve().parent.parent / "logs" / "deploy_notify.log"


def _roots(paths: list[str], *, limit: int = 10) -> list[str]:
    counts: Counter[str] = Counter()
    for p in paths:
        p = (p or "").strip().replace("\\", "/")
        if not p:
            continue
        root = p.split("/", 1)[0]
        counts[root] += 1
    ordered = sorted(counts.items(), key=lambda x: (-x[1], x[0]))
    return [f"{name}({n})" for name, n in ordered[:limit]]


def append_notify_log(message: str) -> None:
    """배포 알림 관련 로그 — journal/콘솔 + 파일."""
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {message}"
    print(f"[cloud_deploy_notify] {message}", flush=True)
    try:
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError as exc:
        print(f"[cloud_deploy_notify] log file write failed: {exc}", flush=True)


def format_deploy_success(
    *,
    short: str,
    prev_short: str,
    subjects: list[str],
    paths: list[str],
    service: str = "ai-stock",
    pip_ran: bool = False,
    tests_ran: bool = False,
    restart_ok: bool = True,
    restart_detail: str = "",
) -> str:
    """배포 성공 알림."""
    subjects = [s.strip() for s in subjects if (s or "").strip()]
    paths = [p.strip() for p in paths if (p or "").strip()]
    if restart_ok:
        restart_line = f"* 재기동: 예 ({service}"
        if restart_detail:
            restart_line += f" · {restart_detail}"
        restart_line += ")"
    else:
        restart_line = f"* 재기동: 아니오 ({service}"
        if restart_detail:
            restart_line += f" · {restart_detail}"
        restart_line += ")"
    lines = [
        "====================",
        "[1] 클라우드 배포 완료",
        "====================",
        "* 배포: 예 (Oracle auto-deploy)",
        f"* 결과: {'성공' if restart_ok else '배포됨·재기동 확인 실패'}",
        restart_line,
        f"* 커밋: {short} (이전 {prev_short})",
    ]
    if subjects:
        lines.append("* 변경 요약:")
        for s in subjects[:8]:
            lines.append(f"  - {s}")
        if len(subjects) > 8:
            lines.append(f"  - … 외 {len(subjects) - 8}건")
    else:
        lines.append("* 변경 요약: (커밋 메시지 없음)")
    roots = _roots(paths)
    if roots:
        lines.append(f"* 주요 경로: {', '.join(roots)}")
    lines.append(f"* 파일 수: {len(paths)}")
    extras = []
    if pip_ran:
        extras.append("pip install")
    if tests_ran:
        extras.append("pytest")
    if extras:
        lines.append(f"* 검증: {', '.join(extras)}")
    lines.append("====================")
    return "\n".join(lines)


def format_deploy_rollback(
    *,
    reason: str,
    restored: str,
    attempted_short: str = "",
    subjects: list[str] | None = None,
    service: str = "ai-stock",
    restart_ok: bool | None = None,
    restart_detail: str = "",
) -> str:
    """배포 실패 롤백 알림."""
    subjects = [s.strip() for s in (subjects or []) if (s or "").strip()]
    lines = [
        "====================",
        "[1] 클라우드 배포 롤백",
        "====================",
        "* 배포: 실패 후 롤백",
        f"* 사유: {reason}",
        f"* 복원 커밋: {restored}",
    ]
    if attempted_short:
        lines.append(f"* 시도 커밋: {attempted_short}")
    if restart_ok is True:
        detail = f" · {restart_detail}" if restart_detail else ""
        lines.append(f"* 재기동: 예 ({service}{detail})")
    elif restart_ok is False:
        detail = f" · {restart_detail}" if restart_detail else ""
        lines.append(f"* 재기동: 아니오 ({service}{detail})")
    if subjects:
        lines.append("* 시도했던 변경:")
        for s in subjects[:5]:
            lines.append(f"  - {s}")
    lines.append("====================")
    return "\n".join(lines)


def send_deploy_message(text: str) -> bool:
    """텔레그램 전송. 실패 시 로그에 남기고 False (배포는 막지 않음)."""
    text = (text or "").strip()
    if not text:
        append_notify_log("FAIL empty message — skip send")
        return False
    try:
        from telegram.tel_send import send_message

        send_message(text)
    except Exception as exc:
        preview = text.replace("\n", " | ")[:240]
        append_notify_log(f"FAIL telegram send: {exc}")
        append_notify_log(f"FAIL body preview: {preview}")
        return False
    append_notify_log("OK telegram send")
    return True
