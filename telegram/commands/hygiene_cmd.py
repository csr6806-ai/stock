"""watch hygiene PRUNE 승인 (관심종목 삭제만 · 주문 없음).

결과 서식은 trading.watchlist_hygiene.format_hygiene —
분석 모드(AI / rule-fallback)·보호 제외·PRUNE 목록 포함.
"""

from __future__ import annotations

from telegram.confirm_select import NO_INPUTS, YES_INPUTS, normalize_confirm_text, parse_selection, pick
from telegram.tel_send import send_message
from trading import watchlist_hygiene as hy


def handle_hygiene_confirmation(text: str, *, other_pending: bool = False) -> bool:
    if not hy.has_prune_pending():
        return False
    snap = hy.pending_prunes()
    if snap is None:
        return False
    norm = normalize_confirm_text(text)
    sel = parse_selection(text, len(snap.prunes))
    if sel.kind == "invalid":
        if norm not in YES_INPUTS and norm not in NO_INPUTS and not text.strip()[:1].isdigit():
            return False
        send_message(f"{sel.error} (hygiene PRUNE 대기 유지)")
        return True
    if sel.kind == "cancel":
        hy.clear_prune_pending()
        send_message("watch hygiene PRUNE 을 취소했습니다.")
        return True
    if sel.kind in ("all", "pick"):
        pending = hy.take_prune_pending()
        if pending is None:
            send_message("hygiene PRUNE 대기가 만료됐습니다.")
            return True
        chosen, _ = pick(pending.prunes, sel)
        if not chosen:
            send_message("선택한 PRUNE 이 없습니다.")
            return True
        removed = hy.apply_prunes(pending.group, chosen)
        send_message(
            f"watch hygiene 삭제 {len(removed)}종목"
            + (f": {', '.join(removed)}" if removed else " (이미 없음 · 보호 종목 제외)")
        )
        return True
    return False
