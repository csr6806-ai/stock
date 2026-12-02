"""고도화 승인 대기 — y/n · 승인/취소."""

from __future__ import annotations

from telegram.confirm_select import NO_INPUTS, YES_INPUTS
from telegram.elevate_implementer import start_implementation_thread
from telegram.tel_send import send_message
from utils.elevate_state import clear_pending, get_pending, load_state


def _is_yes(text: str) -> bool:
    norm = text.strip().lower()
    return norm in YES_INPUTS or norm in ("승인", "ok", "ㅇㅋ")


def _is_no(text: str) -> bool:
    norm = text.strip().lower()
    return norm in NO_INPUTS or norm in ("취소", "거부", "skip")


def handle_elevate_confirmation(text: str) -> bool:
    proposal = get_pending()
    if not proposal:
        return False
    state = load_state()
    if state.get("running"):
        send_message("[고도화] 이미 개발 작업이 진행 중입니다. 완료 후 다시 확인해 주세요.")
        return True
    if _is_no(text):
        clear_pending(skip_reason="user_declined")
        send_message("[고도화] 이번 제안을 건너뜁니다. 다음 15분 슬롯에 다른 과제를 제안합니다.")
        return True
    if _is_yes(text):
        if not start_implementation_thread():
            send_message("[고도화] 승인 처리 실패 — 제안이 없습니다.")
            return True
        send_message("[고도화] 승인됨 · 설계·개발을 백그라운드에서 실행합니다.")
        return True
    return False