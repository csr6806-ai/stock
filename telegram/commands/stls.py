from trading.stoploss import start_stoploss, stop_stoploss


def handle_start_stls() -> str:
    return start_stoploss()


def handle_stop_stls() -> str:
    return stop_stoploss()
