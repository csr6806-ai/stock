"""조건검색 목록(CNSRLST) 갱신 — HTS 저장본과 번호·이름 동기화."""

from __future__ import annotations

from api.ka10171 import fn_ka10171, parse_condition_entries
from utils.condition_names import apply_fetched


def normalize_cond_seq(raw: str) -> str:
    s = str(raw).strip()
    if s.isdigit():
        return str(int(s))
    return s


def refresh_condition_catalog() -> dict[str, str]:
    """CNSRLST 1회 → {seq: name} + condition_names.json 즉시 갱신."""
    result = fn_ka10171()
    if str(result.get("return_code")) not in ("0", "0.0"):
        msg = result.get("return_msg") or "조건식 목록 조회 실패"
        raise RuntimeError(msg)
    names = {
        normalize_cond_seq(seq): name.strip()
        for seq, name in parse_condition_entries(result)
        if str(seq).strip() and str(name).strip()
    }
    if names:
        apply_fetched(names)
    return names