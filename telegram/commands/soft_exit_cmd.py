"""watch real anal 소프트 청산 체크리스트 확인 (주문 없음)."""

from __future__ import annotations

from telegram.confirm_select import NO_INPUTS, YES_INPUTS, normalize_confirm_text, parse_selection, pick
from telegram.tel_send import send_message
from trading import external_exit_pending as soft


def handle_soft_exit_confirmation(text: str, *, other_pending: bool = False) -> bool:
    """True 면 이 입력은 여기서 소비."""
    if not soft.has_pending():
        return False
    norm = normalize_confirm_text(text)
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
        soft.clear_pending(record_ignore=True)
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
        # WR15: ack 직전 live freshness / TTL
        try:
            kept, fresh_notes = soft.filter_soft_exit_freshness(
                chosen,
                pending_created_at=pending.created_at,
            )
            if fresh_notes:
                send_message(
                    f"[{pending.account}] soft-exit freshness 스킵\n"
                    + "\n".join(f"* {n}" for n in fresh_notes[:12])
                )
            chosen = kept
        except Exception as exc:
            print(f"[soft-exit] freshness: {exc}", flush=True)
        if not chosen:
            send_message(f"[{pending.account}] 유효 soft-exit 항목이 없습니다 (freshness/STALE).")
            return True
        try:
            from trading.external_watch_state import record_soft_exit_acks
            from utils.settings import get_portfolio_advisor

            if bool(get_portfolio_advisor().get("soft_exit_ack_state", True)):
                record_soft_exit_acks(pending.account, chosen)
        except Exception as exc:
            print(f"[soft-exit] ack state: {exc}", flush=True)
        send_message(soft.format_ack(pending, chosen))
        return True
    return False
