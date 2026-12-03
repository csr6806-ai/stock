"""조건검색 목록(CNSRLST) 갱신 — HTS 저장본과 번호·이름 동기화."""

from __future__ import annotations

from api.ka10171 import fn_ka10171, parse_condition_entries
from utils.condition_names import apply_fetched


def normalize_cond_seq(raw: str) -> str:
    s = str(raw).strip()
    if s.isdigit():
        return str(int(s))
    return s


def parse_cond_seq_list(raw: str) -> list[str]:
    """'0,1,2' · '0 1 2' · '0' → 중복 제거된 조건식 번호 목록 (콤마·공백 구분)."""
    import re

    text = (raw or "").strip().replace("，", ",")
    if not text:
        raise ValueError("조건식 번호가 비었습니다.")
    parts = [p for p in re.split(r"[\s,]+", text) if p]
    if not parts:
        raise ValueError("조건식 번호가 비었습니다.")
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        if not p.isdigit():
            raise ValueError(f"조건식번호는 숫자(콤마·공백 구분)만 가능합니다. (입력: {p})")
        seq = normalize_cond_seq(p)
        if seq not in seen:
            seen.add(seq)
            out.append(seq)
    return out


def condition_labels(seqs: list[str]) -> str:
    from utils.condition_names import condition_name

    if len(seqs) == 1:
        return condition_name(seqs[0]) or f"조건식 {seqs[0]}번"
    bits = [f"{s}({condition_name(s) or '?'})" for s in seqs]
    return " + ".join(bits)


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