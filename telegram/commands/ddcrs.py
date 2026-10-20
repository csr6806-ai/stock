from trading.dead_cross import start_dead_cross_monitor, stop_dead_cross_monitor


def handle_start_ddcrs() -> str:
    return start_dead_cross_monitor()


def handle_stop_ddcrs() -> str:
    return stop_dead_cross_monitor()
