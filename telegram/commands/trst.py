from trading.trailing_stop import start_trailing_stop, stop_trailing_stop
from utils.settings import format_rate, set_trailing_stop


def handle_start_trst() -> str:
    return start_trailing_stop()


def handle_stop_trst() -> str:
    return stop_trailing_stop()


def handle_trst(drawdown_raw: str, min_profit_raw: str) -> str:
    result = set_trailing_stop(drawdown_raw, min_profit_raw)
    if result is None:
        return (
            "숫자로 입력해 주세요. (고점대비 하락률 > 0, 최소발동 수익률 >= 0)\n"
            "예: trst 3.5 5"
        )

    drawdown, min_profit = result
    return (
        "트레일링 스탑 대체값을 저장했습니다. 실제 감시는 ATR 기준이고, ATR을 못 구할 때만 아래 값을 씁니다.\n"
        f"고점대비 하락률: {format_rate(drawdown)}%\n"
        f"최소 발동 수익률: {format_rate(min_profit)}%"
    )
