"""한투 HTS 조건검색 REST — 실전 전용 (모의 미지원)."""

from __future__ import annotations

from kis.kis_client import kis_get, resolve_tr_id
from kis.kis_session import KisSessionError, get_credentials, get_mode

TR_LIST = "HHKST03900300"
TR_RESULT = "HHKST03900400"
PATH_TITLE = "/uapi/domestic-stock/v1/quotations/psearch-title"
PATH_RESULT = "/uapi/domestic-stock/v1/quotations/psearch-result"


def _require_real() -> None:
    if (get_mode() or "paper") != "real":
        raise KisSessionError("한투 조건검색 API는 실전(real) 전용입니다. (모의투자 미지원)")
    creds = get_credentials()
    if not creds or not (creds.hts_id or "").strip():
        raise KisSessionError("config/config.py 에 kis_hts_id (HTS 로그인 ID)를 설정하세요.")


def _hts_id() -> str:
    creds = get_credentials()
    return (creds.hts_id if creds else "").strip()


def list_conditions() -> list[dict]:
    _require_real()
    payload = kis_get(
        PATH_TITLE,
        tr_id=resolve_tr_id(TR_LIST, "real"),
        query={"user_id": _hts_id()},
    )
    rows = payload.get("output2") or payload.get("output1") or payload.get("output") or []
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        rows = []
    return rows


def condition_stocks(seq: str) -> list[str]:
    _require_real()
    payload = kis_get(
        PATH_RESULT,
        tr_id=resolve_tr_id(TR_RESULT, "real"),
        query={"user_id": _hts_id(), "seq": str(seq).strip()},
    )
    out = payload.get("output2") or payload.get("output1") or payload.get("output") or []
    if isinstance(out, dict):
        out = [out]
    codes: list[str] = []
    for row in out:
        if not isinstance(row, dict):
            continue
        cd = str(row.get("mksc_shrn_iscd") or row.get("pdno") or row.get("iscd") or "").strip()
        if cd.isdigit():
            codes.append(cd.zfill(6))
    return codes


def condition_stocks_multi(seqs: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for seq in seqs:
        for code in condition_stocks(seq):
            if code in seen:
                continue
            seen.add(code)
            out.append(code)
    return out