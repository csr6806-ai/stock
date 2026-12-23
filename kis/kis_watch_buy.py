"""kis watch buy — 관심종목 게이트 + 공통 entry_guard/portfolio_risk + 한투 현금 주문."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from kis.kis_account import inquire_balance_all, _int
from kis.kis_adapter import build_guard_snapshot, load_kis_portfolio
from kis.kis_buy_guards import evaluate_kis_buy_gates, note_entry_success, try_markets
from kis.kis_order import inquire_psbl_buy_qty, order_cash_buy
from kis.kis_quote import inquire_price
from kis.kis_session import KisSessionError
from kis.kis_watch_screen import KisWatchScreen, screen_watchlist_kis
from trading.report_format import SEP
from trading.signal_log import record_buy_decisions
from trading.watchlist_manager import WatchItem
from utils.settings import get_auto_buy_settings, get_kis, get_watch_settings


@dataclass
class KisWatchBuyCand:
    code: str
    name: str
    score: int
    qty: int = 0
    price: int = 0
    ord_no: str = ""
    skip: str = ""
    error: str = ""
    guard_status: str = ""
    guard_detail: str = ""
    scale: float = 1.0
    rr: float | None = None

    @property
    def ordered(self) -> bool:
        return bool(self.ord_no) and not self.error

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})" if self.name else self.code


@dataclass
class KisWatchBuyResult:
    budget: int
    deposit: int
    min_score: int
    screen: KisWatchScreen
    ranked: list[KisWatchBuyCand] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)


def _deposit() -> int:
    raw = inquire_balance_all()
    out2 = raw.get("output2")
    if isinstance(out2, list):
        out2 = out2[0] if out2 else {}
    if not isinstance(out2, dict):
        out2 = {}
    return _int(out2.get("nxdy_excc_amt") or out2.get("dnca_tot_amt"))


def run_kis_watch_buy(
    budget: int,
    items: list[WatchItem],
    progress: Callable[[str], None] | None = None,
) -> KisWatchBuyResult:
    if budget < 10_000:
        raise KisSessionError("예산은 10,000원 이상")
    if not items:
        raise KisSessionError("관심종목이 비어 있습니다.")
    min_score = int(get_watch_settings()["min_score"])
    max_stocks = int(get_auto_buy_settings().get("max_stocks", 3))
    deposit = _deposit()
    if deposit < budget:
        raise KisSessionError(f"D+2 예수금 {deposit:,}원 < 예산 {budget:,}원")

    screen = screen_watchlist_kis(items, include_all=False, progress=progress)
    scored = [i for i in screen.ranked if i.total >= min_score]
    scored.sort(key=lambda x: x.total, reverse=True)
    targets = scored[:max_stocks]

    result = KisWatchBuyResult(
        budget=budget,
        deposit=deposit,
        min_score=min_score,
        screen=screen,
        unsupported=[
            "3분할 매수(fractional) 미지원",
        ],
    )

    left = min(budget, deposit)
    per = max(10_000, budget // max(len(targets), 1)) if targets else 0
    cand_by_code: dict[str, KisWatchBuyCand] = {}
    pending: list[tuple[str, int]] = []
    kis_cfg = get_kis()
    portfolio = None
    markets = {}
    if kis_cfg.get("enforce_portfolio_risk", True) or kis_cfg.get("enforce_entry_guard", True):
        try:
            portfolio = load_kis_portfolio()
        except Exception as exc:
            print(f"[kis_watch_buy] 잔고 스냅샷 실패: {exc}", flush=True)
        markets = try_markets()

    for item in targets:
        code = item.data.stk_cd
        row = KisWatchBuyCand(
            code=code,
            name=item.chart.name or item.data.stk_nm or code,
            score=item.total,
        )
        if left < 10_000:
            row.skip = "예산 소진·미배정"
            result.ranked.append(row)
            cand_by_code[code] = row
            continue
        try:
            price_out = inquire_price(code)
            pr = _int((price_out.get("output") or {}).get("stck_prpr"))
            row.price = pr
            if pr < 1:
                row.skip = "현재가 없음"
                row.guard_status = "block"
                row.guard_detail = "현재가 없음"
            else:
                alloc = min(left, per)
                psbl = inquire_psbl_buy_qty(code)
                qty = min(psbl, alloc // pr) if psbl else alloc // pr
                if qty < 1:
                    row.skip = f"1주 미만 (배정 {alloc:,}원)"
                else:
                    snap = None
                    if kis_cfg.get("enforce_entry_guard", True):
                        snap = build_guard_snapshot(code, name=row.name)
                        if snap.price > 0:
                            pr = snap.price
                            row.price = pr
                            qty = min(psbl, alloc // pr) if psbl else alloc // pr
                    if qty < 1:
                        row.skip = f"1주 미만 (배정 {alloc:,}원)"
                    else:
                        gate = evaluate_kis_buy_gates(
                            code,
                            row.name,
                            price=pr,
                            qty=qty,
                            alloc=alloc,
                            portfolio=portfolio,
                            pending=pending,
                            markets=markets,
                            snap=snap,
                        )
                        row.scale = gate.scale
                        row.guard_status = gate.guard_status
                        row.guard_detail = gate.guard_detail
                        row.rr = gate.rr
                        if gate.blocked:
                            row.skip = f"가드 차단 — {gate.guard_detail}"
                            row.qty = 0
                        else:
                            qty = gate.qty
                            if qty < 1:
                                row.skip = gate.guard_detail or "감액 후 1주 미만"
                            else:
                                res = order_cash_buy(code, qty)
                                row.qty = qty
                                row.ord_no = res.order_no
                                spent = qty * pr
                                left -= spent
                                pending.append((code, spent))
                                held = (
                                    portfolio is not None
                                    and portfolio.position(code) is not None
                                    and int(getattr(portfolio.position(code), "qty", 0) or 0) > 0
                                )
                                note_entry_success(code, new_entry=not held)
        except KisSessionError as exc:
            row.error = str(exc)[:100]
        result.ranked.append(row)
        cand_by_code[code] = row
        time.sleep(1.1)

    for item in screen.ranked:
        code = item.data.stk_cd
        if code in cand_by_code:
            continue
        if item.total < min_score:
            cand_by_code[code] = KisWatchBuyCand(
                code=code,
                name=item.chart.name or item.data.stk_nm or code,
                score=item.total,
                skip=f"점수 미달 ({item.total}점 < 기준 {min_score}점)",
            )

    record_buy_decisions(
        "watch_buy",
        screen.ranked,
        list(cand_by_code.values()),
        min_score,
    )
    _log_condition_skips(screen, min_score)
    return result


def _log_condition_skips(screen: KisWatchScreen, min_score: int) -> None:
    try:
        from trading import signal_log as sl

        rows = []
        for h in screen.unpassed:
            row = sl._base_row("watch_buy", h.code, h.name, 0, None)
            row.update(action=sl.ACTION_BUY_SKIP, note=f"조건 미통과 · {h.miss_brief}")
            rows.append(row)
        for h in screen.errors:
            row = sl._base_row("watch_buy", h.code, h.name, 0, None)
            row.update(action=sl.ACTION_BUY_SKIP, note=f"조건 조회 실패 · {h.error}")
            rows.append(row)
        if rows:
            sl._logged("watch_buy", sl._append(rows), "종목 매수 판단")
    except Exception as exc:
        print(f"[kis_watch_buy] signal_log 조건 스킵: {exc}", flush=True)


def format_kis_watch_buy_report(result: KisWatchBuyResult) -> str:
    rows = result.ranked
    blocked = [r for r in rows if r.guard_status == "block" or (r.skip and "가드" in (r.skip or ""))]
    ordered = [r for r in rows if r.ord_no]
    n = len(rows)
    k = len([r for r in rows if r.ord_no or r.guard_status in ("pass", "soft")])
    m = len(blocked)
    lines = [
        SEP,
        "[1] 한투(KIS) 자동매수 및 공통 가드 결과",
        f"* 대상 후보: 총 {n}종목 (통과 {k}종목 / 차단 {m}종목)",
        f"* 예산 {result.budget:,}원 · 예수금 {result.deposit:,}원 · watchlist.min_score {result.min_score}점",
        f"* 조건 통과 {len(result.screen.passed)}/{len(result.screen.hits)} · 채점 {len(result.screen.ranked)}",
    ]
    if ordered:
        for r in ordered:
            rr = f" / 손익비 {r.rr:.2f}" if r.rr is not None else ""
            lines.append(f"* 주문 체결: {r.label} {r.qty:,}주 (비중 {r.scale:.1f}배{rr})")
    else:
        lines.append("* 주문 체결: 없음")
    if blocked:
        for r in blocked[:8]:
            detail = r.guard_detail or r.skip or "차단"
            lines.append(f"- 가드 차단: {r.label} - {detail}")
    else:
        lines.append("- 가드 차단: 없음")
    if result.unsupported:
        lines.append("* 참고 미지원: " + " · ".join(result.unsupported))
    below = [i for i in result.screen.ranked if i.total < result.min_score]
    if below:
        lines.append(f"* 점수 미달 ({result.min_score}점 미만) {len(below)}종목")
    if result.screen.unpassed:
        lines.append(f"* 조건 미통과 {len(result.screen.unpassed)}종목 (매수 제외)")
    lines += [
        "> 요약: 한투 매수 경로에 공통 진입 가드 및 섹터 리스크 게이트 적용 완료",
        SEP,
    ]
    return "\n".join(lines)
