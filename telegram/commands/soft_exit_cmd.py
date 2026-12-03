"""watch real anal 소프트 청산 체크리스트 확인 (주문 없음)."""

from __future__ import annotations

from telegram.confirm_select import NO_INPUTS, YES_INPUTS, parse_selection, pick
from telegram.tel_send import send_message
from trading import external_exit_pending as soft


def handle_soft_exit_confirmation(text: str, *, other_pending: bool = False) -> bool:
    """True 면 이 입력은 여기서 소비."""
    if not soft.has_pending():
        return False
    norm = text.strip().lower()
    snap = soft.pending_snapshot()
    if snap is None:
        return False
    sel = parse_selection(text, len(snap.items))
    if sel.kind == "invalid":
        # y/n/번호가 아니면 다른 핸들러에 넘김 (단, 대기 유지)
        if norm not in YES_INPUTS and norm not in NO_INPUTS and not text.strip()[:1].isdigit():
            return False
        send_message(f"{sel.error} (소프트 청산 체크리스트 유지)")
        return True
    if sel.kind == "cancel":
        soft.clear_pending()
        send_message(f"[{snap.account}] 소프트 청산 체크리스트를 취소했습니다.")
        return True
    if sel.kind in ("all", "pick"):
        pending = soft.take_pending()
        if pending is None:
            send_message("소프트 청산 체크리스트가 만료됐습니다.")
            return True
        chosen, _rest = pick(pending.items, sel)
        if not chosen:
            send_message("선택한 항목이 없습니다.")
            return True
        send_message(soft.format_ack(pending, chosen))
        return True
    return False
