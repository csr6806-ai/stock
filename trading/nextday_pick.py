"""내일의 매수 후보 — 장 마감 후 조건검색 종목 전체에 analyze(주포 60일 평단가 지지선 포함)를 적용해 상위 N개 선정.

순위: 주포 지지선 가점(+) 종목 우선 → 종합 점수 → 주포 지지선 점수.
조건검색 결과가 MAX_STOCKS 를 넘으면 앞에서부터 MAX_STOCKS 종목만 분석한다 (종목당 TR 7회 · 약 5초).
시초가 갭 필터는 익일 장전(morning)에서 적용 — 장 마감 리포트에는 후보·교체 현황만 요약한다.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from api.ka10172 import fetch_condition_stocks
from trading.gap_queue import format_gap_filter_report
from trading.kiwoom_tr_manager import FlowData, fetch_flow_data
from trading.smart_score import SmartScore, calculate_smart_score, score_breakdown_lines, support_watch
from trading.swap_rebalance import BuyRow, holdings_from_portfolio, propose_rebalance_swaps
from utils.condition_names import condition_label, condition_name
from utils.tg_format import bold, esc, fold, italic, level_icon, point_icon, under

MAX_STOCKS = 40
_OTHERS_SHOWN = 7


class MarketClosedError(RuntimeError):
    """오늘 거래 데이터가 없음 (휴장일)."""


@dataclass
class PickResult:
    cond_seq: str
    cond_name: str
    found: int
    ranked: list[tuple[FlowData, SmartScore]] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    skipped: int = 0
    run_at: datetime = field(default_factory=datetime.now)
    markets: dict = field(default_factory=dict)  # recmsd 시황 브리핑용 MarketStatus
    swap_lines: list[str] = field(default_factory=list)


def _rank_key(item: tuple[FlowData, SmartScore]) -> tuple[bool, int, int]:
    score = item[1]
    leader_pts = score.points("leader")
    return (leader_pts > 0, score.total, leader_pts)


def run_pick(
    host: str,
    cond_seq: str,
    *,
    require_today: bool = False,
    progress: Callable[[str], None] | None = None,
    max_stocks: int = MAX_STOCKS,
    rank_key: Callable[[tuple[FlowData, SmartScore]], tuple] = _rank_key,
    tag: str = "pick",
) -> PickResult:
    """조건검색 → 종목별 analyze → 순위. require_today 면 첫 종목에 오늘 시세가 없을 때 MarketClosedError."""
    stocks = fetch_condition_stocks(cond_seq)
    result = PickResult(cond_seq, condition_name(cond_seq), found=len(stocks))
    result.skipped = max(0, len(stocks) - max_stocks)
    targets = stocks[:max_stocks]
    today = datetime.now().strftime("%Y%m%d")

    scored: list[tuple[FlowData, SmartScore]] = []
    for idx, (code, name) in enumerate(targets, 1):
        data = fetch_flow_data(host, code, name)
        if require_today and not scored and data.prices and data.prices[0][0] != today:
            raise MarketClosedError(f"최근 거래일 {data.prices[0][0]} (오늘 {today} 데이터 없음)")
        if not data.has_any:
            result.failed.append(data.label)
        else:
            scored.append((data, calculate_smart_score(data)))
        if progress and idx % 10 == 0 and idx < len(targets):
            progress(f"[{tag}] {idx}/{len(targets)} 종목 분석 완료")
    result.ranked = sorted(scored, key=rank_key, reverse=True)
    result.swap_lines = _swap_lines_for_pick(host, result.ranked)
    return result


def _swap_lines_for_pick(host: str, ranked: list[tuple[FlowData, SmartScore]]) -> list[str]:
    try:
        from trading.portfolio_manager import try_portfolio

        pf = try_portfolio(host, refresh=False)
        if pf is None:
            return []
        holdings = holdings_from_portfolio(pf, host=host)
        buys = [BuyRow(code=d.stk_cd, name=d.stk_nm, buy_score=s.total) for d, s in ranked[:8]]
        return propose_rebalance_swaps(holdings, buys).lines
    except Exception as exc:
        print(f"[pick] 교체 후보 산출 실패: {exc}", flush=True)
        return []


def candidate_block(rank: int, data: FlowData, score: SmartScore) -> str:
    """후보 1종목 (HTML). Design Language: [N] / * / - / >.
    종목 요약(총점·주포 위치) → [점수 구성] 계산식 + 영역별 소계·항목 전부(항목 → 점수) → 체크 포인트."""
    lines = [
        f"[{rank}] {bold(data.label)}",
        f"* {level_icon(score.total)} {bold(f'{score.total}점 · {score.conclusion}')}",
    ]
    leader = score.leader
    if leader is None:
        section = next((s for s in score.sections if s.key == "leader"), None)
        lines.append(f"* 주포: {esc(section.summary if section else '주포 없음')}")
    else:
        span = f"{leader.days}일" if leader.adjusted else "60일"
        avg = f" · 평단 {bold(f'{leader.avg_price:,.0f}원')}" if leader.avg_price else " · 평단가 산출 불가"
        lines.append(f"* 주포: {bold(esc(leader.name))} ({span} {leader.net_amt / 100:+,.1f}억){avg}")
        if score.leader_distance:
            lines.append(f" - 현재 위치: {under(score.leader_distance)}")
    lines += score_breakdown_lines(score)
    watch = support_watch(score)
    if watch:
        lines.append(esc(f"> 체크: {watch}"))
    return "\n".join(lines)


def pick_blocks(result: PickResult, top_n: int) -> list[str]:
    """텔레그램 HTML 블록 목록."""
    cond = condition_label(result.cond_seq, result.cond_name)
    head = [
        "====================", bold("[1] 내일의 매수 후보 (Next Day Pick)"), "====================",
        italic(f"{result.run_at:%m/%d %H:%M} · {cond}"),
    ]
    if not result.found:
        return ["\n".join(head + ["조건검색 결과 종목이 없습니다."])]
    support = sum(1 for _, s in result.ranked if s.points("leader") > 0)
    head.append(
        esc(
            f"조건검색 {result.found}종목 → 분석 {len(result.ranked)}"
            + (f" · 실패 {len(result.failed)}" if result.failed else "")
            + (f" · 초과 제외 {result.skipped}" if result.skipped else "")
        )
        + f" · 주포 지지선 가점 {bold(f'{support}종목')}"
    )
    head.append(italic("순위: 주포 지지선 가점 종목 우선 → 종합 점수순"))
    if not result.ranked:
        return ["\n".join(head + ["분석 가능한 종목이 없습니다."])]

    top = result.ranked[:top_n]
    gap_report = format_gap_filter_report(
        total=len(top),
        immediate_n=len(top),
        deferred=[],
        swaps=result.swap_lines or None,
    )
    blocks = ["\n".join(head), esc(gap_report)]
    blocks += [candidate_block(rank, data, score) for rank, (data, score) in enumerate(top, 1)]
    others = result.ranked[top_n : top_n + _OTHERS_SHOWN]
    tail: list[str] = []
    if others:
        tail.append(bold("그 외 순위"))
        tail += [
            f"{level_icon(score.total)} {rank}. {esc(data.label)} {bold(f'{score.total}점')}"
            f" · 주포 {score.points('leader'):+d}"
            for rank, (data, score) in enumerate(others, top_n + 1)
        ]
    if result.failed:
        tail.append(f"[ERR] 조회 실패: {esc(', '.join(result.failed))}")
    tail.append(italic("상세: analyze {종목} · 매수 판단은 직접 확인 후 진행"))
    blocks.append("\n".join(tail))
    return blocks
