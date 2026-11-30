"""한투 응답 → trading 표준 모델."""

from __future__ import annotations

from datetime import date

from kis.kis_account import _float, _int
from kis.kis_quote import inquire_daily_chart, inquire_investor, inquire_price
from trading.kiwoom_tr_manager import FlowData, InvestorDay
from trading.portfolio_manager import Portfolio, Position


def _won_to_mil(raw) -> int:
    return int(_int(raw) / 1_000_000)


def _date_yyyymmdd(raw: str) -> str:
    s = str(raw or "").strip()
    if len(s) == 8:
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def to_standard_portfolio(balance_payload: dict) -> Portfolio:
    rows = balance_payload.get("output1") or []
    if isinstance(rows, dict):
        rows = [rows]
    summary = balance_payload.get("output2")
    if isinstance(summary, list):
        summary = summary[0] if summary else {}
    elif not isinstance(summary, dict):
        summary = {}
    deposit = _int(summary.get("nxdy_excc_amt") or summary.get("dnca_tot_amt"))
    purchase = _int(summary.get("pchs_amt_smtl_amt"))
    positions: dict[str, Position] = {}
    for row in rows:
        qty = _int(row.get("hldg_qty"))
        if qty <= 0:
            continue
        code = str(row.get("pdno") or "").strip().zfill(6)
        name = str(row.get("prdt_name") or code).strip()
        avg = _int(row.get("pchs_avg_pric"))
        price = _int(row.get("prpr"))
        pchs = _int(row.get("pchs_amt"))
        evlu = _int(row.get("evlu_amt"))
        positions[code] = Position(code, name, qty, avg, price, pchs, evlu)
    day_pnl = _float(summary.get("evlu_pfls_smtl_amt"))
    day_pnl_rate = _float(summary.get("evlu_pfls_rt") or summary.get("tot_evlu_pfls_rt"))
    pf = Portfolio(deposit=deposit, total_purchase=purchase, positions=positions)
    pf.day_pnl = day_pnl
    pf.day_pnl_rate = day_pnl_rate
    return pf


def investor_rows_to_days(rows: list[dict]) -> list[InvestorDay]:
    """순매수 거래대금(원) → 백만원, 최신일 우선."""
    out: list[InvestorDay] = []
    for row in sorted(rows, key=lambda r: str(r.get("stck_bsop_date", "")), reverse=True):
        dt = _date_yyyymmdd(str(row.get("stck_bsop_date", "")))
        close = _int(row.get("stck_clpr"))
        vol = _int(row.get("acml_vol"))  # 일부 응답에 없으면 0
        value = _won_to_mil(row.get("acml_tr_pbmn")) if row.get("acml_tr_pbmn") else 0
        out.append(
            InvestorDay(
                dt=dt,
                close=close,
                volume=vol,
                value=value,
                individual=_won_to_mil(row.get("prsn_ntby_tr_pbmn")),
                foreign=_won_to_mil(row.get("frgn_ntby_tr_pbmn")),
                institution=_won_to_mil(row.get("orgn_ntby_tr_pbmn")),
                pension=0,
                trust=0,
                private_fund=0,
                fin_invest=0,
                foreign_qty=_int(row.get("frgn_ntby_qty")),
                institution_qty=_int(row.get("orgn_ntby_qty")),
            )
        )
    return out


def to_standard_flow_data(stk_cd: str, *, stk_nm: str = "", fetch: bool = True) -> FlowData:
    """시세·일봉·투자자 TR → FlowData (프로그램·공매도 등은 비워 smart_score 가 중립 처리)."""
    code = str(stk_cd).strip().zfill(6)
    errors: dict[str, str] = {}
    prices: list[tuple[str, int]] = []
    investor: list[InvestorDay] = []
    name = stk_nm
    if fetch:
        try:
            price = inquire_price(code)
            out = price.get("output") or {}
            if isinstance(out, dict):
                from utils.stock_lookup import lookup_stock_name

                cached_nm = lookup_stock_name(code) if not name else name
                name = (
                    cached_nm
                    or str(out.get("hts_kor_isnm") or out.get("prdt_abrv_name") or code).strip()
                )
                pr = _int(out.get("stck_prpr"))
                if pr:
                    prices.append((f"{date.today():%Y-%m-%d}", pr))
        except Exception as exc:
            errors["price"] = str(exc)[:120]
        try:
            chart = inquire_daily_chart(code)
            rows = chart.get("output2") or []
            if isinstance(rows, dict):
                rows = [rows]
            for row in sorted(rows, key=lambda r: str(r.get("stck_bsop_date", "")), reverse=True):
                dt = _date_yyyymmdd(str(row.get("stck_bsop_date", "")))
                close = _int(row.get("stck_clpr") or row.get("stck_prpr"))
                if dt and close:
                    prices.append((dt, close))
            dedup: list[tuple[str, int]] = []
            seen: set[str] = set()
            for d, c in prices:
                if d in seen:
                    continue
                seen.add(d)
                dedup.append((d, c))
            prices = dedup
        except Exception as exc:
            errors["chart"] = str(exc)[:120]
        try:
            inv = inquire_investor(code)
            rows = inv.get("output") or []
            if isinstance(rows, dict):
                rows = [rows]
            investor = investor_rows_to_days(rows)
        except Exception as exc:
            errors["investor"] = str(exc)[:120]
    return FlowData(
        stk_cd=code,
        stk_nm=name or code,
        prices=prices[:120],
        investor=investor[:60],
        errors=errors,
    )