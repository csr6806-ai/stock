"""한투 계좌 리포트 (kis r)."""

from __future__ import annotations

from kis import kis_account
from kis.kis_adapter import to_standard_portfolio
from kis.kis_session import account_label, get_credentials, get_mode
from trading.portfolio_manager import bp_text
from trading.report_format import SEP, section_title

_MODE_LABEL = {"paper": "모의투자", "real": "실전투자"}


def build_account_report() -> str:
    raw = kis_account.inquire_balance_all()
    pf = to_standard_portfolio(raw)
    summary = raw.get("output2")
    if isinstance(summary, list):
        summary = summary[0] if summary else {}
    elif not isinstance(summary, dict):
        summary = {}
    mode = get_mode() or "paper"
    creds = get_credentials()
    host = creds.host_url if creds else ""
    host_short = "openapivts.koreainvestment.com" if "openapivts" in host else "openapi.koreainvestment.com"

    stock_eval = sum(p.evaluation for p in pf.positions.values())
    if stock_eval <= 0:
        stock_eval = kis_account._int(summary.get("scts_evlu_amt") or summary.get("tot_evlu_amt"))
    cash = int(pf.deposit or 0)
    total_assets = stock_eval + cash
    if total_assets <= 0:
        total_assets = kis_account._int(summary.get("tot_evlu_amt")) or max(pf.total_purchase + cash, 1)
    stock_pct = stock_eval / total_assets * 100 if total_assets else 0.0
    cash_pct = cash / total_assets * 100 if total_assets else 0.0

    lines = [
        *section_title(1, f"한국투자증권 계좌 현황 ({_MODE_LABEL.get(mode, mode)})"),
        "[계좌 현황 요약]",
        f"* 조회 API: {host_short}",
        f"* 계좌: {account_label(creds)}",
        (
            f"* 자산 구성: 전체 {total_assets:,}원 = 주식 {stock_eval:,}원 ({stock_pct:.1f}%)"
            f" + 현금잔고 {cash:,}원 ({cash_pct:.1f}%)"
        ),
        f"* 현금잔고: D+2 {cash:,}원",
        f"* 총 매입금액: {pf.total_purchase:,}원 (주식 평가 {stock_eval:,}원)",
        f"* 총 평가금액(API): {kis_account._int(summary.get('tot_evlu_amt')):,}원",
        f"* 평가손익: {kis_account._int(summary.get('evlu_pfls_smtl_amt')):+,}원"
        + (f" ({kis_account._float(summary.get('evlu_pfls_rt')):+.2f}%)" if summary.get("evlu_pfls_rt") else ""),
    ]

    holdings = sorted(pf.positions.values(), key=lambda p: p.evaluation, reverse=True)
    total_eval = stock_eval or max(pf.total_purchase + pf.deposit, 1)
    lines += [SEP, "[보유 종목 현황] (비중 높은 순)", SEP]
    if not holdings:
        lines.append("* (없음)")
    else:
        for idx, p in enumerate(holdings, 1):
            bp = p.return_bp
            pct = bp_text(bp) if bp is not None else "-"
            weight = p.evaluation * 100.0 / total_eval
            lines.append(
                f"{idx}. {p.name} ({p.code}) · {p.qty:,}주 @ {p.avg_price:,}원 → {p.price:,}원"
            )
            lines.append(f" - 수익률 {pct} · 평가 {p.evaluation:,}원 · 비중 약 {weight:.2f}%")
    lines.append(f"> 보유 {len(holdings)}종목 · Phase 2 (잔고 TTTC8434R)")
    return "\n".join(lines)