"""kis sell y/n 승인 — message_handler 연동."""

from __future__ import annotations

from kis.kis_pending_sell import clear_pending, execute_pending, has_pending, pending_snapshot
from telegram.confirm_select import NO_INPUTS, YES_INPUTS, normalize_confirm_text, parse_selection, pick
from telegram.tel_send import send_message


def handle_kis_sell_confirmation(text: str, *, other_pending: bool = False) -> bool:
    if not has_pending():
        return False
    norm = normalize_confirm_text(text)
    if norm in NO_INPUTS:
        clear_pending()
        send_message("KIS 매도 대기를 취소했습니다.")
        return True
    if norm in YES_INPUTS and not other_pending:
        try:
            msg = execute_pending()
            send_message(f"KIS 매도 접수:\n{msg}")
        except Exception as exc:
            send_message(f"KIS 매도 실패: {exc}")
        return True
    sel = parse_selection(text, len(pending_snapshot()))
    if sel.kind == "pick":
        chosen, _ = pick(pending_snapshot(), sel)
        try:
            msg = execute_pending(chosen)
            send_message(f"KIS 매도 접수:\n{msg}")
        except Exception as exc:
            send_message(f"KIS 매도 실패: {exc}")
        return True
    if sel.kind == "invalid" and has_pending():
        send_message(f"{sel.error}\n(KIS 매도 대기 유지)")
        return True
    return False


def start_kis_auto_sell(query: str | None) -> str:
    from kis.kis_pending_sell import run_sell_diagnosis, set_pending
    from kis.kis_session import is_logged_in

    if not is_logged_in():
        return "kis login paper | kis login real"
    code = None
    if query:
        from kis.kis_symbol import resolve_symbol

        code = resolve_symbol(query)
    report, pending = run_sell_diagnosis(code)
    if pending:
        set_pending(pending)
    else:
        clear_pending()
    return report