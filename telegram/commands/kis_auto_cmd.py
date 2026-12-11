"""kis auto — buy / sell / list (한투)."""

from __future__ import annotations

import threading

from kis.kis_auto_buy import format_auto_buy_report, run_auto_buy
from kis.kis_session import KisSessionError, is_logged_in
from telegram.commands.auto_cmd import MIN_BUDGET, parse_amount, USAGE as KIWOOM_AUTO_USAGE
from telegram.commands.kis_sell_cmd import start_kis_auto_sell
from utils.settings import get_auto_buy_settings


def handle_kis_auto(command: str) -> str:
    if not is_logged_in():
        return "kis login paper | kis login real"
    parts = command.strip().lstrip("/").split()
    sub = parts[1].lower() if len(parts) > 1 else ""
    if sub == "buy":
        if len(parts) < 3:
            return (
                "kis auto buy {금액} [조건seq]\n"
                "  모의+조건: kis watch buy {금액} · 실전 조건: kis login real 후 조건번호"
            )
        budget = parse_amount(parts[2])
        if budget is None or budget < MIN_BUDGET:
            return f"금액 {MIN_BUDGET:,}원 이상"
        cfg = get_auto_buy_settings()
        raw = parts[3] if len(parts) > 3 else cfg["cond_seq"]
        try:
            from api.condition_catalog import parse_cond_seq_list

            seq = ",".join(parse_cond_seq_list(raw))
        except ValueError as exc:
            return f"{exc}"

        def _job() -> None:
            from telegram.tel_send import send_message

            try:
                res = run_auto_buy(budget, seq)
                send_message(format_auto_buy_report(res))
            except KisSessionError as exc:
                send_message(f"KIS auto buy 취소: {exc}")
            except Exception as exc:
                send_message(f"KIS auto buy 오류(가드 Fail-safe): {exc}")

        threading.Thread(target=_job, daemon=True).start()
        return (
            f"KIS auto buy 시작 — 예산 {budget:,}원 · 조건 {seq} "
            "(entry_guard·portfolio_risk 적용)"
        )
    if sub == "sell":
        q = parts[2] if len(parts) == 3 else None
        return start_kis_auto_sell(q)
    if sub == "list" and len(parts) == 2:
        return "[KIS] auto_stop·손절 감시는 키움 auto list 와 공유하지 않습니다."
    return KIWOOM_AUTO_USAGE.replace("auto ", "kis auto ")