"""관심종목 전용 스크리닝 — 관심종목만 대상으로 기술적 조건검색 → recmtotal 기준 채점 (watch recm·analyze·buy).

  1) filter_watchlist_conditions : 종목마다 일봉(ka10081) 1회 조회 → 4개 조건 중 하나 이상이면 통과
       골든크로스      MA5 가 MA20 을 최근 GC_LOOKBACK 거래일 안에 상향 돌파하고 지금도 위
       눌림목          MA20 > MA60 상승 추세 · 종가가 MA20 ±PULLBACK_BAND · 20일 고가 대비 PULLBACK_DROP 이상 조정
       거래량 급증      당일 거래량 ≥ 직전 20일 평균 × VOLUME_SURGE · 양봉(종가 ≥ 시가)
       RSI 과매도 탈출  최근 RSI_LOOKBACK 거래일 안에 RSI14 < 30 → 오늘 30 이상으로 상승
  2) 통과 종목(analyze 는 전 종목)을 recmtotal 과 같은 방식으로 채점
       차트(evaluate_stock, 1)의 일봉 재사용) 30% + 수급(analyze) 70% + 시황·섹터 보정, news 옵션이면 AI 뉴스 ±30
키움 조회 제한(초당 5회)을 넘지 않도록 종목별 연속 조회 사이에 asyncio.sleep(QUERY_INTERVAL_SEC).
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import dataclass, field

import pandas as pd

from realtime.condition_search_stream import normalize_stk_cd
from trading.ai_news_analyzer import analyze_news
from trading.kiwoom_tr_manager import fetch_flow_data
from trading.market_analyzer import MarketStatus, get_market_status
from trading.mtf_filter import check_entry_timing
from trading.portfolio_manager import try_portfolio
from trading.recm_scoring import DEFAULT_STRATEGY, STRATEGIES
from trading.recm_total import TotalItem, TotalResult, _item_block
from trading.report_format import format_rank_line, format_watch_scan_section
from trading.smart_score import calculate_smart_score
from trading.stock_recommender import evaluate_stock, load_daily_frame
from trading.watchlist_manager import WatchItem
from utils.indicators import rsi
from utils.settings import get_watch_settings
from utils.tg_format import bold, esc, fold, italic


def _safe_float(val: object, default: float | None = None) -> float | None:
    """유한한 실수만 반환. 변환 실패·NaN·Inf 는 default."""
    try:
        num = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return num


def _warn(msg: str) -> None:
    print(f"[WARN] [watch] {msg}", flush=True)


def _dedupe_items(items: list[WatchItem]) -> list[WatchItem]:
    """정규화 종목코드 기준 첫 등장만 남긴다."""
    seen: set[str] = set()
    out: list[WatchItem] = []
    for item in items:
        code = normalize_stk_cd(item.code)
        if not code or code in seen:
            continue
        seen.add(code)
        if code != item.code:
            out.append(WatchItem(code, item.name, item.added_at))
        else:
            out.append(item)
    return out

QUERY_INTERVAL_SEC = 0.25
GC_LOOKBACK = 3
PULLBACK_BAND = 0.03
PULLBACK_DROP = 0.05
VOLUME_SURGE = 2.0
RSI_OVERSOLD = 30
RSI_LOOKBACK = 5
MIN_BARS = 61
DEFAULT_TOP_N = 3
WATCH_BADGE = "[Watchlist 타겟 분석]"
CONDITION_RULES = (
    f"① 골든크로스: MA5가 MA20을 최근 {GC_LOOKBACK}거래일 안에 상향 돌파하고 지금도 MA5>MA20",
    f"② 눌림목: MA20>MA60 상승 추세 · 종가가 MA20 ±{PULLBACK_BAND:.0%} · 20일 고가 대비 −{PULLBACK_DROP:.0%} 이상 조정",
    f"③ 거래량 급증: 당일 거래량 ≥ 직전 20일 평균 ×{VOLUME_SURGE:g} · 양봉(종가≥시가)",
    f"④ RSI 과매도 탈출: 최근 {RSI_LOOKBACK}일 안에 RSI14 < {RSI_OVERSOLD} → 오늘 {RSI_OVERSOLD} 이상으로 상승",
)
CONDITION_TEXT = "조건 미통과 = 위 4개 중 하나도 충족하지 않음 (하나 이상이면 통과)"
CONDITION_HEADER = " · ".join(
    (
        f"골든크로스(MA5↗MA20 {GC_LOOKBACK}일 내)",
        f"눌림목(MA20>MA60, MA20 ±{PULLBACK_BAND:.0%}, 20일고 −{PULLBACK_DROP:.0%}↓)",
        f"거래량 {VOLUME_SURGE:g}배↑ 양봉",
        f"RSI {RSI_LOOKBACK}일 내 {RSI_OVERSOLD}↓→{RSI_OVERSOLD}↑",
    )
)


@dataclass
class ConditionHit:
    code: str
    name: str
    signals: list[str] = field(default_factory=list)
    misses: list[str] = field(default_factory=list)  # 미충족 조건의 짧은 현재 상태
    error: str = ""
    daily: pd.DataFrame | None = field(default=None, repr=False)
    timing_hold: str = ""  # MTF 역배열·페이스 미달 보류 사유
    pace: float | None = None

    @property
    def passed(self) -> bool:
        return bool(self.signals) and not self.error and not self.timing_hold

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})" if self.name else self.code

    @property
    def miss_brief(self) -> str:
        """미통과 한 줄: 'GC MA5≤MA20 · 눌림 이격+8% · 거래량0.7배 · RSI52'."""
        return " · ".join(self.misses) if self.misses else "4조건 모두 미충족"

@dataclass
class WatchScreen:
    total: TotalResult
    hits: list[ConditionHit] = field(default_factory=list)
    include_all: bool = False  # analyze: 조건 미통과 종목도 채점
    cio_review: object | None = None  # expert_review.ReviewResult
    cio_notes: dict[str, str] = field(default_factory=dict)
    cio_summary: str = ""
    _hit_by_code: dict[str, ConditionHit] = field(default_factory=dict, repr=False, compare=False)
    _hit_index_len: int = field(default=-1, repr=False, compare=False)

    def _ensure_hit_index(self) -> dict[str, ConditionHit]:
        if self._hit_index_len != len(self.hits):
            index: dict[str, ConditionHit] = {}
            for hit in self.hits:
                index.setdefault(hit.code, hit)
            self._hit_by_code = index
            self._hit_index_len = len(self.hits)
        return self._hit_by_code

    @property
    def passed(self) -> list[ConditionHit]:
        return [h for h in self.hits if h.passed]

    @property
    def unpassed(self) -> list[ConditionHit]:
        return [h for h in self.hits if not h.passed and not h.error]

    @property
    def errors(self) -> list[ConditionHit]:
        return [h for h in self.hits if h.error]

    def signals_of(self, code: str) -> list[str]:
        hit = self._ensure_hit_index().get(code)
        return hit.signals if hit is not None else []


# ---------------------------------------------------------------------------
# 1) 조건검색
# ---------------------------------------------------------------------------


def detect_signals(daily: pd.DataFrame) -> list[str]:
    """일봉(과거→최신)에서 통과한 조건 문구 목록."""
    return evaluate_conditions(daily)[0]


def evaluate_conditions(daily: pd.DataFrame) -> tuple[list[str], list[str]]:
    """(통과 신호, 미충족 짧은 상태). 미충족은 리포트용 한 줄 요약에 쓴다."""
    if len(daily) < MIN_BARS:
        return [], [f"일봉 {len(daily)}일(필요 {MIN_BARS}일↑)"]
    try:
        close = pd.to_numeric(daily["close"], errors="coerce")
        volume = pd.to_numeric(daily["volume"], errors="coerce")
        high = pd.to_numeric(daily["high"], errors="coerce") if "high" in daily.columns else close
    except (TypeError, ValueError, KeyError):
        return [], ["일봉 수치 변환 실패"]
    ma5, ma20, ma60 = (close.rolling(n).mean() for n in (5, 20, 60))
    passed: list[str] = []
    missed: list[str] = []

    above = ma5 > ma20
    recent = above.iloc[-(GC_LOOKBACK + 1):]
    if bool(above.iloc[-1]) and not bool(recent.all()):
        passed.append("골든크로스")
    elif not bool(above.iloc[-1]):
        missed.append("GC MA5≤MA20")
    else:
        missed.append(f"GC 정배열 {GC_LOOKBACK}일↑(돌파 아님)")

    last = _safe_float(close.iloc[-1])
    m20 = _safe_float(ma20.iloc[-1])
    m60 = _safe_float(ma60.iloc[-1])
    high20 = _safe_float(high.iloc[-20:].max())
    gap = None
    drop = None
    if last is not None and m20 is not None and m20 > 0:
        gap = last / m20 - 1
        if not math.isfinite(gap):
            gap = None
    if last is not None and high20 is not None and high20 > 0:
        drop = last / high20 - 1
        if not math.isfinite(drop):
            drop = None
    pullback_ok = (
        last is not None
        and m20 is not None
        and m60 is not None
        and high20 is not None
        and gap is not None
        and m20 > m60
        and abs(gap) <= PULLBACK_BAND
        and last <= high20 * (1 - PULLBACK_DROP)
    )
    if pullback_ok and gap is not None:
        passed.append(f"눌림목(MA20 {gap:+.1%})")
    else:
        why = []
        if m20 is None or m60 is None or not (m20 > m60):
            why.append("MA20≤MA60")
        if gap is None or abs(gap) > PULLBACK_BAND:
            if gap is not None:
                why.append(f"이격{gap:+.1%}")
        if last is not None and high20 is not None and drop is not None and last > high20 * (1 - PULLBACK_DROP):
            why.append(f"고점대비{drop:+.1%}")
        missed.append("눌림 " + "·".join(why) if why else "눌림 미충족")

    avg_vol = _safe_float(volume.iloc[-21:-1].mean(), 0.0) or 0.0
    last_vol = _safe_float(volume.iloc[-1])
    if avg_vol > 0 and last_vol is not None:
        vol_ratio = last_vol / avg_vol
        if not math.isfinite(vol_ratio):
            vol_ratio = 0.0
            avg_vol = 0.0
    else:
        vol_ratio = 0.0
    open_px = _safe_float(daily["open"].iloc[-1]) if "open" in daily.columns else None
    bullish = last is not None and open_px is not None and last >= open_px
    if avg_vol > 0 and vol_ratio >= VOLUME_SURGE and bullish:
        passed.append(f"거래량 급증({vol_ratio:.1f}배)")
    else:
        part = f"거래량{vol_ratio:.1f}배" if avg_vol > 0 else "거래량—"
        missed.append(part + ("" if bullish else "·음봉"))

    series = rsi(close, 14).dropna()
    if len(series) > RSI_LOOKBACK + 1:
        now = _safe_float(series.iloc[-1])
        prev = _safe_float(series.iloc[-2])
        low = _safe_float(series.iloc[-(RSI_LOOKBACK + 1):-1].min())
        if now is None or prev is None or low is None:
            missed.append("RSI 부족")
        elif low < RSI_OVERSOLD <= now and now > prev:
            passed.append(f"RSI 과매도 탈출({low:.0f}→{now:.0f})")
        else:
            missed.append(f"RSI{now:.0f}(저{low:.0f})")
    else:
        missed.append("RSI 부족")
    return passed, missed


async def filter_watchlist_conditions(
    host: str, items: list[WatchItem], progress: Callable[[str], None] | None = None
) -> list[ConditionHit]:
    """관심종목만 대상으로 일봉 조건검색. 종목 사이 QUERY_INTERVAL_SEC 대기."""
    items = _dedupe_items(items)
    hits: list[ConditionHit] = []
    for idx, item in enumerate(items, 1):
        if idx > 1:
            await asyncio.sleep(QUERY_INTERVAL_SEC)
        hit = ConditionHit(item.code, item.name)
        try:
            hit.daily = await asyncio.to_thread(load_daily_frame, host, item.code)
            if hit.daily.empty or len(hit.daily) < MIN_BARS:
                hit.error = f"일봉 데이터 부족 ({len(hit.daily)}일)"
            else:
                hit.signals, hit.misses = evaluate_conditions(hit.daily)
                timing = check_entry_timing(hit.daily)
                hit.pace = timing.pace
                if hit.signals and not timing.ok:
                    hit.timing_hold = timing.reason or "MTF/페이스 보류"
                    hit.misses.append(hit.timing_hold)
        except Exception as exc:
            hit.error = f"일봉 조회 실패: {exc}"
        hits.append(hit)
        if progress and idx % 10 == 0 and idx < len(items):
            progress(f"[watch] 조건검색 {idx}/{len(items)} 종목 완료")
    return hits


# ---------------------------------------------------------------------------
# 2) 채점
# ---------------------------------------------------------------------------


async def _score(
    host: str,
    targets: list[ConditionHit],
    total: TotalResult,
    progress: Callable[[str], None] | None,
) -> None:
    for idx, hit in enumerate(targets, 1):
        if idx > 1:
            await asyncio.sleep(QUERY_INTERVAL_SEC)
        try:
            chart = await asyncio.to_thread(
                evaluate_stock, host, hit.code, hit.name,
                strategy=total.strategy, regimes=total.regimes, chart_only=True, daily=hit.daily,
                with_liquidity=True,
            )
            if not chart.scored:
                total.skipped.append(chart)
                continue
            await asyncio.sleep(QUERY_INTERVAL_SEC)
            data = await asyncio.to_thread(fetch_flow_data, host, hit.code, chart.name)
            if data.has_any:
                total.ranked.append(TotalItem(chart, data, calculate_smart_score(data)))
            else:
                total.failed.append(data.label)
        except Exception as exc:
            _warn(f"채점 실패 {hit.label}: {exc}")
            total.failed.append(hit.label)
        if progress and idx % 10 == 0 and idx < len(targets):
            progress(f"[watch] 채점 {idx}/{len(targets)} 종목 완료")


async def _screen_async(
    host: str,
    items: list[WatchItem],
    *,
    include_all: bool,
    progress: Callable[[str], None] | None,
    screen: WatchScreen,
    total: TotalResult,
) -> None:
    screen.hits = await filter_watchlist_conditions(host, items, progress)
    targets = [h for h in screen.hits if not h.error and (include_all or h.passed)]
    if progress and targets:
        progress(
            f"[watch] 조건 통과 {len(screen.passed)}/{len(items)}종목 → {len(targets)}종목 recmtotal 채점 (종목당 약 6초)"
        )
    await _score(host, targets, total, progress)


def screen_watchlist(
    host: str,
    items: list[WatchItem],
    *,
    news: bool = False,
    include_all: bool = False,
    regimes: dict[str, MarketStatus] | None = None,
    strategy: str = DEFAULT_STRATEGY,
    progress: Callable[[str], None] | None = None,
    source: str = "관심종목",
    log_source: str | None = "watch",
) -> WatchScreen:
    """관심종목 조건검색 → 통과 종목(include_all 이면 전 종목) recmtotal 채점 → 종합 점수순.
    source: 리포트 대상 표기 (로컬 관심종목 / 영웅문 관심그룹 'xx').
    log_source: 복기용 성과 기록(signal_log) 출처 — None 이면 기록하지 않음."""
    if regimes is None:
        try:
            regimes = get_market_status(host)
        except Exception as exc:
            _warn(f"시황 조회 실패: {exc}")
            regimes = {}
    try:
        try_portfolio(host, refresh=True)  # 보유·추매 판정용 잔고를 채점 전에 갱신
    except Exception as exc:
        _warn(f"잔고 갱신 실패: {exc}")
    total = TotalResult("watch", source, len(items), strategy, regimes, news=news)
    screen = WatchScreen(total, include_all=include_all)
    asyncio.run(
        _screen_async(
            host,
            items,
            include_all=include_all,
            progress=progress,
            screen=screen,
            total=total,
        )
    )
    if news and total.ranked:
        if progress:
            progress(f"[watch] AI 뉴스·공시 분석 중 ({len(total.ranked)}종목, 최대 약 2분)")
        try:
            scores = analyze_news([(i.chart.code, i.chart.name) for i in total.ranked])
            for i in total.ranked:
                i.news = scores.get(i.chart.code)
        except Exception as exc:
            _warn(f"뉴스 분석 실패: {exc}")
    total.ranked.sort(key=lambda i: (i.total, i.sd.total, i.chart.raw_total), reverse=True)
    try:
        from trading.watch_cio import apply_watch_cio

        apply_watch_cio(screen, progress=progress)
    except Exception as exc:
        _warn(f"CIO 2차 패스 실패: {exc}")
        screen.cio_summary = f"CIO 오류 — {exc}"[:80]
    if log_source:
        try:
            from trading.signal_log import record_total_items

            record_total_items(log_source, total.ranked)
        except Exception as exc:
            _warn(f"성과 기록 실패: {exc}")
    return screen


# ---------------------------------------------------------------------------
# 리포트
# ---------------------------------------------------------------------------


def badge_html() -> str:
    return bold(WATCH_BADGE)


def signal_text(signals: list[str]) -> str:
    return " · ".join(signals) if signals else "조건 미통과"


def screen_blocks(screen: WatchScreen, top_n: int = DEFAULT_TOP_N) -> list[str]:
    """watch recm / analyze — [1]스캔 결과 → 종목 상세 (시황은 종목별 환경·재료 > 시황 항목)."""
    total = screen.total
    min_score = get_watch_settings().get("min_score", 60)
    above = sum(1 for i in total.ranked if i.total >= min_score)
    strategy = STRATEGIES.get(total.strategy, total.strategy)
    when = f"{total.run_at:%m/%d %H:%M}"

    head_parts = [
        badge_html(),
        *format_watch_scan_section(
            when=when,
            target_group=total.cond_name or "관심종목",
            strategy=strategy + (" + AI 뉴스" if total.news else ""),
            found=total.found,
            passed=len(screen.passed),
            scored=len(total.ranked),
            buy_candidates=above,
            min_score=min_score,
            include_all=screen.include_all,
        ),
    ]
    if screen.errors:
        head_parts.append(esc(f"* 조회 실패: {len(screen.errors)}종목"))
    if screen.cio_summary:
        head_parts.append(esc(f"* AI CIO: {screen.cio_summary}"))

    if not total.ranked:
        reason = (
            "조건을 통과한 관심종목이 없습니다."
            if not screen.include_all
            else "채점 가능한 관심종목이 없습니다."
        )
        return ["\n".join(head_parts + ["", esc(reason)] + _tail(screen))]

    blocks = ["\n".join(head_parts)]
    for rank, item in enumerate(total.ranked[:top_n], 1):
        signals = signal_text(screen.signals_of(item.chart.code))
        buy_tag = f"watch buy 후보 (총점 {min_score}↑)" if item.total >= min_score else ""
        cio = screen.cio_notes.get(item.chart.code) or ""
        if cio:
            buy_tag = f"{buy_tag} · CIO {cio}".strip(" ·") if buy_tag else f"CIO {cio}"
        blocks.append(
            _item_block(
                rank,
                item,
                signals=signals,
                buy_tag=buy_tag,
                show_holding=bool(item.chart.scale_in and item.chart.scale_in.held),
            )
        )
    rest = total.ranked[top_n:]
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


def unpassed_lines(hits: list[ConditionHit], *, limit: int = 20) -> list[str]:
    """조건 미통과 종목 짧은 목록 + 미달 사유."""
    if not hits:
        return []
    lines = [
        bold(f"조건 미통과 {len(hits)}종목") + f" — {esc(CONDITION_TEXT)}",
        *[esc(r) for r in CONDITION_RULES],
    ]
    rows = [f"{h.label}: {h.miss_brief}" for h in hits[:limit]]
    if len(hits) > limit:
        rows.append(f"... 외 {len(hits) - limit}종목")
    lines.append(fold(rows))
    return lines


def _tail(screen: WatchScreen) -> list[str]:
    lines: list[str] = []
    if not screen.include_all and screen.unpassed:
        lines += unpassed_lines(screen.unpassed)
    excluded = [f"{s.name}({s.code}): {s.excluded or s.error}" for s in screen.total.skipped]
    excluded += [f"{label}: 수급 데이터 조회 실패" for label in screen.total.failed]
    excluded += [f"{h.label}: {h.error}" for h in screen.errors]
    if excluded:
        lines.append(bold(f"제외/실패 {len(excluded)}종목"))
        lines.append(fold(excluded))
    lines.append(italic("상세: analyze {종목} · 매수: watch buy {금액} [news] · 매수 판단은 직접 확인 후 진행"))
    return lines


def format_watch_screener_bugfix_report() -> str:
    """관심종목 스크리너 버그수정·속도개선 요약 (이모지 없음)."""
    from trading.report_format import SEP

    return "\n".join(
        [
            SEP,
            "[1] 관심종목 스크리너 버그수정 및 속도개선 요약",
            "* 예외/수치 방어: m20/high20 0나누기·NaN 차단, 종목별 예외 격리 적용",
            "- 루프/조회 개선: asyncio.run 2->1회 통합, 중복 종목코드 TR 호출 제거",
            "- 대기/탐색 최적화: 첫 종목 불필요 sleep 제거, hits 조회 O(R*H)->O(1) 인덱스화",
            "> 요약: 스크리닝 중단 장애 예방 및 일봉/수급 조회 지연 단축 완료",
            SEP,
        ]
    )
