"""watch recm/analyze — Gemini CIO 2차 패스 (점수 숏리스트 정성 검토).

주문 없음. expert_review BUY 패널 재사용.
"""

from __future__ import annotations

from trading.expert_review import SIDE_BUY, ReviewItem, ReviewResult, review_orders


def apply_watch_cio(screen, *, progress=None) -> ReviewResult | None:
    """상위 cio_top_n 종목 CIO 검토. advisory=주석 · rerank=순위 재배치. SKIP 시 None."""
    from utils.settings import get_watch_settings

    cfg = get_watch_settings()
    mode = str(cfg.get("gemini_cio", "advisory") or "off").lower()
    if mode not in ("advisory", "rerank"):
        return None
    top_n = max(1, int(cfg.get("cio_top_n", 5)))
    ranked = list(screen.total.ranked[:top_n])
    if not ranked:
        return None
    if progress:
        progress(f"[watch] AI CIO 2차 검토 중 ({len(ranked)}종목 · {mode})")
    items = [
        ReviewItem(
            key=i.chart.code,
            label=f"{i.chart.name}({i.chart.code})",
            side=SIDE_BUY,
            order=f"총점 {i.total} · watch {'buy후보' if i.total >= cfg['min_score'] else '관찰'}",
            evidence=[
                f"총점 {i.total}",
                f"수급 {getattr(i.sd, 'total', '')} · 차트 {getattr(i.chart, 'raw_total', '')}",
            ],
        )
        for i in ranked
    ]
    context = f"watch {'analyze' if screen.include_all else 'recm'} · 관심종목 숏리스트 CIO"
    review = review_orders(items, context=context)
    screen.cio_review = review
    notes: dict[str, str] = {}
    if review.skipped:
        screen.cio_notes = notes
        screen.cio_summary = f"CIO SKIP — {review.skipped}"
        return review
    for code, v in review.verdicts.items():
        notes[code] = f"{v.verdict} ({v.confidence}%) — {v.summary}"
    screen.cio_notes = notes
    if mode == "rerank" and review.verdicts:
        order = {"APPROVE": 0, "CAUTION": 1, "REJECT": 2}
        head = ranked
        tail = list(screen.total.ranked[top_n:])
        head.sort(
            key=lambda i: (
                order.get((review.verdicts.get(i.chart.code).verdict if review.verdicts.get(i.chart.code) else ""), 1),
                -i.total,
            )
        )
        screen.total.ranked = head + tail
        screen.cio_summary = f"CIO rerank · 상위 {len(ranked)}종목 재배치"
    else:
        n_a = sum(1 for v in review.verdicts.values() if v.verdict == "APPROVE")
        n_c = sum(1 for v in review.verdicts.values() if v.verdict == "CAUTION")
        n_r = sum(1 for v in review.verdicts.values() if v.verdict == "REJECT")
        screen.cio_summary = f"CIO advisory · APPROVE {n_a} · CAUTION {n_c} · REJECT {n_r}"
    return review
