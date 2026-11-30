"""kis 매도 y/n 승인 대기 (키움 auto sell 흐름)."""

from __future__ import annotations

import time
from dataclasses import dataclass

from kis.kis_adapter import to_standard_portfolio
from kis.kis_account import inquire_balance_all
from kis.kis_order import order_cash_sell
from kis.kis_session import KisSessionError
from kis.kis_total import score_stock_kis
from trading.smart_score import NEUTRAL_MIN

_pending: list["KisPendingSell"] = []
_expired_at: float = 0


@dataclass
class KisPendingSell:
    code: str
    name: str
    held_qty: int
    sell_qty: int
    score: int
    label: str


def has_pending() -> bool:
    if _expired_at and time.time() > _expired_at:
        clear_pending()
        return False
    return bool(_pending)


def pending_snapshot() -> list[KisPendingSell]:
    return list(_pending)


def clear_pending() -> None:
    global _pending, _expired_at
    _pending = []
    _expired_at = 0


def set_pending(items: list[KisPendingSell], *, ttl_sec: int = 300) -> None:
    global _pending, _expired_at
    _pending = items
    _expired_at = time.time() + ttl_sec if items else 0


def _sell_qty(score: int, held: int) -> int:
    if score < 20:
        return held
    if score < NEUTRAL_MIN:
        return max(held * 2 // 3, 1)
    if score < 50:
        return max(held // 3, 1)
    return 0


def run_sell_diagnosis(code: str | None = None) -> tuple[str, list[KisPendingSell]]:
    raw = inquire_balance_all()
    pf = to_standard_portfolio(raw)
    pending: list[KisPendingSell] = []
    lines: list[str] = [
        "====================",
        "[1] 한투 매도 진단 (smart_score·종합점수)",
        "====================",
    ]
    for pos in sorted(pf.positions.values(), key=lambda p: p.evaluation, reverse=True):
        if code and pos.code != code.zfill(6):
            continue
        scored = score_stock_kis(pos.code, pos.name)
        if isinstance(scored, str):
            lines.append(f"* {pos.name} — 분석 실패: {scored}")
            continue
        total = scored.total
        sq = _sell_qty(total, pos.qty)
        lines.append(f"* {pos.name} — 종합 {total}점 · 보유 {pos.qty:,}주")
        if sq > 0:
            pending.append(
                KisPendingSell(
                    pos.code,
                    pos.name,
                    pos.qty,
                    sq,
                    total,
                    f"{sq:,}주 매도 제안",
                )
            )
            lines.append(f"  → y 승인 시 {sq:,}주 시장가 매도")
    if not pending:
        lines.append("> 매도 대상 없음 (점수 양호)")
        return "\n".join(lines), []
    lines.append("\n승인: y/yes · 취소: n/no · 번호(1,2): 선택 매도")
    return "\n".join(lines), pending


def execute_pending(targets: list[KisPendingSell] | None = None) -> str:
    if not _pending and targets is None:
        raise KisSessionError("대기 중인 매도 없음")
    work = targets if targets is not None else list(_pending)
    clear_pending()
    msgs: list[str] = []
    for t in work:
        try:
            res = order_cash_sell(t.code, min(t.sell_qty, t.held_qty))
            msgs.append(f"{t.name}: {res.qty:,}주 주문 {res.order_no}")
        except KisSessionError as exc:
            msgs.append(f"{t.name}: 실패 — {exc}")
        time.sleep(1.1)
    return "\n".join(msgs) or "매도 없음"