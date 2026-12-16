"""한투 계좌 조회 TR.

명세: kis_docs/apis/주식잔고조회.md (v1_국내주식-006 · GET inquire-balance · TTTC8434R/VTTC8434R)
"""

from __future__ import annotations

from dataclasses import dataclass

from kis.kis_client import kis_get, resolve_tr_id
from kis.kis_session import KisSessionError, get_credentials


@dataclass
class BalanceSummary:
    deposit_d2: int
    total_purchase: int
    total_evaluation: int
    eval_pnl: int
    eval_pnl_pct: float
    position_count: int


def _account_query() -> dict[str, str]:
    creds = get_credentials()
    if not creds:
        raise KisSessionError("한투 로그인이 필요합니다.")
    return {
        "CANO": creds.cano,
        "ACNT_PRDT_CD": creds.acnt_prdt_cd,
        "AFHR_FLPR_YN": "N",
        "OFL_YN": "",
        "INQR_DVSN": "01",
        "UNPR_DVSN": "01",
        "FUND_STTL_ICLD_YN": "N",
        "FNCG_AMT_AUTO_RDPT_YN": "N",
        "PRCS_DVSN": "00",
        "CTX_AREA_FK100": "",
        "CTX_AREA_NK100": "",
    }


def _int(raw) -> int:
    text = str(raw or "").replace(",", "").strip()
    if not text:
        return 0
    try:
        return int(float(text))
    except ValueError:
        return 0


def _float(raw) -> float:
    text = str(raw or "").replace(",", "").strip()
    if not text:
        return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def inquire_balance_raw(*, ctx_fk: str = "", ctx_nk: str = "", tr_cont: str = "") -> dict:
    creds = get_credentials()
    tr = resolve_tr_id("TTTC8434R", creds.mode if creds else None)
    q = _account_query()
    q["CTX_AREA_FK100"] = ctx_fk
    q["CTX_AREA_NK100"] = ctx_nk
    return kis_get(
        "/uapi/domestic-stock/v1/trading/inquire-balance",
        tr_id=tr,
        query=q,
        tr_cont=tr_cont,
    )


def _ctx_keys(payload: dict) -> tuple[str, str]:
    """연속조회 키 — 명세상 body 루트 ctx_area_fk100/nk100 (output2 요약에는 없음)."""
    fk = str(payload.get("ctx_area_fk100") or payload.get("CTX_AREA_FK100") or "").strip()
    nk = str(payload.get("ctx_area_nk100") or payload.get("CTX_AREA_NK100") or "").strip()
    if fk or nk:
        return fk, nk
    out2 = payload.get("output2")
    if isinstance(out2, list) and out2 and isinstance(out2[0], dict):
        fk = str(out2[0].get("ctx_area_fk100") or "").strip()
        nk = str(out2[0].get("ctx_area_nk100") or "").strip()
    elif isinstance(out2, dict):
        fk = str(out2.get("ctx_area_fk100") or "").strip()
        nk = str(out2.get("ctx_area_nk100") or "").strip()
    return fk, nk


def inquire_balance_all() -> dict:
    """연속 조회로 output1 전부 합침 (output2 는 첫 페이지).

    실전 최대 50건·모의 최대 20건/회 — tr_cont=M|F 이면 body 루트 연속키로 다음 페이지.
    """
    import time

    merged: dict = {}
    rows: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()
    ctx_fk, ctx_nk, tr_cont = "", "", ""
    for _ in range(10):
        payload = inquire_balance_raw(ctx_fk=ctx_fk, ctx_nk=ctx_nk, tr_cont=tr_cont)
        if not merged:
            merged = dict(payload)
        part = payload.get("output1") or []
        if isinstance(part, dict):
            part = [part]
        rows.extend(part)
        cont = str(payload.get("_tr_cont") or "").strip().upper()
        if cont not in ("M", "F"):
            break
        next_fk, next_nk = _ctx_keys(payload)
        key = (next_fk, next_nk)
        if not next_fk and not next_nk:
            # 연속 플래그만 있고 키가 없으면 같은 페이지 재요청만 반복 → 중단
            break
        if key in seen_keys:
            break
        seen_keys.add(key)
        ctx_fk, ctx_nk = next_fk, next_nk
        tr_cont = "N"
        time.sleep(0.05)
    merged["output1"] = rows
    return merged


def inquire_balance_summary() -> BalanceSummary:
    payload = inquire_balance_raw()
    rows = payload.get("output1") or []
    if isinstance(rows, dict):
        rows = [rows]
    summary = payload.get("output2")
    if isinstance(summary, list):
        summary = summary[0] if summary else {}
    elif not isinstance(summary, dict):
        summary = {}
    deposit = _int(summary.get("nxdy_excc_amt") or summary.get("dnca_tot_amt"))
    purchase = _int(summary.get("pchs_amt_smtl_amt"))
    evaluation = _int(summary.get("tot_evlu_amt"))
    pnl = _int(summary.get("evlu_pfls_smtl_amt"))
    pnl_pct = _float(summary.get("evlu_pfls_rt") or summary.get("tot_evlu_pfls_rt"))
    qty_rows = [r for r in rows if _int(r.get("hldg_qty")) > 0]
    return BalanceSummary(deposit, purchase, evaluation, pnl, pnl_pct, len(qty_rows))