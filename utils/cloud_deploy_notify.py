"""Oracle cloud_update 텔레그램 배포 알림 본문 조합.

이모지 없음. 배포 성공·롤백 시에만 쓰며, 변경 없음(스킵)은 알리지 않는다.
"""

from __future__ import annotations

from collections import Counter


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


def format_deploy_success(
    *,
    short: str,
    prev_short: str,
    subjects: list[str],
    paths: list[str],
    service: str = "ai-stock",
    pip_ran: bool = False,
    tests_ran: bool = False,
) -> str:
    """배포 성공 알림."""
    subjects = [s.strip() for s in subjects if (s or "").strip()]
    paths = [p.strip() for p in paths if (p or "").strip()]
    lines = [
        "====================",
        "[1] 클라우드 배포 완료",
        "====================",
        "* 배포: 예 (Oracle auto-deploy)",
        f"* 결과: 성공 · {service} 재시작 완료",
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
    if subjects:
        lines.append("* 시도했던 변경:")
        for s in subjects[:5]:
            lines.append(f"  - {s}")
    lines.append("====================")
    return "\n".join(lines)


def send_deploy_message(text: str) -> bool:
    """텔레그램 전송. 실패해도 False만 반환 (배포를 막지 않음)."""
    text = (text or "").strip()
    if not text:
        return False
    try:
        from telegram.tel_send import send_message

        send_message(text)
        return True
    except Exception as exc:
        print(f"[cloud_deploy_notify] send failed: {exc}", flush=True)
        return False
