from datetime import datetime

from utils.settings import get_market_hours


def is_market_open() -> bool:
    """설정 market_hours 기준 시각만 본다 (요일 무시)."""
    start_str, end_str = get_market_hours()
    now = datetime.now().time()
    start = datetime.strptime(start_str, "%H:%M").time()
    end = datetime.strptime(end_str, "%H:%M").time()
    return start <= now <= end


def is_weekday_session(*, now: datetime | None = None) -> bool:
    """평일 + market_hours 안일 때만 True. 주말·장전·장후에는 False."""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    start_str, end_str = get_market_hours()
    start = datetime.strptime(start_str, "%H:%M").time()
    end = datetime.strptime(end_str, "%H:%M").time()
    return start <= now.time() <= end
