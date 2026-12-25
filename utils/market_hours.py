from datetime import datetime

from utils.krx_calendar import is_krx_trading_day
from utils.settings import get_market_hours


def is_market_open() -> bool:
    """설정 market_hours 기준 시각만 본다 (요일·휴장일 무시)."""
    start_str, end_str = get_market_hours()
    now = datetime.now().time()
    start = datetime.strptime(start_str, "%H:%M").time()
    end = datetime.strptime(end_str, "%H:%M").time()
    return start <= now <= end


def is_trading_session(*, now: datetime | None = None) -> bool:
    """거래일(평일·비휴장)이고 market_hours 안일 때만 True."""
    now = now or datetime.now()
    if not is_krx_trading_day(now):
        return False
    start_str, end_str = get_market_hours()
    start = datetime.strptime(start_str, "%H:%M").time()
    end = datetime.strptime(end_str, "%H:%M").time()
    return start <= now.time() <= end


def is_weekday_session(*, now: datetime | None = None) -> bool:
    """거래일 + market_hours 안일 때만 True. 주말·공휴일·장전·장후에는 False."""
    return is_trading_session(now=now)
