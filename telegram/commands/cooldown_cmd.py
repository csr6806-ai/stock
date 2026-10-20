from utils.settings import format_rate, set_sell_cooldown_hours


def handle_cooldown(hours_raw: str) -> str:
    result = set_sell_cooldown_hours(hours_raw)
    if result is None:
        return (
            "시간은 0 이상의 숫자로 입력해 주세요.\n"
            "예: cooldown 24 (매도 후 24시간), cooldown 0 (제한 없음)"
        )
    if result <= 0:
        return "매도 후 재매수 쿨다운을 해제했습니다. (cooldown 0)"
    h = format_rate(result) if result != int(result) else str(int(result))
    return f"매도 후 {h}시간 동안 해당 종목 재매수를 막도록 설정했습니다."
