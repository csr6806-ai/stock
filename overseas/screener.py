"""미국 관심종목 추천 — 국내 watch_screener / recmtotal 과 동일 총점·리포트 구조.

  1) 일봉 4조건 (골든크로스·눌림목·거래량·RSI) — evaluate_conditions 공유
  2) 차트·수급대체·섹터·시황 100점 만점 가중 통합 (trading/total_score.py)
  3) news 옵션 · Panic 상한 · Threshold Guard
리포트는 recm_total._item_block / rank_summary 재사용.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd

from overseas.chart_eval import evaluate_us_stock
from overseas.flow_score import score_us_flow
from overseas.market import (
    get_us_market_status,
    market_key_for_stex,
    sector_from_market,
    us_regime_lines,
)
from overseas.quotes import fetch_quote, load_daily_frame
from overseas.watchlist import QUERY_INTERVAL_SEC, UsItem
from trading.ai_news_analyzer import analyze_news
from trading.kiwoom_tr_manager import FlowData
from trading.market_analyzer import MarketStatus
from trading.recm_scoring import DEFAULT_STRATEGY, STRATEGIES
from trading.recm_total import TotalItem, TotalResult, _item_block
from trading.report_format import format_rank_line, format_watch_scan_section
from trading.sector_analyzer import buy_fit
from trading.stock_recommender import StockScore
from trading.watch_screener import (
    CONDITION_RULES,
    CONDITION_TEXT,
    evaluate_conditions,
)
from utils.settings import get_us_watch_settings
from utils.tg_format import bold, esc, fold, italic

US_BADGE = "[US Watchlist]"
MIN_BARS = 61
DEFAULT_TOP_N = 3
_OTHERS_SHOWN = 7


@dataclass
class UsConditionHit:
    item: UsItem
    signals: list[str] = field(default_factory=list)
    misses: list[str] = field(default_factory=list)
    error: str = ""
    daily: pd.DataFrame | None = field(default=None, repr=False)
    industry: str = ""

    @property
    def code(self) -> str:
        return self.item.code

    @property
    def name(self) -> str:
        return self.item.name or self.item.code

    @property
    def passed(self) -> bool:
        return bool(self.signals) and not self.error

    @property
    def label(self) -> str:
        return self.item.label

    @property
    def miss_brief(self) -> str:
        return " · ".join(self.misses) if self.misses else "4조건 모두 미충족"


@dataclass
class UsScreen:
    total: TotalResult
    hits: list[UsConditionHit] = field(default_factory=list)
    include_all: bool = False

    @property
    def passed(self) -> list[UsConditionHit]:
        return [h for h in self.hits if h.passed]

    @property
    def unpassed(self) -> list[UsConditionHit]:
        return [h for h in self.hits if not h.passed and not h.error]

    @property
    def errors(self) -> list[UsConditionHit]:
        return [h for h in self.hits if h.error]

    def signals_of(self, code: str) -> list[str]:
        return next((h.signals for h in self.hits if h.code == code), [])


async def _filter_conditions(
    host: str, items: list[UsItem], progress: Callable[[str], None] | None
) -> list[UsConditionHit]:
    hits: list[UsConditionHit] = []
    for idx, item in enumerate(items, 1):
        if idx > 1:
            await asyncio.sleep(QUERY_INTERVAL_SEC)
        hit = UsConditionHit(item)
        try:
            # 종목명·업종 보강
            q = await asyncio.to_thread(fetch_quote, host, item.stex_tp, item.code)
            if q.ok:
                if q.name:
                    hit.item = UsItem(item.code, q.name, item.stex_tp, item.added_at)
                hit.industry = q.sector or ""
            await asyncio.sleep(QUERY_INTERVAL_SEC)
            hit.daily = await asyncio.to_thread(load_daily_frame, host, item.stex_tp, item.code)
            if hit.daily is None or hit.daily.empty or len(hit.daily) < MIN_BARS:
                hit.error = f"일봉 데이터 부족 ({0 if hit.daily is None else len(hit.daily)}일)"
            else:
                hit.signals, hit.misses = evaluate_conditions(hit.daily)
        except Exception as exc:
            hit.error = f"조회 실패: {exc}"
        hits.append(hit)
        if progress and idx % 5 == 0 and idx < len(items):
            progress(f"[us watch] 조건검색 {idx}/{len(items)} 완료")
    return hits


def _score_hit(
    hit: UsConditionHit,
    regimes: dict[str, MarketStatus],
    strategy: str,
) -> TotalItem | StockScore:
    """차트+수급 → TotalItem. 실패 시 StockScore(error/excluded)."""
    chart = evaluate_us_stock(hit.code, hit.name, hit.daily, strategy=strategy)
    if not chart.scored:
        return chart
    mkey = market_key_for_stex(hit.item.stex_tp)
    status = regimes.get(mkey)
    if status:
        chart.market = mkey
        chart.regime_label = status.state
        chart.regime_market = status.name
        chart.market_adjust = status.score
        chart.market_panic = status.panic
        chart.regime_lines = us_regime_lines(status)
    sector = sector_from_market(regimes, hit.item.stex_tp, hit.industry)
    chart.sector_fit = buy_fit(sector, hit.daily)
    mframe = status.frame if status else None
    sd = score_us_flow(hit.daily, mframe)
    data = FlowData(stk_cd=hit.code, stk_nm=hit.name)
    if hit.daily is not None and len(hit.daily):
        c = float(hit.daily["close"].iloc[-1])
        data.prices = [(str(hit.daily["date"].iloc[-1]), int(c) if c >= 1 else 1)]
    return TotalItem(chart, data, sd)


def screen_us_watchlist(
    host: str,
    items: list[UsItem],
    *,
    include_all: bool = False,
    news: bool = False,
    strategy: str = DEFAULT_STRATEGY,
    progress: Callable[[str], None] | None = None,
    source: str = "로컬 미국 관심종목",
) -> UsScreen:
    regimes = get_us_market_status(host)
    total = TotalResult("us", source, len(items), strategy, regimes, news=news)
    total.run_at = datetime.now()
    screen = UsScreen(total, include_all=include_all)
    if progress:
        from trading.total_score import weights_text

        progress(f"[us watch] {len(items)}종목 조건검색 → {weights_text()} (국내 수급 TR 없음)")
    screen.hits = asyncio.run(_filter_conditions(host, items, progress))
    targets = [h for h in screen.hits if not h.error and (include_all or h.passed)]
    if progress and targets:
        progress(
            f"[us watch] 조건 통과 {len(screen.passed)}/{len(items)} → {len(targets)}종목 채점 "
            f"(종목당 약 1~2초)"
        )
    ranked: list[TotalItem] = []
    for idx, hit in enumerate(targets, 1):
        out = _score_hit(hit, regimes, strategy)
        if isinstance(out, TotalItem):
            ranked.append(out)
        else:
            total.skipped.append(out)
        if progress and idx % 5 == 0 and idx < len(targets):
            progress(f"[us watch] 채점 {idx}/{len(targets)} 완료")
    if news and ranked:
        if progress:
            progress(f"[us watch] AI 뉴스 분석 중 ({len(ranked)}종목)")
        scores = analyze_news([(i.chart.code, i.chart.name) for i in ranked])
        for i in ranked:
            i.news = scores.get(i.chart.code)
    total.ranked = sorted(
        ranked, key=lambda i: (i.total, i.sd.total, i.chart.raw_total), reverse=True
    )
    return screen


def badge_html() -> str:
    return bold(US_BADGE)


def signal_text(signals: list[str]) -> str:
    return " · ".join(signals) if signals else "조건 미통과"


def screen_blocks(screen: UsScreen, top_n: int | None = None) -> list[str]:
    """국내 watch 와 동일: [1]스캔 결과 → 종목 상세 (시황은 종목별 환경·재료 > 시황 항목)."""
    cfg = get_us_watch_settings()
    top_n = top_n if top_n is not None else cfg["top_n"]
    min_score = cfg["min_score"]
    total = screen.total
    above = sum(1 for i in total.ranked if i.total >= min_score)
    strategy = STRATEGIES.get(total.strategy, total.strategy)
    when = f"{total.run_at:%m/%d %H:%M}"

    head = [
        badge_html(),
        *format_watch_scan_section(
            when=when,
            target_group=total.cond_name or "US Watchlist",
            strategy=strategy + (" + AI 뉴스" if total.news else "") + " · 수급 OHLCV 대체",
            found=total.found,
            passed=len(screen.passed),
            scored=len(total.ranked),
            buy_candidates=above,
            min_score=min_score,
            include_all=screen.include_all,
        ),
    ]
    if not total.ranked:
        reason = (
            "조건을 통과한 종목이 없습니다."
            if not screen.include_all
            else "채점 가능한 종목이 없습니다."
        )
        return ["\n".join(head + ["", esc(reason)] + _tail(screen))]

    blocks = ["\n".join(head)]

    for rank, item in enumerate(total.ranked[:top_n], 1):
        signals = signal_text(screen.signals_of(item.chart.code))
        buy_tag = f"관심 후보 (총점 {min_score}↑)" if item.total >= min_score else ""
        blocks.append(
            _item_block(
                rank,
                item,
                currency="USD",
                signals=signals,
                buy_tag=buy_tag,
                show_holding=False,
            )
        )

    rest = total.ranked[top_n : top_n + _OTHERS_SHOWN]
    tail: list[str] = []
    if rest:
        tail.append(bold("그 외 순위"))
        for rank, item in enumerate(rest, top_n + 1):
            signals = signal_text(screen.signals_of(item.chart.code))
            tail.append(
                format_rank_line(rank, item, signals=signals, buy=item.total >= min_score)
            )
    blocks.append("\n".join(tail + _tail(screen)))
    return blocks


def _tail(screen: UsScreen) -> list[str]:
    lines: list[str] = []
    if not screen.include_all and screen.unpassed:
        rows = [f"{h.label}: {h.miss_brief}" for h in screen.unpassed[:30]]
        if len(screen.unpassed) > 30:
            rows.append(f"... 외 {len(screen.unpassed) - 30}종목")
        lines += [
            bold(f"조건 미통과 {len(screen.unpassed)}종목") + f" — {esc(CONDITION_TEXT)}",
            *[esc(r) for r in CONDITION_RULES],
            fold(rows),
        ]
    excluded = [f"{s.name}({s.code}): {s.excluded or s.error}" for s in screen.total.skipped]
    excluded += [f"{h.label}: {h.error}" for h in screen.errors]
    if excluded:
        lines.append(bold(f"제외/실패 {len(excluded)}종목"))
        lines.append(fold(excluded))
    lines.append(
        italic(
            "예: us watch recm {그룹} · us watch analyze {그룹} [news] · "
            "공식은 국내 watch recm 과 동일 (수급만 OHLCV 대체)"
        )
    )
    return lines
