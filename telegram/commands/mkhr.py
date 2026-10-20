from datetime import datetime

from utils.settings import set_market_hours


def _parse_time(time_str: str) -> str | None:
    try:
        return datetime.strptime(time_str.strip(), "%H:%M").strftime("%H:%M")
    except ValueError:
        return None


def handle_mkhr(start_raw: str, end_raw: str) -> str:
    start = _parse_time(start_raw)
    end = _parse_time(end_raw)

    if not start or not end:
        return (
            "시간 형식이 올바르지 않습니다. "
            "24시간제 HH:MM 형식으로 입력하세요. (예: mkhr 9:30 15:00)"
        )

    if datetime.strptime(start, "%H:%M") >= datetime.strptime(end, "%H:%M"):
        return "시작 시간은 종료 시간보다 이전이어야 합니다."

    set_market_hours(start, end)
    return f"장 시간이 {start} ~ {end}으로 설정되었습니다."
