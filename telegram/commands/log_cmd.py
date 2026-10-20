"""log [{일수}|sync] — 당일·과거 체결 CSV 텔레그램 전송, sync 는 키움 당일 체결로 당일 CSV 보정."""

from __future__ import annotations

from datetime import datetime, timedelta

from telegram.tel_send import send_document
from utils.trade_log_paths import existing_logs_for_day, log_csv_path, mode_file_tag


def _parse_days_offset(raw: str) -> int | None:
    try:
        value = int(raw.strip())
    except ValueError:
        return None
    if value == 0:
        return 0
    return abs(value)


def _date_label(days_ago: int) -> str:
    if days_ago == 0:
        return "당일"
    if days_ago == 1:
        return "어제"
    return f"{days_ago}일 전"


def _handle_sync() -> str:
    from trading.trade_log import finalize_day_and_report, sync_day_log
    from utils import session
    from utils.market_hours import is_market_open

    host = session.get_host_url()
    if not host or not session.get_token():
        return "로그인이 필요합니다."
    result = sync_day_log(host)
    if result is None:
        return "키움 당일 체결(ka10076) 조회에 실패해 CSV 를 바꾸지 않았습니다. 잠시 후 다시 시도해 주세요."
    lines = [
        f"logs/{result.path.name} 체결 내역 동기화 (키움 당일 체결 기준)",
        f"- 체결 {result.rows}건 · 누락 보정 {result.added}건" + (f" · {result.note}" if result.note else ""),
        f"- 매수 {result.buy_total:,}원 / 매도 {result.sell_total:,}원",
    ]
    if result.added or not result.note:
        lines.append(f"- 원본은 logs/{result.path.stem}.csv.bak 에 보관 (최초 1회)")
    if not is_market_open():
        summary = finalize_day_and_report(force=True, sync=False)
        if summary:
            lines += ["", summary]
    if result.path.is_file():
        try:
            send_document(result.path, caption=f"체결 로그 (동기화) · {result.path.name}")
        except Exception as exc:
            lines.append(f"파일 전송 실패: {exc}")
    return "\n".join(lines)


def handle_log(command: str) -> str:
    parts = command.split()
    if len(parts) == 2 and parts[1].lower() == "sync":
        return _handle_sync()
    if len(parts) > 2:
        return (
            "사용법:\n"
            "  log — 당일·현재 로그인(모의/실전) CSV\n"
            "  log 0 — 당일\n"
            "  log 1 또는 log -1 — 어제\n"
            "  log 10 또는 log -10 — 10일 전\n"
            "  log sync — 키움 당일 체결 기준으로 당일 CSV 보정 (누락 매수·매도 복구, 장 마감 후면 정리 블록 갱신)"
        )

    if len(parts) == 1:
        days_ago = 0
    else:
        days_ago = _parse_days_offset(parts[1])
        if days_ago is None:
            return (
                "일수는 정수로 입력해 주세요.\n"
                "예: log, log 0, log -1, log 10"
            )

    target_date = datetime.now().date() - timedelta(days=days_ago)
    day_key = target_date.strftime("%Y%m%d")
    label = _date_label(days_ago)
    tag = mode_file_tag()
    path = log_csv_path(day_key)

    if path.is_file():
        caption = f"체결 로그 · {label} · {target_date.isoformat()} · {path.name}"
        try:
            send_document(path, caption=caption)
        except Exception as exc:
            return f"파일 전송 실패: {exc}"
        return f"logs/{path.name} ({label}) 파일을 텔레그램으로 보냈습니다."

    legacy = existing_logs_for_day(day_key)
    if legacy:
        names = ", ".join(p.name for p in legacy)
        return (
            f"{label}({target_date.isoformat()}) 현재 로그인({tag}) CSV가 없습니다.\n"
            f"해당 일자 다른 파일: {names}\n"
            f"기대 경로: logs/{day_key}_{tag}.csv"
        )

    return (
        f"{label}({target_date.isoformat()}) 체결 로그가 없습니다.\n"
        f"경로: logs/{day_key}_paper.csv 또는 logs/{day_key}_real.csv"
    )
