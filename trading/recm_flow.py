"""
recm 7번째 항목 — 수급·공매도 심층 (analyze 엔진 재사용).

1차 채점(①~⑤ + 시장 보정) 상위 DEEP_TOP_N 종목만 analyze 6개 TR
(투자자·프로그램·공매도·외국인지분·신용·대차)을 조회해 심층 점수(0~100)를 1~5점으로 환산한다.
종목당 TR 7회(약 5초)라 전 종목 대신 추천 후보권만 평가하며, 나머지 종목은 미평가(항목 수에서 제외).

  5점: 심층 75↑ · 4점: 60~74 · 3점: 45~59 · 2점: 30~44 · 1점: 30 미만
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from trading.kiwoom_tr_manager import fetch_flow_data
from trading.smart_score import CATEGORIES, ai_digest, calculate_smart_score

if TYPE_CHECKING:
    from trading.stock_recommender import StockScore

DEEP_TOP_N = 10
_ITEM_THRESHOLDS = ((75, 5), (60, 4), (45, 3), (30, 2))


def flow_item_score(total: int) -> int:
    for threshold, score in _ITEM_THRESHOLDS:
        if total >= threshold:
            return score
    return 1


def apply_flow_scores(
    ranked: list[StockScore],
    host: str,
    progress: Callable[[str], None] | None = None,
) -> str:
    """1차 순위순 ranked 의 앞 DEEP_TOP_N 종목에 flow·flow_total·flow_digest·details['flow'] 를 채운다.
    반환: 보고서용 상태 문구."""
    targets = ranked[:DEEP_TOP_N]
    done = 0
    for idx, s in enumerate(targets, start=1):
        data = fetch_flow_data(host, s.code, s.name)
        if not data.has_any:
            s.details["flow"] = "심층 데이터 조회 실패 → 미평가"
            continue
        score = calculate_smart_score(data)
        s.flow = flow_item_score(score.total)
        s.flow_total = score.total
        s.flow_digest = ai_digest(score)
        breakdown = " · ".join(f"{label} {score.points(key):+d}" for key, label, _ in CATEGORIES)
        lines = [f"심층 {score.total}/100점 ({score.conclusion}) → {s.flow}점", breakdown]
        lines += [f"+ {f.text}" for f in score.positives[:2]]
        lines += [f"− {f.text}" for f in score.negatives[:2]]
        if score.missing:
            lines.append(f"조회 실패: {', '.join(score.missing)} (중립 처리)")
        s.details["flow"] = "\n".join(lines)
        done += 1
        if progress:
            progress(f"[recm] 심층 {idx}/{len(targets)} {s.name}({s.code}) {score.total}점 → {s.flow}점")
    if not targets:
        return ""
    return f"수급·공매도 심층: 1차 상위 {len(targets)}종목 중 {done}종목 평가 (그 외 종목은 미평가)"
