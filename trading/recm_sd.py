"""recmsd — 조건검색 종목 전체에 analyze(수급·공매도 심층 9개 영역)를 적용해 종합 점수순으로 추천.

순위: 종합 점수(상·하한 없음) → 주포 포지션 점수 → 외인·기관 점수.
조건검색 결과가 max_stocks 를 넘으면 앞에서부터 max_stocks 종목만 분석한다 (종목당 TR 7회 · 약 5초).
"""

from __future__ import annotations

from collections.abc import Callable

from trading.kiwoom_tr_manager import FlowData
from trading.market_analyzer import get_market_status, market_panel_html
from trading.nextday_pick import PickResult, candidate_block, run_pick
from trading.smart_score import SmartScore
from utils.condition_names import condition_label
from utils.tg_format import POSITIVE_MIN, bold, esc, italic, level_icon

DEFAULT_MAX_STOCKS = 30
MAX_STOCKS_LIMIT = 40
DEFAULT_TOP_N = 3
_OTHERS_SHOWN = 7


def _rank_key(item: tuple[FlowData, SmartScore]) -> tuple[int, int, int]:
    score = item[1]
    return (score.total, score.points("leader"), score.points("smart"))


def run_sd(
    host: str,
    cond_seq: str,
    *,
    max_stocks: int = DEFAULT_MAX_STOCKS,
    progress: Callable[[str], None] | None = None,
) -> PickResult:
    markets = get_market_status(host)
    result = run_pick(host, cond_seq, progress=progress, max_stocks=max_stocks, rank_key=_rank_key, tag="recmsd")
    result.markets = markets
    return result


def sd_blocks(result: PickResult, top_n: int = DEFAULT_TOP_N) -> list[str]:
    """텔레그램 HTML 블록 목록."""
    cond = condition_label(result.cond_seq, result.cond_name)
    head = [
        market_panel_html(result.markets, "info"),
        "",
        "====================", bold("[1] 수급 분석 추천 (recmsd)"), "====================",
        italic(f"{result.run_at:%m/%d %H:%M} · {cond}"),
    ]
    if not result.found:
        return ["\n".join(head + ["조건검색 결과 종목이 없습니다."])]
    positive = sum(1 for _, s in result.ranked if s.total >= POSITIVE_MIN)
    head.append(
        esc(
            f"조건검색 {result.found}종목 → 분석 {len(result.ranked)}"
            + (f" · 실패 {len(result.failed)}" if result.failed else "")
            + (f" · 초과 제외 {result.skipped}" if result.skipped else "")
        )
        + f" · 매수 긍정적({POSITIVE_MIN}↑) {bold(f'{positive}종목')}"
    )
    head.append(italic("순위: analyze 종합 점수 → 주포 포지션 → 외인·기관"))
    if not result.ranked:
        return ["\n".join(head + ["분석 가능한 종목이 없습니다."])]

    top = result.ranked[:top_n]
    blocks = ["\n".join(head)]
    blocks += [candidate_block(rank, data, score) for rank, (data, score) in enumerate(top, 1)]
    others = result.ranked[top_n : top_n + _OTHERS_SHOWN]
    tail: list[str] = []
    if others:
        tail.append(bold("그 외 순위"))
        tail += [
            f"{level_icon(score.total)} {rank}. {esc(data.label)} {bold(f'{score.total}점')} · {esc(score.conclusion)}"
            for rank, (data, score) in enumerate(others, top_n + 1)
        ]
    if result.failed:
        tail.append(f"[ERR] 조회 실패: {esc(', '.join(result.failed))}")
    tail.append(italic("상세: analyze {종목} · 매수 판단은 직접 확인 후 진행"))
    blocks.append("\n".join(tail))
    return blocks
