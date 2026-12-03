"""kis watch — 로컬 관심종목 + 한투 API (키움 HTS 그룹 제외).

recm/analyze/buy 는 키움 watch 와 같은 4조건 게이트 + watchlist.min_score 를 쓴다.
(조건·채점: 키움 로그인 시 하이브리드 / 아니면 한투 일봉+KIS 종합점수)
"""

from __future__ import annotations

import threading

from kis.kis_pending_sell import run_sell_diagnosis, set_pending
from kis.kis_quote import inquire_price
from kis.kis_session import KisSessionError, is_logged_in
from kis.kis_symbol import resolve_symbol
from kis.kis_watch_buy import format_kis_watch_buy_report, run_kis_watch_buy
from kis.kis_watch_screen import format_kis_watch_analyze, format_kis_watch_recm, screen_watchlist_kis
from telegram.commands.auto_cmd import MIN_BUDGET, parse_amount
from trading.report_format import section_title
from trading.watchlist_manager import manager as watchlist
from utils.stock_lookup import lookup_stock_name


def _gate() -> str | None:
    if not is_logged_in():
        return "kis login paper | kis login real"
    return None


def handle_kis_watch(command: str) -> str:
    text = command.strip().lstrip("/")
    if not text.lower().startswith("watch"):
        return "내부 오류"
    rest = text[5:].strip()
    parts = rest.split()
    sub = parts[0].lower() if parts else ""
    arg = " ".join(parts[1:]) if len(parts) > 1 else ""

    if sub == "real":
        from telegram.commands.kis_watch_real_cmd import handle_kis_watch_real

        return handle_kis_watch_real(arg)
    if sub == "list" or (sub == "" and not parts):
        return _list()
    if sub == "add" and arg:
        return _add(arg)
    if sub in ("del", "remove") and arg:
        return _del(arg)
    if sub == "clear":
        watchlist.clear()
        return "관심종목을 비웠습니다."
    if sub == "recm":
        return _recm()
    if sub == "analyze":
        return _analyze()
    if sub == "buy" and arg:
        return _buy(arg)
    if sub == "sell":
        return _sell_diag(arg or None)
    return (
        "kis watch — add/del/list/clear/recm/analyze/buy/sell/real\n"
        "  kis watch recm/buy — 키움 watch 와 동일 관심종목 4조건 게이트 + watchlist.min_score\n"
        "  kis watch real 한투|삼증 — 타사 잔고 (한투 시세·KIS 채점)\n"
        "  (영웅문 groups/import 는 키움 watch 사용)"
    )


def _list() -> str:
    items = watchlist.items()
    if not items:
        return "관심종목이 비어 있습니다. kis watch add {코드}"
    lines = [*section_title(1, f"관심종목 {len(items)}")]
    for it in items:
        try:
            pr = inquire_price(it.code)
            px = int(str((pr.get("output") or {}).get("stck_prpr") or "0").replace(",", "") or 0)
            lines.append(f"* {it.name or it.code} ({it.code}) — {px:,}원")
        except KisSessionError:
            lines.append(f"* {it.name or it.code} ({it.code}) — 시세 조회 실패")
    return "\n".join(lines)


def _add(arg: str) -> str:
    codes = []
    for tok in arg.split(","):
        try:
            codes.append(resolve_symbol(tok.strip()))
        except KisSessionError as exc:
            return str(exc)
    added = []
    for c in codes:
        nm = lookup_stock_name(c) or c
        watchlist.add(c, nm)
        added.append(nm)
    return f"추가: {', '.join(added)}"


def _del(arg: str) -> str:
    try:
        c = resolve_symbol(arg.split(",")[0].strip())
    except KisSessionError as exc:
        return str(exc)
    watchlist.remove(c)
    return f"삭제: {c}"


def _recm() -> str:
    err = _gate()
    if err:
        return err
    items = watchlist.items()
    if not items:
        return "관심종목이 비어 있습니다."

    def _job() -> None:
        from telegram.tel_send import send_message

        try:
            screen = screen_watchlist_kis(items, include_all=False, progress=send_message)
            send_message(format_kis_watch_recm(screen))
        except Exception as exc:
            send_message(f"kis watch recm 실패: {exc}")

    threading.Thread(target=_job, daemon=True).start()
    return f"kis watch recm 시작 — 관심종목 {len(items)} (키움과 동일 4조건 게이트)"


def _analyze() -> str:
    err = _gate()
    if err:
        return err
    items = watchlist.items()
    if not items:
        return "관심종목이 비어 있습니다."

    def _job() -> None:
        from telegram.tel_send import send_message

        try:
            screen = screen_watchlist_kis(items, include_all=True, progress=send_message)
            send_message(format_kis_watch_analyze(screen))
        except Exception as exc:
            send_message(f"kis watch analyze 실패: {exc}")

    threading.Thread(target=_job, daemon=True).start()
    return f"kis watch analyze 시작 — {len(items)}종목 (조건 미통과 포함)"


def _buy(arg: str) -> str:
    err = _gate()
    if err:
        return err
    budget = parse_amount(arg.split()[0])
    if budget is None or budget < MIN_BUDGET:
        return f"예산 {MIN_BUDGET:,}원 이상"
    items = watchlist.items()
    if not items:
        return "관심종목이 비어 있습니다."

    def _job() -> None:
        from telegram.tel_send import send_message

        try:
            res = run_kis_watch_buy(budget, items, progress=send_message)
            send_message(format_kis_watch_buy_report(res))
        except KisSessionError as exc:
            send_message(f"KIS watch buy 취소: {exc}")
        except Exception as exc:
            send_message(f"KIS watch buy 실패: {exc}")

    threading.Thread(target=_job, daemon=True).start()
    return (
        f"kis watch buy 시작 — 예산 {budget:,}원 · 종목 {len(items)}개\n"
        "* 게이트: 키움 watch 동일 4조건 + watchlist.min_score (auto_buy.min_score 미사용)"
    )


def _sell_diag(code: str | None) -> str:
    err = _gate()
    if err:
        return err
    try:
        c = resolve_symbol(code) if code else None
    except KisSessionError as exc:
        return str(exc)
    report, pending = run_sell_diagnosis(c)
    if pending:
        set_pending(pending)
    return report
