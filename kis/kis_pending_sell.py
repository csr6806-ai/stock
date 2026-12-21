"""kis 매도 y/n 승인 대기 (키움 auto sell 흐름)."""

from __future__ import annotations

import threading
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
_pending_lock = threading.RLock()
_ORDER_DELAY_SEC = 1.1


@dataclass
class KisPendingSell:
    code: str
    name: str
    held_qty: int
    sell_qty: int
    score: int
    label: str


def _purge_if_expired_locked(now: float) -> bool:
    global _pending, _expired_at
    if _expired_at > 0 and now > _expired_at:
        _pending = []
        _expired_at = 0.0
        return True
    return False


def has_pending() -> bool:
    with _pending_lock:
        _purge_if_expired_locked(time.time())
        return bool(_pending)


def pending_snapshot() -> list[KisPendingSell]:
    with _pending_lock:
        _purge_if_expired_locked(time.time())
        return list(_pending)


def clear_pending() -> None:
    global _pending, _expired_at
    with _pending_lock:
        _pending = []
        _expired_at = 0.0


def set_pending(items: list[KisPendingSell], *, ttl_sec: int = 300) -> None:
    global _pending, _expired_at
    try:
        ttl = max(0, int(ttl_sec))
    except (TypeError, ValueError):
        ttl = 300
    copied = list(items or [])
    with _pending_lock:
        _pending = copied
        _expired_at = time.time() + ttl if copied and ttl > 0 else 0.0


def _sell_qty(score: int, held: int) -> int:
    if held <= 0:
        return 0
    if score < 20:
        return held
    if score < NEUTRAL_MIN:
        return min(held, max(held * 2 // 3, 1))
    if score < 50:
        return min(held, max(held // 3, 1))
    return 0


def _norm_code(code: str | None) -> str | None:
    if code is None:
        return None
    text = str(code).strip()
    if not text:
        return None
    digits = "".join(ch for ch in text if ch.isdigit())
    return (digits or text).zfill(6)


def run_sell_diagnosis(code: str | None = None) -> tuple[str, list[KisPendingSell]]:
    started = time.monotonic()
    lines: list[str] = [
        "[1] 한투 매도 진단 (smart_score·종합점수)",
        "====================",
    ]
    try:
        raw = inquire_balance_all()
        pf = to_standard_portfolio(raw)
    except Exception as exc:
        elapsed = time.monotonic() - started
        lines.append(f"* 잔고 조회 실패: {exc}")
        lines.append(f"> 요약: 진단 0건 / 매도 제안 0건 / 실패 1건 (소요 {elapsed:.2f}s)")
        return "\n".join(lines), []

    want = _norm_code(code)
    pending: list[KisPendingSell] = []
    diagnosed = 0
    failed = 0
    positions = getattr(pf, "positions", {}) or {}
    for pos in sorted(positions.values(), key=lambda p: getattr(p, "evaluation", 0), reverse=True):
        if int(getattr(pos, "qty", 0) or 0) <= 0:
            continue
        if want and str(getattr(pos, "code", "")).zfill(6) != want:
            continue
        diagnosed += 1
        try:
            scored = score_stock_kis(pos.code, pos.name)
        except Exception as exc:
            failed += 1
            lines.append(f"* {pos.name}({pos.code}) - 분석 실패: {exc}")
            continue
        if isinstance(scored, str):
            failed += 1
            lines.append(f"* {pos.name}({pos.code}) - 분석 실패: {scored}")
            continue
        total = scored.total
        sq = _sell_qty(total, pos.qty)
        lines.append(f"* {pos.name}({pos.code}) - 종합 {total}점 / 보유 {pos.qty}주")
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
            lines.append(f"  - 제안: y 승인 시 {sq}주 시장가 매도")
    elapsed = time.monotonic() - started
    if not pending:
        lines.append("> 매도 대상 없음 (점수 양호)")
    lines.append(
        f"> 요약: 진단 {diagnosed}건 / 매도 제안 {len(pending)}건 / 실패 {failed}건 (소요 {elapsed:.2f}s)"
    )
    if pending:
        lines.append("승인: y/yes / 취소: n/no / 번호(1,2): 선택 매도")
    return "\n".join(lines), pending


def execute_pending(targets: list[KisPendingSell] | None = None) -> str:
    global _pending, _expired_at
    if targets is not None and len(targets) == 0:
        return "매도 없음"

    with _pending_lock:
        _purge_if_expired_locked(time.time())
        if targets is None:
            if not _pending:
                raise KisSessionError("대기 중인 매도 없음")
            work = list(_pending)
            _pending = []
            _expired_at = 0.0
        else:
            work = list(targets)
            chosen = {str(t.code) for t in work}
            _pending = [item for item in _pending if str(item.code) not in chosen]
            if not _pending:
                _expired_at = 0.0

    lines = ["[1] 한투 매도 실행 결과", "===================="]
    ok = fail = skip = 0
    for idx, t in enumerate(work):
        try:
            qty = min(int(t.sell_qty), int(t.held_qty))
        except (TypeError, ValueError):
            qty = 0
        if qty <= 0:
            skip += 1
            lines.append(f"* {t.name}: 스킵 (유효 수량 없음)")
        else:
            try:
                res = order_cash_sell(t.code, qty)
                ok += 1
                lines.append(f"* {t.name}: {res.qty}주 주문 {res.order_no}")
            except Exception as exc:
                fail += 1
                lines.append(f"* {t.name}: 실패 - {exc}")
        if idx < len(work) - 1:
            time.sleep(_ORDER_DELAY_SEC)
    lines.append(f"> 요약: 성공 {ok}건 / 실패 {fail}건 / 스킵 {skip}건")
    return "\n".join(lines) if work else "매도 없음"
