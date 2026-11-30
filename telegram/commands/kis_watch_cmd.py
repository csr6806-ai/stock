"""kis watch — 로컬 관심종목 + 한투 API (키움 HTS 그룹 제외)."""

from __future__ import annotations

import threading

from kis.kis_auto_buy import format_auto_buy_report, run_auto_buy
from kis.kis_quote import inquire_price
from kis.kis_session import KisSessionError, is_logged_in
from kis.kis_stock_score import evaluate_stock_kis
from kis.kis_total import score_stock_kis
from telegram.commands.auto_cmd import MIN_BUDGET, parse_amount
from kis.kis_pending_sell import run_sell_diagnosis, set_pending
from trading.watchlist_manager import manager as watchlist
from trading.report_format import section_title
from utils.stock_lookup import lookup_stock_name
from kis.kis_symbol import resolve_symbol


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
    rows = []
    for it in items:
        sc = evaluate_stock_kis(it.code, it.name or "")
        if sc.scored:
            rows.append((sc.name, sc.total))
    rows.sort(key=lambda x: x[1], reverse=True)
    lines = [*section_title(1, "kis watch recm (차트 4항목)")]
    for i, (nm, pt) in enumerate(rows[:10], 1):
        lines.append(f"{i}. {nm} — {pt}점")
    return "\n".join(lines) if rows else "채점 가능 종목 없음"


def _analyze() -> str:
    err = _gate()
    if err:
        return err
    lines = [*section_title(1, "kis watch analyze")]
    for it in watchlist.items():
        scored = score_stock_kis(it.code, it.name or "")
        if isinstance(scored, str):
            lines.append(f"* {it.code} — {scored}")
        else:
            lines.append(f"* {scored.data.label} — 종합 {scored.total}점")
    return "\n".join(lines)


def _buy(arg: str) -> str:
    err = _gate()
    if err:
        return err
    budget = parse_amount(arg.split()[0])
    if budget is None or budget < MIN_BUDGET:
        return f"예산 {MIN_BUDGET:,}원 이상"
    codes = [it.code for it in watchlist.items()]
    if not codes:
        return "관심종목이 비어 있습니다."

    def _job() -> None:
        from telegram.tel_send import send_message

        try:
            res = run_auto_buy(budget, "watch", codes=codes)
            send_message(format_auto_buy_report(res))
        except KisSessionError as exc:
            send_message(f"KIS watch buy 취소: {exc}")

    threading.Thread(target=_job, daemon=True).start()
    return f"kis watch buy 시작 — 예산 {budget:,}원 · 종목 {len(codes)}개"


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