from utils.settings import format_rate, set_take_profit_rate


def handle_tpr(value_raw: str) -> str:
    rate = set_take_profit_rate(value_raw)
    if rate is None:
        return "숫자로 입력해 주세요. (예: tpr 5)"
    return f"익절 기준이 {format_rate(rate)}%로 설정되었습니다."
