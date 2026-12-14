"""오전 매수 후보 — 장중(기본 09:30) 조건검색 종목을 그 시점 시세·수급으로 새로 채점해 매수 후보를 보낸다.

  전날 '내일의 매수 후보(pick)' 목록과 비교하지 않는다 — 매번 조건검색 → analyze(run_pick) 로 새로 선정.
  run_morning(host, ...) : run_pick 결과를 판정 · 매수 추천 우선 재순위
판정: NEUTRAL_MIN(45)점 미만 [SKIP] 매수 제외 · 하방 주포 추세 [WATCH] 관망 ·
      ok_min_score(기본 POSITIVE_MIN 60, 약세장 시 +bonus)점 이상 [OK] 매수 추천 · 그 외 [WATCH] 관망
시초가 갭 ≥ entry_guard.gap_pct 인 [OK] 종목은 즉시 매수 대신 pending_gap_queue 로 보류.
수급은 장중 잠정치(당일 누적)라 장 마감 후 확정치와 다를 수 있다.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from trading.gap_queue import classify_by_gap, enqueue, format_gap_filter_report, gap_pct
from trading.kiwoom_tr_manager import FlowData
from trading.nextday_pick import (
    _evaluate_regime,
    _filter_header_lines,
    _pick_filter_cfg,
    _rank_key,
    candidate_block,
    effective_ok_min_score,
    effective_top_n,
    run_pick,
)
from trading.smart_score import SmartScore
from trading.swap_rebalance import BuyRow, propose_rebalance_swaps
from utils.condition_names import condition_label
from utils.tg_format import NEUTRAL_MIN, POSITIVE_MIN, bold, esc, italic


@dataclass
class MorningItem:
    data: FlowData
    score: SmartScore
    gap_pct: float = 0.0
    gap_deferred: bool = False
    ok_min_score: int = POSITIVE_MIN

    @property
    def verdict(self) -> tuple[str, str]:
        """(태그, 판정)."""
        total = self.score.total
        if total < NEUTRAL_MIN:
            return "[SKIP]", "매수 제외"
        if self.score.downtrend:
            return "[WATCH]", "관망 (하방 주포 추세)"
        if total >= self.ok_min_score:
            if self.gap_deferred:
                return "[GAP]", f"갭 대기 (시초가 {self.gap_pct:+.2f}%)"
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
    gap_deferred: list[tuple[MorningItem, float]] = field(default_factory=list)
    swap_lines: list[str] = field(default_factory=list)
    excluded_held: list[str] = field(default_factory=list)
    excluded_sector: list[str] = field(default_factory=list)
    event_warnings: list[str] = field(default_factory=list)
    regime_note: str = ""
    ok_min_score: int = POSITIVE_MIN
    markets: dict = field(default_factory=dict)


def _sort_key(item: MorningItem) -> tuple:
    return (item.recommended, *_rank_key((item.data, item.score)))


def gap_from_flow(data: FlowData) -> float:
    """장중 FlowData 가격 시계열로 시초·현재 갭 추정 (prices[0]=당일, [1]=전일 종가)."""
    if len(data.prices) < 2:
        return 0.0
    return gap_pct(data.prices[0][1], data.prices[1][1])


def run_morning(
    host: str,
    cond_seq: str,
    top_n: int,
    *,
    require_today: bool = False,
    progress: Callable[[str], None] | None = None,
) -> MorningResult:
    """조건검색 → 종목별 analyze(지금 시세·당일 잠정 수급) → 판정·순위. require_today 면 휴장일에 MarketClosedError."""
    pick = run_pick(
        host,
        cond_seq,
        require_today=require_today,
        progress=progress,
        tag="morning",
        pick_mode="morning",
        top_n=top_n,
    )
    cfg = _pick_filter_cfg()
    _, bear = _evaluate_regime(pick.markets)
    ok_min = pick.ok_min_score or effective_ok_min_score(cfg, bear=bear)
    capped_n = pick.effective_top_n
    if capped_n is None:
        capped_n = effective_top_n(top_n, cfg, event_warnings=pick.event_warnings, bear=bear)

    result = MorningResult(
        cond_seq,
        pick.cond_name,
        pick.found,
        failed=list(pick.failed),
        skipped=pick.skipped,
        top_n=capped_n,
        excluded_held=list(pick.excluded_held),
        excluded_sector=list(pick.excluded_sector),
        event_warnings=list(pick.event_warnings),
        regime_note=pick.regime_note,
        ok_min_score=ok_min,
        markets=dict(pick.markets or {}),
    )
    raw = [
        MorningItem(d, s, gap_pct=gap_from_flow(d), ok_min_score=ok_min)
        for d, s in pick.ranked
    ]
    # [OK] 후보만 갭 분류 — 과열은 대기 큐 (약세장 시 ok_min 상향 반영)
    ok_items = [i for i in raw if i.score.total >= ok_min and not i.score.downtrend]
    split = classify_by_gap(ok_items, gap_of=lambda i: i.gap_pct)
    deferred_codes = {i.data.stk_cd for i, _ in split.deferred}
    for item, g in split.deferred:
        item.gap_pct = g
        item.gap_deferred = True
        enqueue(
            item.data.stk_cd,
            name=item.data.stk_nm,
            gap=g,
            score=item.score.total,
            source="morning",
            now=result.run_at,
        )
    for item in raw:
        if item.data.stk_cd in deferred_codes:
            item.gap_deferred = True
    result.items = sorted(raw, key=_sort_key, reverse=True)
    result.gap_deferred = [(i, i.gap_pct) for i in result.items if i.gap_deferred]
    result.swap_lines = _swap_lines_for_morning(host, result)
    return result


def _swap_lines_for_morning(host: str, result: MorningResult) -> list[str]:
    """보유 대비 신규 추천 교체 후보 (매도 진단 없이 섹터 초과만 반영). 실패 시 빈 목록."""
    try:
        from trading.portfolio_manager import try_portfolio
        from trading.swap_rebalance import holdings_from_portfolio

        pf = try_portfolio(host, refresh=False)
        if pf is None:
            return []
        holdings = holdings_from_portfolio(pf, host=host)
        buys = [
            BuyRow(code=i.data.stk_cd, name=i.data.stk_nm, buy_score=i.score.total)
            for i in result.items
            if i.recommended or i.gap_deferred
        ][: max(result.top_n * 2, 6)]
        return propose_rebalance_swaps(holdings, buys).lines
    except Exception as exc:
        print(f"[morning] 교체 후보 산출 실패: {exc}", flush=True)
        return []


def morning_blocks(result: MorningResult) -> list[str]:
    """텔레그램 HTML 블록 목록 (이모지 없음)."""
    # PickResult 호환 헤더용 어댑터
    from trading.nextday_pick import PickResult

    adapter = PickResult(
        cond_seq=result.cond_seq,
        cond_name=result.cond_name,
        found=result.found,
        run_at=result.run_at,
        markets=result.markets,
        excluded_held=list(result.excluded_held),
        excluded_sector=list(result.excluded_sector),
        event_warnings=list(result.event_warnings),
        regime_note=result.regime_note,
        ok_min_score=result.ok_min_score,
        effective_top_n=result.top_n,
    )
    head = _filter_header_lines(adapter, title="장전 오전 추천", effective_n=result.top_n)
    head.append(italic(f"{result.run_at:%m/%d %H:%M} 기준 · {condition_label(result.cond_seq, result.cond_name)}"))
    if not result.found:
        return ["\n".join(head + ["조건검색 결과 종목이 없습니다."])]
    if not result.items:
        return ["\n".join(head + ["분석 가능한 종목이 없습니다."])]

    picks = [i for i in result.items if i.recommended][: result.top_n]
    rest = [i for i in result.items if i not in picks]
    counts = {
        tag: sum(i.verdict[0] == tag for i in result.items)
        for tag in ("[OK]", "[GAP]", "[WATCH]", "[SKIP]")
    }
    head.append(
        esc(
            f"조건검색 {result.found}종목 → 분석 {len(result.items)}"
            + (f" · 초과 제외 {result.skipped}" if result.skipped else "")
            + f" · [OK] {counts['[OK]']} · [GAP] {counts['[GAP]']} · [WATCH] {counts['[WATCH]']} · [SKIP] {counts['[SKIP]']}"
        )
    )
    head.append(
        italic(
            f"{result.run_at:%H:%M} 시세·당일 잠정 수급으로 새로 채점 · {result.ok_min_score}점↑ 추천 · "
            f"하방 주포는 관망 · {NEUTRAL_MIN}점 미만 제외 · 시초가 갭 과열은 대기 큐"
        )
    )
    deferred_labels = [(i.data.label, g) for i, g in result.gap_deferred]
    gap_report = format_gap_filter_report(
        total=len([i for i in result.items if i.score.total >= result.ok_min_score and not i.score.downtrend]),
        immediate_n=len(picks),
        deferred=deferred_labels,
        swaps=result.swap_lines or None,
    )
    blocks = ["\n".join(head), esc(gap_report)]
    if picks:
        blocks += [candidate_block(rank, i.data, i.score) for rank, i in enumerate(picks, 1)]
    else:
        blocks.append(esc("> 지금 즉시 진입 추천 종목이 없습니다. (관망·갭 대기·제외)"))

    tail: list[str] = []
    if rest:
        tail.append(bold("관망·갭 대기·제외"))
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
