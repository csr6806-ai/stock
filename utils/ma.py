def moving_average(values: list[float], period: int, end_index: int) -> float | None:
    if period <= 0 or end_index < period - 1:
        return None
    start = end_index - period + 1
    window = values[start : end_index + 1]
    if len(window) != period:
        return None
    return sum(window) / period


def is_golden_cross(closes: list[float], short_period: int, long_period: int) -> bool:
    """직전 봉은 단기<장기, 최신 봉은 단기>장기이면 True."""
    if long_period <= short_period:
        return False
    if len(closes) < long_period + 1:
        return False

    last = len(closes) - 1
    prev = last - 1

    short_prev = moving_average(closes, short_period, prev)
    long_prev = moving_average(closes, long_period, prev)
    short_curr = moving_average(closes, short_period, last)
    long_curr = moving_average(closes, long_period, last)

    if None in (short_prev, long_prev, short_curr, long_curr):
        return False

    return short_prev < long_prev and short_curr > long_curr


def is_dead_cross(closes: list[float], short_period: int, long_period: int) -> bool:
    """직전 봉은 단기>장기, 최신 봉은 단기<장기이면 True."""
    if long_period <= short_period:
        return False
    if len(closes) < long_period + 1:
        return False

    last = len(closes) - 1
    prev = last - 1

    short_prev = moving_average(closes, short_period, prev)
    long_prev = moving_average(closes, long_period, prev)
    short_curr = moving_average(closes, short_period, last)
    long_curr = moving_average(closes, long_period, last)

    if None in (short_prev, long_prev, short_curr, long_curr):
        return False

    return short_prev > long_prev and short_curr < long_curr


def is_daily_reverse_align(
    closes: list[float],
    *,
    short: int = 5,
    mid: int = 20,
    long: int = 60,
) -> bool:
    """일봉 이동평균 역배열 — MA_short < MA_mid < MA_long (분봉 매수 신호 보류용)."""
    need = max(short, mid, long)
    if len(closes) < need:
        return False
    last = len(closes) - 1
    ma_s = moving_average(closes, short, last)
    ma_m = moving_average(closes, mid, last)
    ma_l = moving_average(closes, long, last)
    if None in (ma_s, ma_m, ma_l):
        return False
    return ma_s < ma_m < ma_l
