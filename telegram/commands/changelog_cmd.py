"""변경이력 — 프로그램 수정 이력 요약·상세 조회 (utils/changelog.py, logs/changes/).

  변경이력 [개수]      최근 이력 요약 (기본 15건, 최신 순)
  변경이력 {번호}      이력 상세 — 요약 · 상세 항목 · 변경 파일별 +/- 줄 수
  변경이력 diff {번호} 그 변경의 코드 diff 파일(.patch) 전송
  변경이력 scan        지금 소스 변경 감지 → 설명 없는 '자동 감지' 이력으로 기록
앞에 '/' 와 영문 changelog 도 된다.
"""

from __future__ import annotations

import threading

from telegram.tel_send import send_document, send_message
from utils import changelog

DEFAULT_COUNT = 15
MAX_COUNT = 50
USAGE = (
    "변경이력 — 프로그램 수정 이력\n"
    "  변경이력 [개수] — 최근 이력 요약 (기본 15건, 대시보드와 같은 내용)\n"
    "  변경이력 {번호} — 상세 (번호는 GitHub PR)\n"
    "  변경이력 diff {번호} — 코드 diff 파일 전송\n"
    "  변경이력 scan — 지금 소스 변경 감지·기록"
)


def handle_changelog(command: str) -> str:
    parts = command.strip().lstrip("/").split()[1:]
    if not parts:
        return _list_text(DEFAULT_COUNT)
    head = parts[0].lower()
    if head == "scan" and len(parts) == 1:
        threading.Thread(target=_scan_job, name="changelog-scan", daemon=True).start()
        return "[변경이력] 소스 변경을 감지하는 중…"
    if head == "diff" and len(parts) == 2 and parts[1].lstrip("#").isdigit():
        return _send_diff(int(parts[1].lstrip("#")))
    if len(parts) == 1 and parts[0].lstrip("#").isdigit():
        value = int(parts[0].lstrip("#"))
        notice = changelog.find_notice_by_pr(value)
        if notice is not None:
            return "\n".join(changelog.notice_detail_lines(notice))
        entry = changelog.find_entry_by_user_number(value)
        if entry is not None:
            if entry.notice_id:
                matched = next(
                    (n for n in changelog.load_change_notices() if str(n.get("id")) == str(entry.notice_id)),
                    None,
                )
                if matched is not None:
                    return "\n".join(changelog.notice_detail_lines(matched))
            return "\n".join(
                changelog.notice_detail_lines(
                    {
                        "title": entry.title,
                        "summary": entry.summary,
                        "details": list(entry.details or []),
                        "at": entry.at,
                        "pr": entry.pr,
                    }
                )
            )
        return _list_text(min(value, MAX_COUNT)) if value <= MAX_COUNT else f"#{value} 이력이 없습니다."
    return USAGE


def _list_text(count: int) -> str:
    notices = changelog.user_history_notices(count=count)
    if notices:
        lines = [f"[변경 이력] 최근 {len(notices)}건 (최신 순)"]
        for notice in notices:
            lines.extend(changelog.notice_user_lines(notice))
        lines.append("> 상세: 변경이력 {PR번호}")
        return "\n".join(lines)
    changelog.attach_missing_prs_from_notices()
    entries = changelog.load_entries()
    if not entries:
        return "기록된 변경 이력이 없습니다. (변경이력 scan 으로 기준 스냅샷 생성)"
    recent = list(reversed(entries[-count:]))
    lines = [f"[변경 이력] 최근 {len(recent)}건 / 전체 {len(entries)}건 (최신 순)"]
    for entry in recent:
        lines.append(changelog.summary_line(entry, brief=True, for_notice=True))
    lines.append("> 상세: 변경이력 {번호} · 번호는 GitHub PR 우선")
    return "\n".join(lines)


def _send_diff(entry_id: int) -> str:
    entry = changelog.find_entry_by_user_number(entry_id)
    if entry is None:
        return f"#{entry_id} 이력이 없습니다."
    shown = entry.pr or entry.id
    path = changelog.patch_path(entry)
    if path is None:
        return f"#{shown} 은(는) 코드 diff 가 없는 이력입니다 ({changelog.KIND_LABELS.get(entry.kind, entry.kind)})."
    try:
        send_document(path, caption=f"변경 이력 #{shown} {entry.title}"[:200])
    except Exception as exc:
        return f"diff 파일 전송 실패: {exc}"
    return f"#{shown} diff 파일을 보냈습니다. (파일 {len(entry.files)}개 · +{entry.added}/-{entry.removed}줄)"


def _scan_job() -> None:
    try:
        entry = changelog.record(title="수동 감지 (변경이력 scan)")
    except Exception as exc:
        send_message(f"[변경이력] 감지 실패: {exc}")
        return
    if entry is None:
        send_message("[변경이력] 마지막 기록 이후 소스 변경이 없습니다.")
        return
    notice = None
    if entry.pr:
        notice = changelog.find_notice_by_pr(entry.pr)
    if notice is not None:
        send_message(f"[변경이력] 배포 변경\n{changelog.deploy_notice_text([notice])}")
        return
    send_message(
        "[변경이력] 소스 변경은 감지됐지만 대시보드 배포 요건이 없습니다.\n"
        f"> 상세: 변경이력 {entry.pr or entry.id}"
    )


def record_on_startup() -> None:
    """프로그램 시작 시 마지막 기록 이후 바뀐 소스를 이력으로 남긴다 (백그라운드).

    git 에 동기된 change_notices 가 있으면 파일 목록 대신 개발 요건·PR 번호로 알린다.
    """

    def _job() -> None:
        try:
            text = changelog.prepare_startup_changelog()
        except Exception as exc:
            print(f"[changelog] 시작 시 변경 감지 실패: {exc}", flush=True)
            return
        if not text:
            return
        print(f"[changelog] {text.splitlines()[0]}", flush=True)
        send_message(f"[변경이력] 배포·재기동 후 적용된 변경\n{text}")

    threading.Thread(target=_job, name="changelog-startup", daemon=True).start()
