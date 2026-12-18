from datetime import datetime

from utils.reservations import (
    add_reservation,
    list_reservations,
    remove_all_reservations,
    remove_reservation,
    update_reservation_time,
)

_BLOCKED_PREFIXES = ("rsv ", "power off", "restart", "/restart", "halt", "unhalt")


def _parse_time(time_str: str) -> str | None:
    try:
        return datetime.strptime(time_str.strip(), "%H:%M").strftime("%H:%M")
    except ValueError:
        return None


def _validate_command(command: str) -> str | None:
    command = command.strip()
    if not command:
        return "예약할 명령어를 입력해 주세요."

    if command.lower().startswith(_BLOCKED_PREFIXES):
        return "rsv, power off, restart, halt, unhalt 명령은 예약할 수 없습니다."

    return None


def _add_reservation(time_raw: str, command: str, *, once: bool) -> str:
    time_str = _parse_time(time_raw)
    if not time_str:
        return (
            "시간 형식이 올바르지 않습니다. "
            "24시간제 HH:MM 형식으로 입력하세요. "
            f"(예: rsv {'once ' if once else ''}10:00 buy 005930 5)"
        )

    error = _validate_command(command)
    if error:
        return error

    command = command.strip()
    reservation_id, _, _ = add_reservation(time_str, command, once=once)
    schedule = "1회" if once else "평일"
    return (
        f"예약 등록 완료 (#{reservation_id})\n"
        f"시간: {time_str} ({schedule})\n"
        f"명령: {command}"
    )


def handle_rsv_add(time_raw: str, command: str) -> str:
    return _add_reservation(time_raw, command, once=False)


def handle_rsv_add_once(time_raw: str, command: str) -> str:
    return _add_reservation(time_raw, command, once=True)


def handle_rsv_list() -> str:
    items = list_reservations()
    lines = ["=== 예약 명령 ==="]

    if not items:
        lines.append("(예약 없음)")
        return "\n".join(lines)

    for item in items:
        schedule = "1회" if item.get("once") else "평일"
        lines.append(f"{item['id']}. {item['time']} - {item['command']} ({schedule})")

    return "\n".join(lines)


def handle_rsv_time(reservation_id_raw: str, time_raw: str) -> str:
    try:
        reservation_id = int(reservation_id_raw.strip())
    except ValueError:
        return "일련번호는 정수로 입력해 주세요. (예: rsv time 1 10:30)"

    time_str = _parse_time(time_raw)
    if not time_str:
        return (
            "시간 형식이 올바르지 않습니다. "
            "24시간제 HH:MM 형식으로 입력하세요. (예: rsv time 1 10:30)"
        )

    ok, old_time, new_time = update_reservation_time(reservation_id, time_str)
    if not ok:
        return f"예약 #{reservation_id}을(를) 찾을 수 없습니다."

    try:
        from telegram.reservation_scheduler import clear_executed_today

        clear_executed_today(reservation_id)
    except Exception:
        pass

    return (
        f"예약 #{reservation_id} 시각 변경 완료\n"
        f"변경: {old_time or '(없음)'} -> {new_time}"
    )


def handle_rsv_remove(reservation_id_raw: str) -> str:
    try:
        reservation_id = int(reservation_id_raw.strip())
    except ValueError:
        return "일련번호는 정수로 입력해 주세요. (예: rsv remove 1)"

    if remove_reservation(reservation_id):
        return f"예약 #{reservation_id} 삭제 완료"

    return f"예약 #{reservation_id}을(를) 찾을 수 없습니다."


def handle_rsv_remove_all() -> str:
    count = remove_all_reservations()
    if count == 0:
        return "삭제할 예약이 없습니다."
    return f"예약 {count}건 전체 삭제 완료"
