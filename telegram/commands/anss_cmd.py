"""anss {일수} — 최근 N일 체결 CSV를 Google AI로 분석."""

from __future__ import annotations

from datetime import datetime, timedelta
from utils.gemini import gemini_generate_text
from telegram.tel_send import send_message
from utils.trade_log_paths import existing_logs_for_day
_TELEGRAM_CHUNK = 3500
_MAX_LOG_CHARS = 120_000


def _parse_days_count(raw: str) -> int | None:
    try:
        value = int(raw.strip())
    except ValueError:
        return None
    if value == 0:
        return None
    return abs(value)


def _load_recent_logs(day_count: int) -> tuple[str, list[str], list[str]]:
    """당일 포함 최근 day_count일 CSV 본문."""
    chunks: list[str] = []
    found: list[str] = []
    missing: list[str] = []
    today = datetime.now().date()

    for offset in range(day_count):
        target = today - timedelta(days=offset)
        day_key = target.strftime("%Y%m%d")
        paths = existing_logs_for_day(day_key)
        if not paths:
            missing.append(
                f"{target.isoformat()} (logs/{day_key}_paper|real.csv)"
            )
            continue
        for path in paths:
            text = path.read_text(encoding="utf-8-sig")
            found.append(path.name)
            chunks.append(f"=== {target.isoformat()} · {path.name} ===\n{text}")

    combined = "\n\n".join(chunks)
    if len(combined) > _MAX_LOG_CHARS:
        combined = (
            combined[:_MAX_LOG_CHARS]
            + "\n\n...(로그가 길어 앞부분만 분석에 포함됨)"
        )
    return combined, found, missing


def _send_long_message(text: str) -> int:
    if not text:
        return 0
    parts = 0
    remaining = text
    while remaining:
        chunk = remaining[:_TELEGRAM_CHUNK]
        remaining = remaining[_TELEGRAM_CHUNK:]
        send_message(chunk)
        parts += 1
    return parts


def _build_analysis_prompt(day_count: int, log_body: str, found: list[str], missing: list[str]) -> str:
    missing_note = ""
    if missing:
        missing_note = (
            "\n\n(다음 날짜는 파일 없음 — 분석에서 제외): "
            + ", ".join(missing)
        )
    return f"""You are an analyst for AI-Stock, a Korean stock auto-trading Telegram bot.
The user asked for analysis of the **most recent {day_count} calendar day(s)** of trade logs (including today when available).

Files included: {", ".join(found) or "(none)"}

Write the report in **Korean**. Structure with clear sections:
1) 분석 기간·포함 파일
2) 매수·매도 요약 (금액·건수, 전략별 요약 if column 전략 exists)
3) 종목·패턴 관찰
4) 장마감 정리 주석(# --- 장마감정리)이 있으면 손익·수익률 반영
5) 개선·주의점 (투자 권유 아님 — 한 줄 면책)

Be concise but specific. Use numbers from the CSV. Do not invent trades not in the logs.

--- LOG DATA (CSV) ---
{log_body}
{missing_note}
"""


def handle_anss(command: str) -> str:
    parts = command.split()
    if len(parts) != 2:
        return (
            "사용법: anss {일수}\n"
            "예: anss 3 — **당일 포함** 최근 3일치 logs/*.csv 를 Google AI가 분석"
        )

    day_count = _parse_days_count(parts[1])
    if day_count is None:
        return "일수는 1 이상의 정수로 입력해 주세요. (예: anss 3)"

    log_body, found, missing = _load_recent_logs(day_count)
    if not found:
        return (
            f"최근 {day_count}일 구간에 분석할 체결 로그 파일이 없습니다.\n"
            f"경로: logs/YYYYMMDD.csv"
        )

    prompt = _build_analysis_prompt(day_count, log_body, found, missing)
    analysis, error = gemini_generate_text(prompt, temperature=0.35)
    if error:
        return error

    header = (
        f"체결 로그 AI 분석 (최근 {day_count}일 · 파일 {len(found)}개)\n"
        f"{'─' * 28}\n"
    )
    msg_count = _send_long_message(header + analysis)
    print(
        f"[anss] {day_count}일 분석 전송 ({len(found)} files, {msg_count} msgs)",
        flush=True,
    )

    tail = f"분석 완료 — {day_count}일치, 파일 {len(found)}개"
    if missing:
        tail += f" (미포함 {len(missing)}일)"
    return tail
