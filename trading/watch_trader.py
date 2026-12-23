"""watch buy — 관심종목 풀만 대상으로 auto buy 와 같은 순차 배정(Cascading) 매수.

  관심종목 조건검색(watch_screener) 통과 종목을 recmtotal 기준 채점 → 총점 ≥ watchlist.min_score 만 후보
  이후는 auto buy 와 동일한 안전장치를 그대로 쓴다 (trading/auto_buy 함수 재사용):
    시황 게이트(소속 시장 Panic → 일반 매수 차단·패닉 추매 검토 · Bear 배정 90%) · 섹터 나홀로 상승 70%
    3분할 매수(fractional_manager, 3/3 완료 차단·체결 확인 후 단계 기록) · 계좌 최대 비중 20%(portfolio_manager)
    보유 종목 추매 타당성 검증(물타기 차단) · 블랙리스트·쿨다운·보유 종목 상한 · 진입 필터(entry_guard)
    · 접수 즉시 자동 청산(손절·익절·트레일링) 감시 등록
  주문 전략 태그는 watch_buy (매매 로그 CSV 의 전략 열).
watch sell 은 auto_sell.run_diagnosis(codes=관심종목) 를 그대로 쓴다 (telegram/commands/watch_cmd.py).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from trading.auto_buy import (
    AutoBuyError,
    AutoBuyResult,
    _buy_from_total,
    _rank_lines,
    panic_report_lines,
    passes_min_score,
    prepare_panic_pending,
)
from trading.signal_log import record_buy_decisions
from trading.fractional_manager import MAX_STEP, manager as fractional
from trading.market_analyzer import get_market_status, market_panel_lines
from trading.portfolio_manager import MAX_WEIGHT_PCT, get_portfolio
from trading.recm_total import TotalItem
from trading.watch_screener import (
    CONDITION_HEADER,
    CONDITION_RULES,
    CONDITION_TEXT,
    WATCH_BADGE,
    WatchScreen,
    screen_watchlist,
    signal_text,
)
from trading.watchlist_manager import WatchItem, manager as watchlist
from utils.settings import get_auto_buy_settings, get_watch_settings

STRATEGY_TAG = "watch_buy"
_run_lock = threading.Lock()


@dataclass
class WatchBuyResult:
    buy: AutoBuyResult
    registered: int = 0
    screen: WatchScreen | None = None
    below: list[TotalItem] = field(default_factory=list)  # 조건 통과·채점됐지만 min_score 미만
    source: str = "등록된 관심종목"
    timing_held: list[tuple[str, str, str]] = field(default_factory=list)
    post_errors: list[str] = field(default_factory=list)
    screen_sec: float = 0.0
    buy_sec: float = 0.0


def run_watch_buy(
    host: str,
    budget: int,
    progress: Callable[[str], None] | None = None,
    *,
    news: bool = False,
    items: list[WatchItem] | None = None,
    source: str = "",
) -> WatchBuyResult:
    """items: 대상 종목 (생략 시 로컬 관심종목) · source: 리포트 대상 표기 (예: 영웅문 관심그룹 '지수')."""
    items = watchlist.items() if items is None else items
    if not items:
        raise AutoBuyError("대상 관심종목이 없습니다. watch add {종목} 또는 watch import {영웅문 그룹명} 으로 등록해 주세요.")
    acquired = _run_lock.acquire(blocking=False)
    if not acquired:
        raise AutoBuyError("이미 관심종목 매수 실행이 진행 중입니다.")
    try:
        return _run_watch_buy_locked(
            host, budget, progress, news=news, items=items, source=source
        )
    finally:
        _run_lock.release()


def _run_watch_buy_locked(
    host: str,
    budget: int,
    progress: Callable[[str], None] | None,
    *,
    news: bool,
    items: list[WatchItem],
    source: str,
) -> WatchBuyResult:
    min_score = get_watch_settings()["min_score"]
    cfg = get_auto_buy_settings()
    result = AutoBuyResult(budget, "watch", min_score, news=news, panic_mode=cfg["panic_mode"])
    out = WatchBuyResult(result, registered=len(items), source=source or "등록된 관심종목")

    try:
        result.markets = get_market_status(host)
    except Exception as exc:
        result.markets = {}
        out.post_errors.append(f"시황 조회 실패(기본 진행): {exc}")
    try:
        portfolio = get_portfolio(host, refresh=True)
    except Exception as exc:
        raise AutoBuyError(f"잔고 조회 실패로 종목 비중을 확인할 수 없어 실행을 취소합니다: {exc}") from exc
    result.portfolio = portfolio
    try:
        fractional.reconcile(set(portfolio.positions))
    except Exception as exc:
        out.post_errors.append(f"분할 상태 동기화 실패: {exc}")

    t0 = time.monotonic()
    screen = screen_watchlist(
        host, items, news=news, regimes=result.markets, progress=progress, source=source or "관심종목", log_source=None
    )
    out.screen_sec = round(time.monotonic() - t0, 2)
    out.screen = screen
    total = screen.total
    # MTF/페이스 보류 종목은 매수 후보에서 제외하되 사유는 리포트에 남긴다
    hold_hits = [h for h in screen.hits if h.timing_hold]
    hold_codes = {h.code for h in hold_hits}
    for hit in hold_hits:
        reason = str(getattr(hit, "timing_hold", "") or getattr(hit, "reason", "") or "MTF/페이스 보류")
        out.timing_held.append((str(hit.code), str(hit.name or ""), reason))
    if hold_codes:
        total.ranked = [i for i in total.ranked if i.chart.code not in hold_codes]
        if progress:
            progress(f"[watch] MTF/페이스 보류 {len(hold_codes)}종목 매수 제외")
    out.below = [
        i for i in total.ranked if not passes_min_score(i, min_score, result.panic_mode) and not i.news_blocked
    ]
    t1 = time.monotonic()
    _buy_from_total(host, budget, cfg, result, total.ranked, total.news_blocked, portfolio, STRATEGY_TAG)
    out.buy_sec = round(time.monotonic() - t1, 2)
    try:
        record_buy_decisions("watch_buy", total.ranked, result.ranked, min_score)
    except Exception as exc:
        out.post_errors.append(f"매수 결정 로그 기록 실패: {exc}")
    return out


# ---------------------------------------------------------------------------
# 리포트
# ---------------------------------------------------------------------------


def _news_tag(pts: int) -> str:
    if pts > 0:
        return f" / 호재 {pts:+d}"
    if pts < 0:
        return f" / 악재 {pts:+d}"
    return ""


def format_watch_buy_report(out: WatchBuyResult) -> str:
    from trading.report_format import SEP, section_title
    from utils.account import get_trading_mode_label

    result = out.buy
    screen = out.screen
    from trading.auto_buy import already_bought_today, pending_buy_wait

    ordered = [c for c in result.ranked if c.ordered]
    failed = [c for c in result.ranked if c.error]
    bought_today = [c for c in result.ranked if already_bought_today(c)]
    pending_buys = [c for c in result.ranked if pending_buy_wait(c)]
    if ordered:
        title = "관심종목 자동 매수 실행 (Watch Buy)"
    elif failed:
        title = "관심종목 자동 매수 주문 실패 (Watch Buy)"
    elif bought_today:
        title = "관심종목 자동 매수 없음 · 오늘 산 종목은 추가 주문 없음 (Watch Buy)"
    elif pending_buys:
        title = "관심종목 자동 매수 주문 접수 · 체결 확인 전 (Watch Buy)"
    else:
        title = "관심종목 자동 매수 없음 (Watch Buy)"
    news = "news 옵션 적용됨 (+AI 뉴스 분석)" if result.news else "news 미적용"
    spent = result.spent
    lines = [
        WATCH_BADGE,
        *market_panel_lines(result.markets, "buy"),
        "",
        *section_title(1, title),
    ]
    if screen is not None:
        lines.append(
            f"* 대상: {out.source} 총 {out.registered}종목 중 스크리닝 "
            f"(조건 통과 {len(screen.passed)} · 채점 {len(screen.total.ranked)} · "
            f"{result.min_score}점 이상 {len(result.ranked)})"
        )
    else:
        lines.append(f"* 대상: {out.source} 총 {out.registered}종목")
    lines.append(f"* 처리 소요: 스크리닝 {out.screen_sec:.2f}s / 매수집행 {out.buy_sec:.2f}s")
    if out.timing_held:
        lines.append(f"* 타이밍 보류(timing_hold): {len(out.timing_held)}건")
        for code, name, reason in out.timing_held[:10]:
            label = f"{name}({code})" if name else code
            lines.append(f"  - {label}: {reason}")
        if len(out.timing_held) > 10:
            lines.append(f"  - 외 {len(out.timing_held) - 10}건")
    if out.below:
        lines.append(f"* 점수 미달 스킵: {len(out.below)}건")
    if out.post_errors:
        lines.append("* 비치명 경고: " + " / ".join(out.post_errors))
    else:
        lines.append("* 비치명 경고: 없음")
    lines += [
        f"* 예산: {result.budget:,}원 / {news}",
        f"* 계좌: {get_trading_mode_label()} · {result.run_at:%m/%d %H:%M} · "
        f"최종 집행 {spent:,}원 (잔액 {result.budget - spent:,}원)",
    ]
    if result.portfolio is not None:
        p = result.portfolio
        lines.append(
            f"* 비중 한도: 전체 자산 {p.total_assets:,}원 x {MAX_WEIGHT_PCT}% = 종목당 최대 {p.weight_cap:,}원"
        )
    if result.blocked_all:
        lines.append(f"> 전면 차단: {result.blocked_all}")
        return "\n".join(lines + panic_report_lines(result, "보유 종목"))
    if result.max_deposit_mode:
        lines.append(
            "* 분할 매수: 최대예수금 모드 — 타겟 예산의 1/3씩 · 같은 종목은 하루 1회 · 총점 70점 초과는 오전·오후 각 1회 · 접수 즉시 자동 손절 감시"
        )
    else:
        lines.append(
            f"* {MAX_STEP}분할 매수: 종목별 타겟 예산의 1/{MAX_STEP}씩 · 체결 확인 후 단계 기록 · "
            f"{MAX_STEP}/{MAX_STEP} 완료 후 평가 500만원 이하면 최대 7회 · 접수 즉시 자동 손절 감시"
        )
    if result.news_blocked:
        lines.append(
            f"* 치명적 악재로 매수 제외 {len(result.news_blocked)}종목: {' / '.join(result.news_blocked)}"
        )
    if result.risk_sizing_report:
        lines += ["", result.risk_sizing_report]
    if result.vi_guard_report:
        lines += ["", result.vi_guard_report]

    if result.ranked or out.below:
        lines += ["", SEP, "[주문·후보 상세]", SEP]
    for c in result.ranked:
        rows = _rank_lines(c)
        tag = _news_tag(c.news.news_score if c.news else 0)
        if tag:
            rows[0] = rows[0].replace(f"총점 {c.score}점", f"총점 {c.score}점{tag}", 1)
        if screen is not None:
            rows.insert(1, f" - 조건: {signal_text(screen.signals_of(c.code))}")
        lines += rows
    rank = len(result.ranked)
    from trading.recm_total import rank_summary

    for item in out.below:
        rank += 1
        scale = item.chart.scale_in
        lines += [
            SEP,
            f"[미주문] {rank}. {item.chart.name} ({item.chart.code}) — "
            f"총점 {item.total}점{_news_tag(item.news_pts)} / 점수 미달, 이번 실행 주문 없음",
            f"* 미주문: 관심종목 스크리닝 점수 미달 (기준 {result.min_score}점 미만)",
            f"* 점수: {rank_summary(item)}",
        ]
        if scale and scale.held:
            lines.append(f" - 실잔고: {scale.holding_text}" + (f" · {scale.reason}" if scale.reason else ""))
        elif scale:
            lines.append(f" - 추매 판정: {scale.label}")
        if screen is not None:
            lines.append(f" - 조건: {signal_text(screen.signals_of(item.chart.code))}")
    if screen is not None:
        if screen.unpassed:
            lines += [
                "",
                SEP,
                f"[조건 미통과] {len(screen.unpassed)}종목 (매수 대상 아님) — {CONDITION_TEXT}",
                SEP,
            ]
            lines += list(CONDITION_RULES)
            lines += [f" - {h.label}: {h.miss_brief}" for h in screen.unpassed[:20]]
            if len(screen.unpassed) > 20:
                lines.append(f" - ... 외 {len(screen.unpassed) - 20}종목")
        excluded = [f"{s.name}({s.code}): {s.excluded or s.error}" for s in screen.total.skipped]
        excluded += [f"{label}: 수급 데이터 조회 실패" for label in screen.total.failed]
        excluded += [f"{h.label}: {h.error}" for h in screen.errors]
        if excluded:
            lines.append(f"* 제외/실패 {len(excluded)}종목: {' / '.join(excluded)}")
        lines += ["", f"* 통과 조건(하나 이상): {CONDITION_HEADER}"]
    if not result.ranked and not out.below and screen is not None and not screen.total.ranked:
        lines.append("> 조건을 통과해 채점된 관심종목이 없어 매수하지 않았습니다.")
    lines += panic_report_lines(result, "관심종목")
    if ordered:
        lines += [
            "",
            SEP,
            "[시스템 판정]",
            SEP,
            "* 순위: 총점 -> 수급 점수 -> 20일 평균 거래대금",
            "* 체결 확인: auto frac / 손절 감시: auto list",
        ]
    return "\n".join(lines)
