import threading
from datetime import datetime

from telegram.tel_send import send_message
from utils.reservations import list_reservations, remove_reservation
from utils.schedule_status import record_scheduler_heartbeat, run_recorded_job

stop_event = threading.Event()
_executed_today: dict[int, str] = {}
_scheduler_thread: threading.Thread | None = None


def _execute_reservation(reservation: dict) -> None:
    from telegram.commands.dispatch import dispatch_command

    reservation_id = reservation["id"]
    time_str = reservation["time"]
    command = reservation["command"]

    notice = f"[예약 실행 #{reservation_id} {time_str}] {command}"
    print(notice)
    send_message(notice)

    result = dispatch_command(command)
    if result:
        send_message(result)
        print(f"예약 #{reservation_id} 결과: {result}")


def _is_weekday(now: datetime) -> bool:
    return now.weekday() < 5


def run_reservation_scheduler() -> None:
    print("예약 명령 스케줄러 시작")
    while not stop_event.is_set():
        record_scheduler_heartbeat("reservation")
        now = datetime.now()
        try:
            _run_due(now)
        except Exception as exc:
            print(f"[reservation] 예약 점검 중 오류 (계속): {exc!r}", flush=True)
        seconds_to_next_minute = 60 - now.second
        if stop_event.wait(timeout=max(seconds_to_next_minute, 1)):
            break


def _run_due(now: datetime) -> None:
    """이번 분에 실행할 예약을 실행. 예약 하나가 실패해도 나머지는 계속."""
    today = now.strftime("%Y-%m-%d")
    current_time = now.strftime("%H:%M")
    is_weekday = _is_weekday(now)
    to_remove: list[int] = []

    for reservation in list_reservations():
        reservation_id = reservation["id"]
        is_once = reservation.get("once", False)

        if not is_once and not is_weekday:
            continue
        if reservation["time"] != current_time:
            continue
        if _executed_today.get(reservation_id) == today:
            continue

        _executed_today[reservation_id] = today
        try:
            run_recorded_job(
                "rsv",
                _execute_reservation,
                reservation,
                scheduler="reservation",
                slot=str(reservation.get("time") or current_time),
            )
        except Exception as exc:
            print(f"[reservation] 예약 #{reservation_id} 실행 실패: {exc!r}", flush=True)

        if is_once:
            to_remove.append(reservation_id)

    for reservation_id in to_remove:
        remove_reservation(reservation_id)

    if not is_weekday:
        _executed_today.clear()


def start_scheduler() -> None:
    global _scheduler_thread
    if _scheduler_thread is not None and _scheduler_thread.is_alive():
        return

    stop_event.clear()
    _scheduler_thread = threading.Thread(
        target=run_reservation_scheduler,
        daemon=True,
    )
    _scheduler_thread.start()


def clear_executed_today(reservation_id: int) -> None:
    _executed_today.pop(reservation_id, None)


def stop_scheduler() -> None:
    stop_event.set()
