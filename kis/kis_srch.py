"""kis srch — FHKST01010100 현재가 기반 종목 요약."""

from __future__ import annotations

from kis.kis_account import _float, _int
from kis.kis_quote import inquire_price
from kis.kis_symbol import resolve_symbol
from trading.report_format import section_title


def build_srch_report(query: str) -> str:
    code = resolve_symbol(query)
    payload = inquire_price(code)
    out = payload.get("output") or {}
    if not isinstance(out, dict):
        out = {}
    from utils.stock_lookup import lookup_stock_name

    cached = lookup_stock_name(code)
    name = cached or str(out.get("hts_kor_isnm") or out.get("prdt_abrv_name") or query).strip()
    pr = _int(out.get("stck_prpr"))
    diff = _int(out.get("prdy_vrss"))
    rate = out.get("prdy_ctrt") or "-"
    vol = _int(out.get("acml_vol"))
    high = _int(out.get("stck_hgpr"))
    low = _int(out.get("stck_lwpr"))
    per = out.get("per") or out.get("perx") or "-"
    eps = out.get("eps") or "-"
    lines = [
        *section_title(1, f"한투 종목 조회 · {name}"),
        f"종목명: {name} ({code})",
        f"현재가: {pr:,} 원",
        f"등락: {diff:+,} 원 · {rate}%",
        f"고가/저가: {high:,} / {low:,}",
        f"거래량: {vol:,} 주",
        f"PER/EPS: {per} / {eps}",
        "> API: 주식현재가 시세 (FHKST01010100)",
    ]
    return "\n".join(lines)