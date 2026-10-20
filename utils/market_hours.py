from datetime import datetime

from utils.settings import get_market_hours


def is_market_open() -> bool:
    start_str, end_str = get_market_hours()
    now = datetime.now().time()
    start = datetime.strptime(start_str, "%H:%M").time()
    end = datetime.strptime(end_str, "%H:%M").time()
    return start <= now <= end
