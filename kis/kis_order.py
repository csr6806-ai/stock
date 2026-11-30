"""한투 현금 주문 TR — kis_docs/apis/주식주문(현금).md

TR: TTTC0012U(매수) / TTTC0011U(매도) · 모의 VTTC*
"""

from __future__ import annotations

from dataclasses import dataclass

from kis.kis_account import _int, inquire_balance_all
from kis.kis_client import kis_get, kis_post_order, resolve_tr_id
from kis.kis_session import KisSessionError, get_credentials, get_mode

ORDER_CASH_PATH = "/uapi/domestic-stock/v1/trading/order-cash"
TR_BUY = "TTTC0012U"
TR_SELL = "TTTC0011U"
PSBL_ORDER_PATH = "/uapi/domestic-stock/v1/trading/inquire-psbl-order"
TR_PSBL_BUY = "TTTC8908R"


@dataclass(frozen=True)
class CashOrderResult:
    side: str
    pdno: str
    qty: int
    ord_dvsn: str
    ord_unpr: int
    order_no: str
    order_time: str
    org_no: str
    msg: str


def _normalize_pdno(code: str) -> str:
    c = code.strip().lstrip("A")
    if not c.isdigit():
        raise KisSessionError(f"종목코드 형식 오류: {code}")
    if len(c) > 6:
        raise KisSessionError(f"국내 주식 6자리 코드가 아닙니다: {code}")
    return c.zfill(6)


def _cash_order_body(*, pdno: str, qty: int, ord_dvsn: str, ord_unpr: int) -> dict[str, str]:
    creds = get_credentials()
    if not creds:
        raise KisSessionError("한투 로그인이 필요합니다.")
    if qty < 1:
        raise KisSessionError("주문 수량은 1주 이상이어야 합니다.")
    return {
        "CANO": creds.cano,
        "ACNT_PRDT_CD": creds.acnt_prdt_cd,
        "PDNO": pdno,
        "ORD_DVSN": ord_dvsn,
        "ORD_QTY": str(int(qty)),
        "ORD_UNPR": str(int(ord_unpr)),
    }


def holding_qty(pdno: str) -> int:
    """잔고 output1 기준 보유 수량 (모의 매도 검증용)."""
    payload = inquire_balance_all()
    rows = payload.get("output1") or []
    if isinstance(rows, dict):
        rows = [rows]
    key = pdno.zfill(6)
    for row in rows:
        if str(row.get("pdno") or "").zfill(6) == key:
            return _int(row.get("hldg_qty"))
    return 0


def inquire_psbl_buy_qty(pdno: str, *, limit_price: int | None = None) -> int:
    """매수가능조회 — 시장가 기준 가능 수량 (모의·실전)."""
    creds = get_credentials()
    if not creds:
        raise KisSessionError("한투 로그인이 필요합니다.")
    if limit_price is not None:
        ord_dvsn, ord_unpr = "00", str(limit_price)
    else:
        ord_dvsn, ord_unpr = "01", "0"
    q = {
        "CANO": creds.cano,
        "ACNT_PRDT_CD": creds.acnt_prdt_cd,
        "PDNO": pdno,
        "ORD_UNPR": ord_unpr,
        "ORD_DVSN": ord_dvsn,
        "CMA_EVLU_AMT_ICLD_YN": "Y",
        "OVRS_ICLD_YN": "N",
    }
    tr = resolve_tr_id(TR_PSBL_BUY, creds.mode)
    payload = kis_get(PSBL_ORDER_PATH, tr_id=tr, query=q)
    out = payload.get("output") or {}
    return _int(out.get("nrcvb_buy_qty") or out.get("max_buy_qty") or out.get("ord_psbl_qty"))


def order_cash(*, side: str, pdno: str, qty: int, limit_price: int | None = None) -> CashOrderResult:
    """side: buy | sell. limit_price 없으면 시장가(01·단가 0)."""
    side = side.lower()
    if side not in ("buy", "sell"):
        raise KisSessionError(f"주문 방향 오류: {side}")
    code = _normalize_pdno(pdno)
    if limit_price is not None and limit_price < 1:
        raise KisSessionError("지정가는 1원 이상이어야 합니다.")
    if limit_price is not None:
        ord_dvsn, ord_unpr = "00", int(limit_price)
    else:
        ord_dvsn, ord_unpr = "01", 0

    if side == "sell":
        held = holding_qty(code)
        if qty > held:
            raise KisSessionError(f"매도 수량 {qty:,}주 > 보유 {held:,}주 ({code})")

    body = _cash_order_body(pdno=code, qty=qty, ord_dvsn=ord_dvsn, ord_unpr=ord_unpr)
    tr = resolve_tr_id(TR_BUY if side == "buy" else TR_SELL, get_mode())
    payload = kis_post_order(ORDER_CASH_PATH, tr_id=tr, body=body)
    out = payload.get("output") or {}
    if isinstance(out, list):
        out = out[0] if out else {}
    return CashOrderResult(
        side=side,
        pdno=code,
        qty=qty,
        ord_dvsn=ord_dvsn,
        ord_unpr=ord_unpr,
        order_no=str(out.get("ODNO") or out.get("odno") or "").strip(),
        order_time=str(out.get("ORD_TMD") or out.get("ord_tmd") or "").strip(),
        org_no=str(out.get("KRX_FWDG_ORD_ORGNO") or out.get("krx_fwdg_ord_orgno") or "").strip(),
        msg=str(payload.get("msg1") or "주문 전송"),
    )


def order_cash_buy(pdno: str, qty: int, *, limit_price: int | None = None) -> CashOrderResult:
    return order_cash(side="buy", pdno=pdno, qty=qty, limit_price=limit_price)


def order_cash_sell(pdno: str, qty: int, *, limit_price: int | None = None) -> CashOrderResult:
    return order_cash(side="sell", pdno=pdno, qty=qty, limit_price=limit_price)