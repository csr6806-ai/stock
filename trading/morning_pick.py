"""오전 매수 후보 — 장중(기본 09:30) 조건검색 종목을 그 시점 시세·수급으로 새로 채점해 매수 후보를 보낸다.

  전날 '내일의 매수 후보(pick)' 목록과 비교하지 않는다 — 매번 조건검색 → analyze(run_pick) 로 새로 선정.
  run_morning(host, ...) : run_pick 결과를 판정 · 매수 추천 우선 재순위
판정: NEUTRAL_MIN(45)점 미만 [SKIP] 매수 제외 · 하방 주포 추세 [WATCH] 관망 ·
      POSITIVE_MIN(60)점 이상 [OK] 매수 추천 · 그 외 [WATCH] 관망
수급은 장중 잠정치(당일 누적)라 장 마감 후 확정치와 다를 수 있다.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from trading.kiwoom_tr_manager import FlowData
from trading.nextday_pick import _rank_key, candidate_block, run_pick
from trading.smart_score import SmartScore
from utils.condition_names import condition_label
from utils.tg_format import NEUTRAL_MIN, POSITIVE_MIN, bold, esc, italic


@dataclass
class MorningItem:
    data: FlowData
    score: SmartScore

    @property
    def verdict(self) -> tuple[str, str]:
        """(태그, 판정)."""
        total = self.score.total
        if total < NEUTRAL_MIN:
            return "[SKIP]", "매수 제외"
        if self.score.downtrend:
            return "[WATCH]", "관망 (하방 주포 추세)"
        if total >= POSITIVE_MIN:
            return "[OK]", "매수 추천"
        return "[WATCH]", "관망"

    @property
    def recommended(self) -> bool:
        return self.verdict[0] == "[OK]"


@dataclass
class MorningResult:
    cond_seq: str
    cond_name: str = ""
    found: int = 0
    items: list[MorningItem] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    skipped: int = 0
    top_n: int = 3
    run_at: datetime = field(default_factory=datetime.now)


def _sort_key(item: MorningItem) -> tuple:
    return (item.recommended, *_rank_key((item.data, item.score)))


def run_morning(
    host: str,
    cond_seq: str,
    top_n: int,
    *,
    require_today: bool = False,
    progress: Callable[[str], None] | None = None,
) -> MorningResult:
    """조건검색 → 종목별 analyze(지금 시세·당일 잠정 수급) → 판정·순위. require_today 면 휴장일에 MarketClosedError."""
    pick = run_pick(host, cond_seq, require_today=require_today, progress=progress, tag="morning")
    result = MorningResult(
        cond_seq, pick.cond_name, pick.found, failed=list(pick.failed), skipped=pick.skipped, top_n=top_n,
    )
    result.items = sorted((MorningItem(d, s) for d, s in pick.ranked), key=_sort_key, reverse=True)
    return result


def morning_blocks(result: MorningResult) -> list[str]:
    """텔레그램 HTML 블록 목록."""
    cond = condition_label(result.cond_seq, result.cond_name)
    head = [
        "====================", bold("[1] 오전 매수 후보 (Morning Pick)"), "====================",
        italic(f"{result.run_at:%m/%d %H:%M} 기준 · {cond}"),
    ]
    if not result.found:
        return ["\n".join(head + ["조건검색 결과 종목이 없습니다."])]
    if not result.items:
        return ["\n".join(head + ["분석 가능한 종목이 없습니다."])]

    picks = [i for i in result.items if i.recommended][: result.top_n]
    rest = [i for i in result.items if i not in picks]
    counts = {tag: sum(i.verdict[0] == tag for i in result.items) for tag in ("[OK]", "[WATCH]", "[SKIP]")}
    head.append(
        esc(
            f"조건검색 {result.found}종목 → 분석 {len(result.items)}"
            + (f" · 초과 제외 {result.skipped}" if result.skipped else "")
            + f" · [OK] 매수 추천 {counts['[OK]']} · [WATCH] 관망 {counts['[WATCH]']} · [SKIP] 제외 {counts['[SKIP]']}"
        )
    )
    head.append(
        italic(
            f"{result.run_at:%H:%M} 시세·당일 잠정 수급으로 새로 채점 · {POSITIVE_MIN}점↑ 추천 · "
            f"하방 주포는 관망 · {NEUTRAL_MIN}점 미만 제외"
        )
    )
    blocks = ["\n".join(head)]
    if picks:
        blocks += [candidate_block(rank, i.data, i.score) for rank, i in enumerate(picks, 1)]
    else:
        blocks.append(esc("> 지금 매수 추천 종목이 없습니다. (모두 관망·제외)"))

    tail: list[str] = []
    if rest:
        tail.append(bold("관망·제외"))
        for i in rest:
            icon, verdict = i.verdict
            tail.append(f"{icon} {esc(i.data.label)} {bold(f'{i.score.total}점')} · {esc(verdict)}")
    if result.failed:
        tail.append(f"[ERR] 조회 실패: {esc(', '.join(result.failed))}")
    tail.append(
        italic("수급은 장중 잠정치 · 매수 판단은 직접 확인 후 진행 (예: buy 종목 max 금액 · 상세: analyze 종목)")
    )
    blocks.append("\n".join(tail))
    return blocks
