"""KRX 주식 호가 단위 (원)."""


def krx_tick_size(price: int) -> int:
    """가격대별 1호가 단위."""
    if price < 1_000:
        return 1
    if price < 5_000:
        return 5
    if price < 10_000:
        return 10
    if price < 50_000:
        return 50
    if price < 100_000:
        return 100
    if price < 500_000:
        return 500
    return 1_000


def price_minus_ticks(base_price: int, ticks: int) -> int:
    """기준가에서 호가 단위를 ticks회 하향한 지정가 (최소 1원)."""
    if base_price <= 0:
        raise ValueError("기준 가격이 올바르지 않습니다.")
    if ticks < 0:
        raise ValueError("틱 수는 0 이상이어야 합니다.")

    price = base_price
    for _ in range(ticks):
        step = krx_tick_size(price)
        price -= step
        if price < 1:
            return 1
    aligned = align_krx_price(price)
    return aligned if aligned >= 1 else 1


def align_krx_price(price: int) -> int:
    """KRX 호가단위 그리드에 맞춘 가격(내림)."""
    if price < 1:
        return 1
    tick = krx_tick_size(price)
    return (price // tick) * tick


def align_krx_price_up(price: int) -> int:
    """KRX 호가단위 그리드에 맞춘 가격(올림)."""
    if price < 1:
        return 1
    tick = krx_tick_size(price)
    up = -(-price // tick) * tick
    return up if krx_tick_size(up) == tick else align_krx_price(up)


def price_plus_ticks(base_price: int, ticks: int) -> int:
    """기준가에서 호가 단위를 ticks회 상향한 지정가."""
    if base_price <= 0:
        raise ValueError("기준 가격이 올바르지 않습니다.")
    if ticks < 0:
        raise ValueError("틱 수는 0 이상이어야 합니다.")

    price = base_price
    for _ in range(ticks):
        step = krx_tick_size(price)
        price += step
    return price
