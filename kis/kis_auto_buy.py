"""kis auto buy — 조건(실전) 또는 watchlist + 종합점수 + 현금 주문."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from kis.kis_account import inquire_balance_all, _int
from kis.kis_condition import condition_stocks
from kis.kis_order import inquire_psbl_buy_qty, order_cash_buy
from kis.kis_quote import inquire_price
from kis.kis_session import KisSessionError, get_mode
from kis.kis_total import KisTotalItem, score_stock_kis
from trading.report_format import SEP, section_title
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
                rows.append(row)
                continue
            alloc = min(left, per)
            psbl = inquire_psbl_buy_qty(code)
            qty = min(psbl, alloc // pr) if psbl else alloc // pr
            if qty < 1:
                row.skip = f"1주 미만 (배정 {alloc:,}원)"
                rows.append(row)
                continue
            res = order_cash_buy(code, qty)
            row.qty = qty
            row.ord_no = res.order_no
            left -= qty * pr
        except KisSessionError as exc:
            row.error = str(exc)[:100]
        rows.append(row)
        time.sleep(1.1)
    return KisAutoBuyResult(budget, deposit, cond_seq, rows)


def format_auto_buy_report(result: KisAutoBuyResult) -> str:
    lines = [
        *section_title(1, "한투 Auto Buy"),
        f"* 예산 {result.budget:,}원 · 예수금 {result.deposit:,}원 · 조건 {result.cond_seq}",
        SEP,
    ]
    for r in result.rows:
        if r.ord_no:
            lines.append(f"* {r.name} — {r.score}점 · {r.qty:,}주 주문 {r.ord_no}")
        elif r.skip:
            lines.append(f"* {r.name} — 스킵: {r.skip}")
        elif r.error:
            lines.append(f"* {r.name} — 실패: {r.error}")
    lines.append("> 한투 auto_stop·entry_guard 미연동 (키움 auto buy 와 별도)")
    return "\n".join(lines)