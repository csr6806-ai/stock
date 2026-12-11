"""한투 시세·차트·수급 TR.

명세: kis_docs/apis/주식현재가 시세.md · 국내주식기간별시세(일/주/월/년).md · 주식현재가 투자자.md
"""

from __future__ import annotations

from datetime import date, timedelta

from kis.kis_client import kis_get

_TR_PRICE = "FHKST01010100"
_TR_DAILY = "FHKST03010100"
_TR_INVESTOR = "FHKST01010900"
_TR_ASKING = "FHKST01010200"
_TR_MINUTE = "FHKST03010200"


def _norm_code(pdno: str) -> str:
    return str(pdno).strip().zfill(6)[:6]


def _mrkt(mrkt: str) -> str:
    m = str(mrkt or "J").strip().upper()
    return m if m in ("J", "NX", "UN") else "J"


def inquire_price(pdno: str, *, mrkt: str = "J") -> dict:
    return kis_get(
        "/uapi/domestic-stock/v1/quotations/inquire-price",
        tr_id=_TR_PRICE,
        query={"FID_COND_MRKT_DIV_CODE": _mrkt(mrkt), "FID_INPUT_ISCD": _norm_code(pdno)},
    )


def inquire_investor(pdno: str, *, mrkt: str = "J") -> dict:
    return kis_get(
        "/uapi/domestic-stock/v1/quotations/inquire-investor",
        tr_id=_TR_INVESTOR,
        query={"FID_COND_MRKT_DIV_CODE": _mrkt(mrkt), "FID_INPUT_ISCD": _norm_code(pdno)},
    )


def inquire_daily_chart(
    pdno: str,
    *,
    start: date | None = None,
    end: date | None = None,
    period: str = "D",
    mrkt: str = "J",
    adj: str = "0",
) -> dict:
    end = end or date.today()
    start = start or (end - timedelta(days=120))
    return kis_get(
        "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice",
        tr_id=_TR_DAILY,
        query={
            "FID_COND_MRKT_DIV_CODE": _mrkt(mrkt),
            "FID_INPUT_ISCD": _norm_code(pdno),
            "FID_INPUT_DATE_1": start.strftime("%Y%m%d"),
            "FID_INPUT_DATE_2": end.strftime("%Y%m%d"),
            "FID_PERIOD_DIV_CODE": period,
            "FID_ORG_ADJ_PRC": adj,
        },
    )


def inquire_asking_price(pdno: str, *, mrkt: str = "J") -> dict:
    """주식현재가 호가/예상체결 (FHKST01010200)."""
    return kis_get(
        "/uapi/domestic-stock/v1/quotations/inquire-asking-price-exp-ccn",
        tr_id=_TR_ASKING,
        query={"FID_COND_MRKT_DIV_CODE": _mrkt(mrkt), "FID_INPUT_ISCD": _norm_code(pdno)},
    )


def inquire_time_itemchartprice(
    pdno: str,
    *,
    hour: str | None = None,
    include_past: str = "Y",
    mrkt: str = "J",
) -> dict:
    """주식당일분봉조회 (FHKST03010200). hour=HHmmss, 기본=현재시각."""
    from datetime import datetime

    hh = (hour or datetime.now().strftime("%H%M%S")).strip()
    return kis_get(
        "/uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice",
        tr_id=_TR_MINUTE,
        query={
            "FID_COND_MRKT_DIV_CODE": _mrkt(mrkt),
            "FID_INPUT_ISCD": _norm_code(pdno),
            "FID_INPUT_HOUR_1": hh,
            "FID_PW_DATA_INCU_YN": include_past,
            "FID_ETC_CLS_CODE": "",
        },
    )