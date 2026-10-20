"""kt00004 응답 필드명 정규화 (명세·구버전 JSON 혼용)."""

from __future__ import annotations


def pick_field(data: dict, *keys: str) -> str:
    for key in keys:
        if key not in data:
            continue
        value = data[key]
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def holdings_rows(result: dict) -> list:
    rows = result.get("acnt_evlt_dtl") or result.get("stk_acnt_evlt_prst") or []
    return rows if isinstance(rows, list) else []


def holding_pl_amt(item: dict) -> str:
    return pick_field(item, "pl_amt", "evltv_prft", "evlt_prft")


def holding_pl_rt(item: dict) -> str:
    return pick_field(item, "pl_rt", "prft_rt", "flu_rt")
