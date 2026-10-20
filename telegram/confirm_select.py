"""승인 대기 목록의 번호 선택 입력 해석 — 매수·매도·패닉 추매·자연어 명령 확인 공용.

  y / yes / ㅛ        → 전체
  1 · 1,3 · 1 3 · 1-3 · 1~3 · 2번 · #2  → 해당 번호만 (나머지는 취소)
  n / no / ㅜ         → 전체 취소
번호처럼 보이지만 범위를 벗어난 입력(예: 목록 3건인데 '5')은 오류로 알려 주고 대기를 유지한다.
6자리 종목코드처럼 큰 수는 번호 입력으로 보지 않는다 (평소 명령으로 처리).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

YES_INPUTS = frozenset({"y", "yes", "ㅛ"})
NO_INPUTS = frozenset({"n", "no", "ㅜ"})
_NUMBER_INPUT = re.compile(r"^[#\d\s,~\-번]+$")
_TOKEN = re.compile(r"(\d+)\s*[~\-]\s*(\d+)|(\d+)")
_MAX_INDEX = 99  # 이보다 큰 수가 섞이면 번호 입력이 아님 (종목코드 등)


@dataclass
class Selection:
    kind: str  # all / pick / cancel / invalid / none
    indices: list[int] = field(default_factory=list)  # 0부터 (pick)
    error: str = ""


def parse_selection(text: str, count: int) -> Selection:
    norm = text.strip().lower()
    if norm in YES_INPUTS:
        return Selection("all", list(range(count)))
    if norm in NO_INPUTS:
        return Selection("cancel")
    if not norm or not _NUMBER_INPUT.match(norm) or not any(ch.isdigit() for ch in norm):
        return Selection("none")
    picked: list[int] = []
    for m in _TOKEN.finditer(norm):
        if m.group(3):
            lo = hi = int(m.group(3))
        else:
            lo, hi = sorted((int(m.group(1)), int(m.group(2))))
        if hi > _MAX_INDEX:
            return Selection("none")
        picked.extend(range(lo, hi + 1))
    bad = sorted({n for n in picked if not 1 <= n <= count})
    if bad:
        return Selection("invalid", error=f"번호 {', '.join(map(str, bad))} 은(는) 목록에 없습니다. 1~{count} 사이로 입력하세요.")
    return Selection("pick", sorted({n - 1 for n in picked}))


def pick(items: list, selection: Selection) -> tuple[list, list]:
    """(선택된 항목, 선택되지 않은 항목) — 목록 순서 유지."""
    chosen = set(selection.indices)
    return [x for i, x in enumerate(items) if i in chosen], [x for i, x in enumerate(items) if i not in chosen]


def selection_hint(count: int, action: str) -> str:
    """승인 메시지 안내 줄."""
    if count <= 1:
        return f"* {action}: [ y ] / 취소: [ n ]"
    return f"* 전체 {action}: [ y ] · 일부만 {action}: 번호 입력 (예: 1 또는 1,3 또는 1-2) · 취소: [ n ]"
