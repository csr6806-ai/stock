"""한투 응답 → trading 표준 모델."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from kis.kis_account import _float, _int
from kis.kis_quote import (
    inquire_asking_price,
    inquire_daily_chart,
    inquire_investor,
    inquire_price,
    inquire_time_itemchartprice,
)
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
    from utils.formatters import normalize_stk_cd

    positions: dict[str, Position] = {}
    for row in rows:
        qty = _int(row.get("hldg_qty"))
        if qty <= 0:
            continue
        # pdno 가 A005930 형태여도 국내 6자리로 맞춤 (JSON·sync 코드 일치)
        code = normalize_stk_cd(row.get("pdno") or "")
        if not code:
            continue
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


@dataclass
class KisGuardSnapshot:
    """entry_guard.check_entry_from_snapshot 입력용 KIS 시세 스냅샷."""

    code: str
    name: str = ""
    price: int = 0
    upper: int = 0
    daily: object = None  # pd.DataFrame | None
    minutes: list[dict] | None = None
    strength: list[float] | None = None
    book: object = None  # OrderBook | None
    market_code: str = ""
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def quote_failed(self) -> bool:
        """일봉·호가 핵심 시세 실패 여부 (guard_fail_closed 용)."""
        return "daily" in self.errors or "orderbook" in self.errors or self.price <= 0


def _order_book_from_asking(payload: dict):
    from api.ka10004 import OrderBook

    out1 = payload.get("output1") or {}
    if not isinstance(out1, dict):
        out1 = {}
    asks: list[tuple[int, int]] = []
    bids: list[tuple[int, int]] = []
    for i in range(1, 11):
        ap, aq = _int(out1.get(f"askp{i}")), _int(out1.get(f"askp_rsqn{i}"))
        bp, bq = _int(out1.get(f"bidp{i}")), _int(out1.get(f"bidp_rsqn{i}"))
        if ap > 0:
            asks.append((ap, aq))
        if bp > 0:
            bids.append((bp, bq))
    return OrderBook(asks, bids)


def _minutes_from_time_chart(payload: dict) -> list[dict]:
    rows = payload.get("output2") or []
    if isinstance(rows, dict):
        rows = [rows]
    out: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        tm = str(row.get("stck_cntg_hour") or "").zfill(6)[-6:]
        close = _int(row.get("stck_prpr"))
        if close <= 0:
            continue
        out.append(
            {
                "tm": tm,
                "open": _int(row.get("stck_oprc")) or close,
                "high": _int(row.get("stck_hgpr")) or close,
                "low": _int(row.get("stck_lwpr")) or close,
                "close": close,
                "volume": float(_int(row.get("cntg_vol"))),
            }
        )
    out.sort(key=lambda x: x["tm"])
    return out


def _daily_yyyymmdd(code: str, *, rows: int = 130):
    """키움 entry_guard 와 동일한 date=YYYYMMDD 일봉 DataFrame."""
    import pandas as pd

    from kis.kis_chart_data import load_daily_frame_kis

    df = load_daily_frame_kis(code, rows=rows)
    if df is None or getattr(df, "empty", True):
        return None
    out = df.copy()
    out["date"] = out["date"].astype(str).str.replace("-", "", regex=False)
    return out.reset_index(drop=True)


def build_guard_snapshot(code: str, *, name: str = "") -> KisGuardSnapshot:
    """KIS 시세·일봉·분봉·호가 → entry_guard 스냅샷. 키움 TR 호출 없음."""
    code = str(code).strip().zfill(6)
    snap = KisGuardSnapshot(code=code, name=name or code)
    try:
        from utils.stock_lookup import lookup_stock_meta

        meta = lookup_stock_meta(code) or {}
        snap.market_code = str(meta.get("market", "") or "")
        if not snap.name or snap.name == code:
            snap.name = str(meta.get("name") or name or code)
    except Exception:
        pass

    try:
        price = inquire_price(code)
        out = price.get("output") or {}
        if isinstance(out, dict):
            snap.price = _int(out.get("stck_prpr"))
            snap.upper = _int(out.get("stck_mxpr"))
            if not snap.name or snap.name == code:
                snap.name = str(out.get("hts_kor_isnm") or snap.name or code).strip()
            # 일부 응답에 체결강도(cttr)가 있으면 1틱만 전달
            cttr = _float(out.get("cttr") or out.get("t_xprt_ntby_qty"))
            if cttr > 0:
                snap.strength = [cttr]
        if snap.price <= 0:
            snap.errors["price"] = "현재가 없음"
    except Exception as exc:
        snap.errors["price"] = str(exc)[:120]

    try:
        daily = _daily_yyyymmdd(code)
        if daily is None or len(daily) < 5:
            snap.errors["daily"] = "일봉 부족/빈 응답"
        else:
            snap.daily = daily
    except Exception as exc:
        snap.errors["daily"] = str(exc)[:120]

    try:
        minute_payload = inquire_time_itemchartprice(code)
        minutes = _minutes_from_time_chart(minute_payload)
        snap.minutes = minutes if minutes else None
        if not minutes:
            snap.errors["minutes"] = "당일 분봉 없음"
    except Exception as exc:
        snap.errors["minutes"] = str(exc)[:120]
        snap.minutes = None

    try:
        asking = inquire_asking_price(code)
        book = _order_book_from_asking(asking)
        if book.empty:
            snap.errors["orderbook"] = "호가 잔량 없음"
            snap.book = book
        else:
            snap.book = book
    except Exception as exc:
        snap.errors["orderbook"] = str(exc)[:120]
        snap.book = None

    return snap


def load_kis_portfolio() -> Portfolio:
    """한투 잔고 → 표준 Portfolio (portfolio_risk 용)."""
    from kis.kis_account import inquire_balance_all

    return to_standard_portfolio(inquire_balance_all())