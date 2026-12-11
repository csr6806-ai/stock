"""kis auto buy — 조건(실전) 또는 watchlist + 종합점수 + entry_guard/portfolio_risk + 현금 주문."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from kis.kis_account import inquire_balance_all, _int
from kis.kis_adapter import build_guard_snapshot, load_kis_portfolio
from kis.kis_buy_guards import evaluate_kis_buy_gates, note_entry_success, try_markets
from kis.kis_condition import condition_stocks
from kis.kis_order import inquire_psbl_buy_qty, order_cash_buy
from kis.kis_quote import inquire_price
from kis.kis_session import KisSessionError, get_mode
from kis.kis_total import KisTotalItem, score_stock_kis
from trading.report_format import SEP
from utils.settings import get_auto_buy_settings, get_kis


@dataclass
class KisBuyRow:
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
    def label(self) -> str:
        return f"{self.name}({self.code})" if self.name else self.code


@dataclass
class KisAutoBuyResult:
    budget: int
    deposit: int
    cond_seq: str
    rows: list[KisBuyRow] = field(default_factory=list)


def _deposit() -> int:
    raw = inquire_balance_all()
    out2 = raw.get("output2")
    if isinstance(out2, list):
        out2 = out2[0] if out2 else {}
    if not isinstance(out2, dict):
        out2 = {}
    return _int(out2.get("nxdy_excc_amt") or out2.get("dnca_tot_amt"))


def run_auto_buy(
    budget: int,
    cond_seq: str,
    *,
    codes: list[str] | None = None,
) -> KisAutoBuyResult:
    if budget < 10_000:
        raise KisSessionError("예산은 10,000원 이상")
    cfg = get_auto_buy_settings()
    min_score = int(cfg.get("min_score", 60))
    max_stocks = int(cfg.get("max_stocks", 3))
    deposit = _deposit()
    if deposit < budget:
        raise KisSessionError(f"D+2 예수금 {deposit:,}원 < 예산 {budget:,}원")
    if codes is None:
        if (get_mode() or "paper") != "real":
            raise KisSessionError(
                "조건식 auto buy 는 kis login real 필요. 모의는 kis watch buy {금액}"
            )
        from api.condition_catalog import parse_cond_seq_list

        seqs = parse_cond_seq_list(cond_seq)
        cond_seq = ",".join(seqs)
        if len(seqs) == 1:
            codes = condition_stocks(seqs[0])
        else:
            from kis.kis_condition import condition_stocks_multi

            codes = condition_stocks_multi(seqs)
    if not codes:
        raise KisSessionError("매수 대상 종목 없음")
    items: list[KisTotalItem] = []
    for code in codes[: int(get_kis().get("recmtotal_max", 20))]:
        scored = score_stock_kis(code)
        if isinstance(scored, KisTotalItem) and scored.total >= min_score:
            items.append(scored)
    items.sort(key=lambda x: x.total, reverse=True)
    targets = items[:max_stocks]
    if not targets:
        raise KisSessionError(f"{min_score}점 이상 종목 없음")

    left = min(budget, deposit)
    per = max(10_000, budget // max(len(targets), 1))
    rows: list[KisBuyRow] = []
    pending: list[tuple[str, int]] = []
    portfolio = None
    markets = {}
    kis_cfg = get_kis()
    if kis_cfg.get("enforce_portfolio_risk", True) or kis_cfg.get("enforce_entry_guard", True):
        try:
            portfolio = load_kis_portfolio()
        except Exception as exc:
            print(f"[kis_auto_buy] 잔고 스냅샷 실패: {exc}", flush=True)
            portfolio = None
        markets = try_markets()

    for item in targets:
        if left < 10_000:
            break
        code = item.data.stk_cd
        row = KisBuyRow(code=code, name=item.data.label, score=item.total)
        try:
            price_out = inquire_price(code)
            pr = _int((price_out.get("output") or {}).get("stck_prpr"))
            row.price = pr
            if pr < 1:
                row.skip = "현재가 없음"
                row.guard_status = "block"
                row.guard_detail = "현재가 없음"
                rows.append(row)
                continue
            alloc = min(left, per)
            psbl = inquire_psbl_buy_qty(code)
            from utils.trade_costs import max_affordable_qty

            qty = max_affordable_qty(alloc, pr)
            if psbl:
                qty = min(psbl, qty)
            if qty < 1:
                row.skip = f"1주 미만 (배정 {alloc:,}원)"
                rows.append(row)
                continue

            snap = None
            if kis_cfg.get("enforce_entry_guard", True):
                snap = build_guard_snapshot(code, name=row.name)
                if snap.price > 0:
                    row.price = snap.price
                    pr = snap.price
                    qty = max_affordable_qty(alloc, pr)
                    if psbl:
                        qty = min(psbl, qty)
                    if qty < 1:
                        row.skip = f"1주 미만 (배정 {alloc:,}원)"
                        rows.append(row)
                        continue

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
                rows.append(row)
                continue
            qty = gate.qty
            alloc = gate.alloc
            if qty < 1:
                row.skip = gate.guard_detail or "감액 후 1주 미만"
                rows.append(row)
                continue

            res = order_cash_buy(code, qty)
            row.qty = qty
            row.ord_no = res.order_no
            spent = qty * pr
            left -= spent
            pending.append((code, spent))
            note_entry_success(code)
        except KisSessionError as exc:
            row.error = str(exc)[:100]
        rows.append(row)
        time.sleep(1.1)
    return KisAutoBuyResult(budget, deposit, cond_seq, rows)


def format_auto_buy_report(result: KisAutoBuyResult) -> str:
    """한투 자동매수 + 공통 가드 결과 (이모지 없음)."""
    rows = result.rows
    blocked = [r for r in rows if r.guard_status == "block" or (r.skip and "가드" in r.skip)]
    ordered = [r for r in rows if r.ord_no]
    passed = [r for r in rows if r.ord_no or (not r.skip and not r.error and r.guard_status in ("pass", "soft", ""))]
    # 후보 = 채점 후 주문 시도 대상 전체
    n = len(rows)
    k = len([r for r in rows if r.ord_no or (r.guard_status in ("pass", "soft") and not r.skip)])
    m = len(blocked)
    lines = [
        SEP,
        "[1] 한투(KIS) 자동매수 및 공통 가드 결과",
        f"* 대상 후보: 총 {n}종목 (통과 {k}종목 / 차단 {m}종목)",
        f"* 예산 {result.budget:,}원 · 예수금 {result.deposit:,}원 · 조건 {result.cond_seq}",
    ]
    if ordered:
        for r in ordered:
            rr = f" / 손익비 {r.rr:.2f}" if r.rr is not None else ""
            scale_note = f"비중 {r.scale:.1f}배"
            lines.append(f"* 주문 체결: {r.label} {r.qty:,}주 ({scale_note}{rr})")
            if r.guard_detail and r.scale < 1.0:
                lines.append(f"  - 감액: {r.guard_detail}")
    else:
        lines.append("* 주문 체결: 없음")
    if blocked:
        for r in blocked[:8]:
            detail = r.guard_detail or r.skip or r.error or "차단"
            lines.append(f"- 가드 차단: {r.label} - {detail}")
    else:
        lines.append("- 가드 차단: 없음")
    for r in rows:
        if r.ord_no or r in blocked:
            continue
        if r.skip:
            lines.append(f"* 스킵: {r.label} — {r.skip}")
        elif r.error:
            lines.append(f"* 실패: {r.label} — {r.error}")
    lines += [
        "> 요약: 한투 매수 경로에 공통 진입 가드 및 섹터 리스크 게이트 적용 완료",
        SEP,
    ]
    return "\n".join(lines)
