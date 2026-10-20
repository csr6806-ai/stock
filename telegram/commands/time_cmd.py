"""time {초} cancel | time {초} market — 매수 후 미체결 처리."""

from utils.settings import get_buy_time_settings, set_buy_time_cancel, set_buy_time_market


def handle_time_cancel(seconds_raw: str) -> str:
    result = set_buy_time_cancel(seconds_raw)
    if result is None:
        return "초는 0 이상의 정수로 입력해 주세요. (예: time 30 cancel, time 0 cancel)"
    sec, mode = result
    if mode == "off":
        return "매수 체결 대기 기능을 비활성화했습니다."
    return f"설정: 매수 후 {sec}초 미체결 시 주문 취소 (time {sec} cancel)"


def handle_time_market(seconds_raw: str) -> str:
    result = set_buy_time_market(seconds_raw)
    if result is None:
        return "초는 0 이상의 정수로 입력해 주세요. (예: time 30 market, time 0 market)"
    sec, mode = result
    if mode == "off":
        return "매수 체결 대기 기능을 비활성화했습니다."
    return (
        f"설정: 매수 후 {sec}초 미체결 시 호가 1틱씩 상향 재주문, "
        f"현재가 도달 시 시장가 ({sec}초마다 반복)"
    )


def handle_time_command(command: str) -> str | None:
    parts = command.strip().split()
    if len(parts) != 3 or parts[0].lower() != "time":
        return None
    kind = parts[2].lower()
    if kind == "cancel":
        return handle_time_cancel(parts[1])
    if kind == "market":
        return handle_time_market(parts[1])
    return (
        "사용법:\n"
        "  time {초} cancel — 미체결 시 취소 (0 이면 비활성)\n"
        "  time {초} market — 미체결 시 호가 상향 후 시장가까지"
    )
