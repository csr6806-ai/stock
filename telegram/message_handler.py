"""텔레그램 텍스트 수신 → 명령 실행 / 자연어 변환 / 확인(y)."""

from __future__ import annotations

from telegram.commands.dispatch import dispatch_message
from telegram.commands.buy import handle_buy_confirmation
from telegram.commands.panic_cmd import handle_panic_confirmation
from telegram.elevate_confirm import handle_elevate_confirmation
from telegram.commands.kis_sell_cmd import handle_kis_sell_confirmation
from telegram.commands.sell_cmd import handle_sell_confirmation
from telegram.commands.hygiene_cmd import handle_hygiene_confirmation
from telegram.commands.soft_exit_cmd import handle_soft_exit_confirmation
from telegram.confirm_select import parse_selection, pick
from telegram.nl_command import (
    clear_pending_commands,
    format_confirmation_prompt,
    get_pending_commands,
    is_execute_confirmation,
    natural_language_to_commands,
    set_pending_commands,
)
from telegram.tel_send import send_message


def handle_incoming_text(text: str) -> None:
    pending = get_pending_commands()
    if handle_elevate_confirmation(text):
        return
    if handle_panic_confirmation(text):
        return
    if handle_soft_exit_confirmation(text, other_pending=pending is not None):
        return
    if handle_hygiene_confirmation(text, other_pending=pending is not None):
        return
    if handle_kis_sell_confirmation(text, other_pending=pending is not None):
        return
    if handle_buy_confirmation(text):
        return
    if handle_sell_confirmation(text, other_pending=pending is not None):
        return
    if pending is not None:
        sel = parse_selection(text, len(pending))
        if sel.kind == "invalid":
            send_message(f"{sel.error} (실행 대기는 유지됩니다)")
            return
        clear_pending_commands()
        if sel.kind in ("all", "pick") or is_execute_confirmation(text):
            chosen = pick(pending, sel)[0] if sel.kind == "pick" else pending
            reply = dispatch_message("\n".join(chosen))
            if reply is None:
                send_message("명령 실행 결과가 없습니다.")
            elif reply:
                send_message(reply)
        else:
            send_message("명령 실행을 취소했습니다.")
        return

    reply = dispatch_message(text)
    if reply is not None:
        if reply:  # 빈 문자열 = 핸들러가 직접 전송함 (임시 메시지 → 수정 방식)
            send_message(reply)
        return

    commands, error = natural_language_to_commands(text)
    if error:
        send_message(error)
        return

    if not commands:
        send_message(
            "요청을 프로그램 명령으로 바꿀 수 없습니다.\n"
            "command_guide.md에 있는 명령 형식으로 다시 요청해 주세요.",
        )
        return

    set_pending_commands(commands, text)
    prompt = format_confirmation_prompt(commands, text)
    send_message(prompt)
