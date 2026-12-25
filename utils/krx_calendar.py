"""한국거래소(KRX) 거래일 달력.

주말과 거래소 휴장일(공휴일·대체공휴일·근로자의 날·연말 휴장·확인된 선거일)을 거래일이 아닌 날로 본다.
2025~2028년은 확인된 휴장일을 쓰고, 그 밖의 연도는 양력 공휴일·대체 규칙·연말 휴장만 계산한다.
음력 휴일(설·추석·부처님오신날)은 표에 있는 연도만 확실하다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

# 주말을 제외한 평일 휴장. 값은 사용자 안내용 이름.
_CLOSED: dict[date, str] = {
    # 2025
    date(2025, 1, 1): "신정",
    date(2025, 1, 27): "임시공휴일",
    date(2025, 1, 28): "설날 연휴",
    date(2025, 1, 29): "설날",
    date(2025, 1, 30): "설날 연휴",
    date(2025, 3, 3): "삼일절 대체공휴일",
    date(2025, 5, 1): "근로자의 날",
    date(2025, 5, 5): "어린이날·부처님오신날",
    date(2025, 5, 6): "대체공휴일",
    date(2025, 6, 3): "대통령 선거일",
    date(2025, 6, 6): "현충일",
    date(2025, 8, 15): "광복절",
    date(2025, 10, 3): "개천절",
    date(2025, 10, 6): "추석",
    date(2025, 10, 7): "추석 연휴",
    date(2025, 10, 8): "추석 대체공휴일",
    date(2025, 10, 9): "한글날",
    date(2025, 12, 25): "성탄절",
    date(2025, 12, 31): "연말 휴장",
    # 2026
    date(2026, 1, 1): "신정",
    date(2026, 2, 16): "설날 연휴",
    date(2026, 2, 17): "설날",
    date(2026, 2, 18): "설날 연휴",
    date(2026, 3, 2): "삼일절 대체공휴일",
    date(2026, 5, 1): "근로자의 날",
    date(2026, 5, 5): "어린이날",
    date(2026, 5, 25): "부처님오신날 대체공휴일",
    date(2026, 6, 3): "전국동시지방선거",
    date(2026, 7, 17): "제헌절",
    date(2026, 8, 17): "광복절 대체공휴일",
    date(2026, 9, 24): "추석 연휴",
    date(2026, 9, 25): "추석",
    date(2026, 10, 5): "개천절 대체공휴일",
    date(2026, 10, 9): "한글날",
    date(2026, 12, 25): "성탄절",
    date(2026, 12, 31): "연말 휴장",
    # 2027
    date(2027, 1, 1): "신정",
    date(2027, 2, 8): "설날 연휴",
    date(2027, 2, 9): "설날 대체공휴일",
    date(2027, 3, 1): "삼일절",
    date(2027, 5, 3): "노동절 대체공휴일",
    date(2027, 5, 5): "어린이날",
    date(2027, 5, 13): "부처님오신날",
    date(2027, 7, 19): "제헌절 대체공휴일",
    date(2027, 8, 16): "광복절 대체공휴일",
    date(2027, 9, 14): "추석 연휴",
    date(2027, 9, 15): "추석",
    date(2027, 9, 16): "추석 연휴",
    date(2027, 10, 4): "개천절 대체공휴일",
    date(2027, 10, 11): "한글날 대체공휴일",
    date(2027, 12, 27): "성탄절 대체공휴일",
    date(2027, 12, 31): "연말 휴장",
    # 2028 (거래소 확정 공지 전 예정일 포함)
    date(2028, 1, 26): "설날 연휴",
    date(2028, 1, 27): "설날",
    date(2028, 1, 28): "설날 연휴",
    date(2028, 3, 1): "삼일절",
    date(2028, 4, 12): "국회의원 선거일",
    date(2028, 5, 1): "노동절",
    date(2028, 5, 2): "부처님오신날",
    date(2028, 5, 5): "어린이날",
    date(2028, 6, 6): "현충일",
    date(2028, 7, 17): "제헌절",
    date(2028, 8, 15): "광복절",
    date(2028, 10, 2): "추석 연휴",
    date(2028, 10, 3): "개천절·추석",
    date(2028, 10, 4): "추석 연휴",
    date(2028, 10, 5): "추석 대체공휴일",
    date(2028, 10, 9): "한글날",
    date(2028, 12, 25): "성탄절",
    date(2028, 12, 29): "연말 휴장",
}

_COVERED_YEARS = {2025, 2026, 2027, 2028}

# 토·일·다른 공휴일과 겹치면 다음 첫 비공휴일로 대체. 신정·현충일은 대체 없음.
_SUBSTITUTE_SOLAR = (
    (3, 1, "삼일절"),
    (5, 1, "노동절"),
    (5, 5, "어린이날"),
    (8, 15, "광복절"),
    (10, 3, "개천절"),
    (10, 9, "한글날"),
    (12, 25, "성탄절"),
)


def _as_date(value: date | datetime | None) -> date:
    if value is None:
        return datetime.now().date()
    if isinstance(value, datetime):
        return value.date()
    return value


def _last_weekday(year: int) -> date:
    day = date(year, 12, 31)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _fallback_closed(day: date) -> str:
    """표에 없는 연도: 양력 공휴일·대체·제헌절(2026~)·연말 휴장."""
    fixed = {
        date(day.year, 1, 1): "신정",
        date(day.year, 6, 6): "현충일",
    }
    if day.year >= 2026:
        fixed[date(day.year, 7, 17)] = "제헌절"
    if day in fixed and day.weekday() < 5:
        return fixed[day]

    occupied = {d for d in fixed if d.weekday() < 5}
    for month, date_n, name in _SUBSTITUTE_SOLAR:
        holiday = date(day.year, month, date_n)
        if holiday.weekday() < 5:
            occupied.add(holiday)
            if day == holiday:
                return name
            continue
        cursor = holiday + timedelta(days=1)
        while cursor.weekday() >= 5 or cursor in occupied:
            cursor += timedelta(days=1)
        occupied.add(cursor)
        if day == cursor:
            return f"{name} 대체공휴일"
    if day == _last_weekday(day.year):
        return "연말 휴장"
    return ""


def krx_holiday_name(value: date | datetime | None = None) -> str:
    """평일 휴장일이면 이름, 거래일·주말이면 빈 문자열. 주말은 별도 판정."""
    day = _as_date(value)
    if day.weekday() >= 5:
        return ""
    named = _CLOSED.get(day)
    if named:
        return named
    if day.year in _COVERED_YEARS:
        return ""
    return _fallback_closed(day)


def is_krx_trading_day(value: date | datetime | None = None) -> bool:
    """주말도 아니고 거래소 휴장일도 아니면 True."""
    day = _as_date(value)
    if day.weekday() >= 5:
        return False
    return not krx_holiday_name(day)


def krx_closed_reason(value: date | datetime | None = None) -> str | None:
    """휴장이면 사유, 거래일이면 None."""
    day = _as_date(value)
    if day.weekday() >= 5:
        return "주말"
    name = krx_holiday_name(day)
    return name or None
