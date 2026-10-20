from utils.settings import format_rate, set_stop_loss_rate


def handle_slr(value_raw: str) -> str:
    rate = set_stop_loss_rate(value_raw)
    if rate is None:
        return "숫자로 입력해 주세요. (예: slr 10)"
    return f"손절 기준이 {format_rate(rate)}%로 설정되었습니다."
