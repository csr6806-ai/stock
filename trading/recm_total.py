"""recmtotal — 차트·수급·섹터·시황 가중 통합 (최종 점수 상·하한 없음).

종목마다
  1) recmchart 기술적 4개 항목 → 차트 점수(상·하한 없음)
  2) analyze 수급 9개 영역 → 수급 점수(0~100, 기본 30 + 가감)
  3) 섹터·시황 → 각각 0~100 정규화 후 비율 합산 (절대값 가산 폐기)
  종합 = 수급×55% + 차트×25% + 섹터×5% + 시황×5% + 유동성×5% + 재료×5%
         (+ 뉴스·추매 extras) · 본점수 < 65 이면 섹터 가중 ½ (Threshold Guard)
         · Panic 시장 50점 상한 · 치명적 악재 0점 차단
순위: 종합 점수 → 수급 점수 → 20일 평균 거래대금(유동성) · 규칙 필터(추매불가·진입/계획·live·테이프·진입밴드·세션·섹터과밀·TTL) soft demote.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from api.ka10172 import fetch_condition_stocks
from trading.ai_news_analyzer import MAX_PTS as NEWS_MAX_PTS
from trading.ai_news_analyzer import NewsScore, analyze_news, news_brief
from trading.event_driven_analyzer import EventCatalystScore
from trading.kiwoom_tr_manager import FlowData, fetch_flow_data
from trading import market_analyzer
from trading.market_analyzer import MarketStatus, get_market_status, market_panel_html
from utils.condition_names import condition_label, condition_name
from trading.panic_review import PanicItem, review_html
from trading.recm_scoring import DEFAULT_STRATEGY, STRATEGIES
from trading.report_format import format_rank_line, format_total_item_report
from trading.sector_analyzer import FAKE_PTS, MEGA_PTS, NORMAL_PTS
from trading.smart_score import NEUTRAL_MIN, POSITIVE_MIN, SmartScore, calculate_smart_score
from trading.stock_recommender import StockScore, evaluate_stock
from trading.total_score import (
    BUY_CUTOFF,
    CORE_GUARD,
    TotalScoreBreakdown,
    calculate_total_score,
    stock_core_score,
    weights_text,
)
from trading.watch_action import advise_watch_action
from utils.tg_format import bold, esc, fold, italic

DEFAULT_MAX_STOCKS = 30
MAX_STOCKS_LIMIT = 40
DEFAULT_TOP_N = 3
_OTHERS_SHOWN = 7
_PROGRESS_EVERY = 10


@dataclass
class TotalItem:
    chart: StockScore
    data: FlowData
    sd: SmartScore
    news: NewsScore | None = None
    log_action: str = ""  # buy_ok | buy_block | observe
    log_note: str = ""
    scored_at: datetime | None = None
    cond_seqs: list[str] = field(default_factory=list)  # 추출된 조건검색식 번호(들)
    primary_cond_seq: str = ""
    strategy_key: str = "default"
    cond_priority_rank: int = 999

    def score_breakdown(self, *, panic: bool | None = None) -> TotalScoreBreakdown:
        """가중 통합 산출 (시황·섹터 0~100 정규화 + Threshold Guard)."""
        c = self.chart
        fit = c.sector_fit
        extras = self.news_pts + c.scale_adjust
        notes: list[str] = []
        if self.news_pts:
            notes.append(f"뉴스{self.news_pts:+d}")
        if c.scale_adjust:
            notes.append(f"추매{c.scale_adjust:+d}")
        return calculate_total_score(
            c.raw_total,
            self.sd.total,
            market_score=c.market_adjust,
            sector_adj=c.sector_adjust,
            sector_kind=fit.kind if fit else "",
            liquidity=c.liquidity.total if c.liquidity else None,
            event_catalyst=self.catalyst.score if self.catalyst else None,
            extras=extras,
            extras_note=(" · ".join(notes) if notes else ""),
            panic=c.market_panic if panic is None else panic,
        )

    @property
    def catalyst(self) -> EventCatalystScore | None:
        """'재료' 카테고리 (news 옵션으로 뉴스·일정·트래픽을 분석한 경우만, 아니면 None → 중립 50)."""
        return self.news.catalyst(self.sd.total) if self.news else None

    @property
    def stock_total(self) -> int:
        """차트·수급 본점수(재정규화 100점). Guard 판정·표시용."""
        return round(stock_core_score(self.chart.raw_total, self.sd.total))

    @property
    def news_pts(self) -> int:
        return self.news.news_score if self.news else 0

    @property
    def news_blocked(self) -> bool:
        """치명적 악재 → 차트·수급 점수와 무관하게 종합 0점 (추천·매수 제외)."""
        return self.news is not None and self.news.is_critical_risk

    @property
    def total(self) -> int:
        if self.news_blocked:
            return 0
        return self.score_breakdown().total

    @property
    def uncapped_total(self) -> int:
        """Panic 50점 상한 적용 전 종합 점수 (패닉 추매 검토 대상 선별용)."""
        if self.news_blocked:
            return 0
        return self.score_breakdown(panic=False).total

    @property
    def market_text(self) -> str:
        c = self.chart
        if not c.regime_market:
            return "시황 보정 없음 (소속 시장 미확인)"
        br = self.score_breakdown()
        text = f"{c.regime_market} {c.regime_label} raw{c.market_adjust:+d} → {br.market_100}점×{br.w_market:.0%}"
        if c.market_panic and self.total == market_analyzer.PANIC_TOTAL_CAP:
            text += f" · Panic 상한 {market_analyzer.PANIC_TOTAL_CAP}점"
        return text

    @property
    def sector_text(self) -> str:
        fit = self.chart.sector_fit
        if not fit:
            return "섹터 보정 없음 (업종 미확인)"
        br = self.score_breakdown()
        guard = " · Guard½" if br.guard_applied else ""
        return (
            f"{fit.score_text} → {br.sector_100}점×{br.w_sector:.0%}{guard}"
        )

    @property
    def conclusion(self) -> str:
        if self.news_blocked:
            return "치명적 악재 차단"
        if self.total >= POSITIVE_MIN:
            return "매수 긍정적"
        if self.total >= NEUTRAL_MIN:
            return "관망"
        return "주의"


@dataclass
class TotalResult:
    cond_seq: str
    cond_name: str
    found: int
    strategy: str
    regimes: dict[str, MarketStatus]
    ranked: list[TotalItem] = field(default_factory=list)
    skipped: list[StockScore] = field(default_factory=list)  # 차트 단계 제외·실패
    failed: list[str] = field(default_factory=list)  # 수급 데이터 조회 실패
    over: int = 0
    news: bool = False
    cio_review: object | None = None
    cio_notes: dict[str, str] = field(default_factory=dict)
    cio_summary: str = ""
    basket_lines: list[str] = field(default_factory=list)
    critique_notes: dict[str, str] = field(default_factory=dict)
    critique_summary: str = ""
    timing_notes: dict[str, str] = field(default_factory=dict)
    timing_summary: str = ""
    book_notes: dict[str, str] = field(default_factory=dict)
    book_conflict_lines: list[str] = field(default_factory=list)
    plan_notes: dict[str, str] = field(default_factory=dict)
    plan_summary: str = ""
    rule_notes: dict[str, str] = field(default_factory=dict)
    rule_summary: str = ""
    timing_phase: str = ""  # R11 session phase
    signal_age_sec: int = 0  # R10
    signal_stale: bool = False
    live_quotes: dict[str, int] = field(default_factory=dict)  # R12/R14 code→live 원
    run_at: datetime = field(default_factory=datetime.now)

    @property
    def news_blocked(self) -> list[TotalItem]:
        return [i for i in self.ranked if i.news_blocked]


def score_stock(
    host: str,
    code: str,
    name: str = "",
    *,
    regimes: dict[str, MarketStatus] | None = None,
    strategy: str = DEFAULT_STRATEGY,
) -> TotalItem | str:
    """한 종목 종합 점수 (run_total 과 같은 채점: 차트·유동성 + 수급). 채점 불가면 사유 문자열.
    수동 매수 진입 필터(entry_guard)가 auto buy 와 같은 기준으로 점수를 매기는 데 쓴다."""
    regimes = regimes if regimes is not None else get_market_status(host)
    chart = evaluate_stock(host, code, name, strategy=strategy, regimes=regimes, chart_only=True, with_liquidity=True)
    if not chart.scored:
        return chart.excluded or chart.error or "차트 채점 제외"
    data = fetch_flow_data(host, code, chart.name)
    if not data.has_any:
        return "수급 데이터 없음"
    return TotalItem(chart, data, calculate_smart_score(data))


def run_total(
    host: str,
    cond_seq: str,
    *,
    cond_seqs: list[str] | None = None,
    max_stocks: int = DEFAULT_MAX_STOCKS,
    strategy: str = DEFAULT_STRATEGY,
    progress: Callable[[str], None] | None = None,
    news: bool = False,
    log_source: str | None = "recmtotal",
) -> TotalResult:
    """log_source: 복기용 성과 기록(signal_log) 출처 — None 이면 기록하지 않음.
    cond_seq 에 '0,1,2' 또는 cond_seqs 로 복수 조건식 → 종목 합집합 후 채점."""
    from api.condition_catalog import condition_labels, parse_cond_seq_list
    from api.ka10172 import fetch_condition_hits
    from trading.portfolio_manager import try_portfolio

    regimes = get_market_status(host)
    try_portfolio(host, refresh=True)  # 보유·추매 판정용 잔고를 채점 전에 갱신 (watch recm 과 동일)
    seqs = cond_seqs if cond_seqs is not None else parse_cond_seq_list(cond_seq)
    cond_key = ",".join(seqs)
    if len(seqs) == 1:
        hits = [(code, name, [seqs[0]]) for code, name in fetch_condition_stocks(seqs[0])]
        cond_name = condition_name(seqs[0])
    else:
        hits = fetch_condition_hits(seqs)
        cond_name = condition_labels(seqs)
    try:
        from trading.condition_strategy import pick_primary_cond_seq, reorder_cond_seqs

        decorated = []
        for idx, (code, name, src_seqs) in enumerate(hits):
            ordered = reorder_cond_seqs(list(src_seqs or []))
            primary, strategy_key, rank = pick_primary_cond_seq(ordered)
            decorated.append((rank, idx, code, name, ordered, primary, strategy_key))
        decorated.sort(key=lambda row: (row[0], row[1]))
        hits = [(code, name, ordered) for _rank, _idx, code, name, ordered, _p, _k in decorated]
        hit_meta = {
            code: (primary, strategy_key, rank)
            for rank, _idx, code, _name, _ordered, primary, strategy_key in decorated
        }
    except Exception as exc:
        print(f"[recm_total] 조건식 우선순위 정렬 생략: {exc}", flush=True)
        hit_meta = {}
    result = TotalResult(cond_key, cond_name, len(hits), strategy, regimes, news=news)
    result.over = max(0, len(hits) - max_stocks)
    targets = hits[:max_stocks]
    items: list[TotalItem] = []
    for idx, (code, name, src_seqs) in enumerate(targets, 1):
        chart = evaluate_stock(
            host, code, name, strategy=strategy, regimes=regimes, chart_only=True, with_liquidity=True
        )
        if not chart.scored:
            result.skipped.append(chart)
        else:
            data = fetch_flow_data(host, code, chart.name)
            if data.has_any:
                items.append(
                    TotalItem(
                        chart,
                        data,
                        calculate_smart_score(data),
                        scored_at=datetime.now(),
                        cond_seqs=list(src_seqs),
                        primary_cond_seq=str((hit_meta.get(code) or ("", "default", 999))[0]),
                        strategy_key=str((hit_meta.get(code) or ("", "default", 999))[1] or "default"),
                        cond_priority_rank=int((hit_meta.get(code) or ("", "default", 999))[2]),
                    )
                )
            else:
                result.failed.append(data.label)
        if progress and idx % _PROGRESS_EVERY == 0 and idx < len(targets):
            from utils.stage_progress import format_stage

            progress(
                format_stage(
                    "[recmtotal]",
                    f"{idx}/{len(targets)} 종목 분석 완료",
                    "조건검색 종목마다 수급·차트·유동성·섹터 점수를 모아 총점을 만듭니다.",
                    "이후 AI 단계는 이 순위표를 바탕으로 매수 후보를 가립니다.",
                )
            )
    if news and items:
        if progress:
            from utils.stage_progress import format_stage

            progress(
                format_stage(
                    "[recmtotal]",
                    f"AI 뉴스·공시 분석 중 ({len(items)}종목)",
                    "종목별 최근 뉴스·공시 리스크를 읽어 치명 재료면 매수 후보에서 빼거나 감점합니다.",
                    "API·모델 응답에 따라 수십 초~2분 걸릴 수 있습니다.",
                )
            )
        scores = analyze_news([(i.chart.code, i.chart.name) for i in items])
        for i in items:
            i.news = scores.get(i.chart.code)
    from trading.recm_total_rules import apply_recmtotal_rules, sort_ranked

    result.ranked = sort_ranked(items)
    try:
        apply_recmtotal_rules(result)
    except Exception as exc:
        print(f"[recmtotal] 규칙 필터 실패: {exc}", flush=True)
        result.rule_summary = f"규칙 필터 오류 — {exc}"[:80]
    try:
        from trading.recm_total_gemini import enrich_recmtotal

        enrich_recmtotal(result, progress=progress, host=host)
    except Exception as exc:
        print(f"[recmtotal] Gemini 보강 실패: {exc}", flush=True)
        result.cio_summary = f"Gemini 보강 오류 — {exc}"[:80]
    # R12→R13→R14→R11→R15→R10: live·테이프·진입밴드·세션·섹터과밀·TTL (Gemini 이후)
    try:
        from trading.recm_total_rules import apply_recmtotal_timing_rules

        apply_recmtotal_timing_rules(result, host=host)
    except Exception as exc:
        print(f"[recmtotal] 타이밍 규칙 실패: {exc}", flush=True)
        prev = result.rule_summary or ""
        bit = f"타이밍규칙 오류 — {exc}"[:60]
        result.rule_summary = f"{prev} · {bit}".strip(" ·") if prev else bit
    if log_source:
        from trading.signal_log import record_total_items

        record_total_items(log_source, result.ranked)
    return result


def panic_items(items: list[TotalItem], regimes: dict[str, MarketStatus]) -> list[PanicItem]:
    """패닉 추매 판정이 붙은 종목 → PanicItem (점수 = Panic 상한 전 종합 점수)."""
    return [
        PanicItem(i.chart.code, i.chart.name, regimes[i.chart.market], i.chart.panic_buy, i.uncapped_total)
        for i in items
        if i.chart.panic_buy is not None and i.chart.market in regimes
    ]


def total_formula(item: TotalItem) -> str:
    """총점 산출 한 줄 (가중 통합 + Guard)."""
    return item.score_breakdown().formula


def rank_summary(item: TotalItem) -> str:
    """순위 목록용 괄호 안 요약 (가중치 높은 순): '수급55 · 차트60 · 환경·재료63 · …'."""
    chart = item.chart
    br = item.score_breakdown()
    action = advise_watch_action(item.total, news_blocked=item.news_blocked)
    parts = [
        f"수급{br.supply_100}",
        f"차트{br.chart_100}",
        f"환경·재료{br.aux_100}",
        f"본점{br.core_100:.0f}",
        action.short,
    ]
    if br.guard_applied:
        parts.append("Guard")
    scale = chart.scale_in
    if scale and scale.held:
        parts.append(scale.label)
        from trading.portfolio_manager import bp_text

        parts.append(f"실보유 {scale.qty:,}주 ({bp_text(scale.return_bp)})")
    if item.news:
        parts.append(news_brief(item.news))
    return " · ".join(parts)


def _item_block(
    rank: int,
    item: TotalItem,
    *,
    currency: str = "KRW",
    signals: str = "",
    buy_tag: str = "",
    show_holding: bool = False,
) -> str:
    """종목 1건 — 4단 전문 리포트 (이모지·중복 산출식·미보유 실잔고 문구 제거)."""
    return format_total_item_report(
        rank,
        item,
        currency=currency,
        signals=signals,
        buy_tag=buy_tag,
        show_holding=show_holding,
    )


def format_score_divergence_report(result: TotalResult) -> str:
    """약한 본점수 호재 캡 · 차트/수급 극단 괴리 가드 요약 (이모지 없음). 해당 없으면 빈 문자열."""
    from trading.report_format import SEP
    from trading.total_score import CORE_GUARD
    from utils.settings import get_total_score_settings

    cfg = get_total_score_settings()
    extras_cap = int(cfg.get("extras_cap_when_weak_core", 10))
    capped_items: list = []
    div_items: list = []
    for i in getattr(result, "ranked", None) or []:
        try:
            br = i.score_breakdown()
        except Exception:
            continue
        if getattr(br, "extras_capped", 0):
            capped_items.append((i, br))
        if getattr(br, "divergence_guarded", False):
            div_items.append((i, br))
    if not capped_items and not div_items:
        return ""
    lines = [
        SEP,
        "[1] 종합 점수 괴리 및 호재 상한 검증",
        "* 가중치 합계: 1.00 (수급 55% + 차트 25% + 환경/재료 20%)",
        f"* 호재 상한 캡 발동: {len(capped_items)}종목 (본점수 < {CORE_GUARD} 구간 extras 최대 +{extras_cap} 제한)",
    ]
    for i, br in div_items[:12]:
        name = i.chart.name or i.chart.code
        code = i.chart.code
        lines.append(
            f"- 극단 괴리 차단: {name}({code}) - 차트 {br.chart_100} / 수급 {br.supply_100}"
            f" -> 총점 {i.total}점 상한 적용"
        )
    for i, br in capped_items[:8]:
        if any(x is i for x, _ in div_items):
            continue
        name = i.chart.name or i.chart.code
        code = i.chart.code
        lines.append(
            f"- 호재 캡: {name}({code}) - 본점 {br.core_100:.0f} · extras 캡 −{br.extras_capped}"
            f" -> 총점 {i.total}점"
        )
    lines.append("> 요약: 약한 본점수 종목의 뉴스 가점 돌파 및 외다리 수급 추격 방지 완료")
    lines.append(SEP)
    return "\n".join(lines)


def format_intraday_entry_verify(result: TotalResult) -> str:
    """장중 TAPE/ENTRY ZONE 데이터 미확인 강등 요약 (이모지 없음). 해당 없으면 빈 문자열."""
    from trading.report_format import SEP

    notes = dict(getattr(result, "rule_notes", None) or {})
    tape_items: list[tuple] = []
    zone_items: list[tuple] = []
    n_buy_ok = 0
    for i in getattr(result, "ranked", None) or []:
        note = notes.get(i.chart.code, "") or getattr(i, "log_note", "") or ""
        if getattr(i, "log_action", "") == "buy_ok":
            n_buy_ok += 1
        if "TAPE_NO_DATA" in note:
            tape_items.append(i)
        if "ZONE_NO_LIVE" in note:
            zone_items.append(i)
    if not tape_items and not zone_items:
        return ""
    lines = [
        SEP,
        "[1] 장중 추천 진입 검증(TAPE / ENTRY ZONE)",
        f"* 실시간 통과(buy_ok): {n_buy_ok}종목",
        f"* 장중 데이터 미확인 강등: TAPE미확인 {len(tape_items)}건 / 시세미확인 {len(zone_items)}건",
    ]
    seen: set[str] = set()
    for i in tape_items + zone_items:
        code = i.chart.code
        if code in seen:
            continue
        seen.add(code)
        note = notes.get(code, "") or getattr(i, "log_note", "") or ""
        if "ZONE_NO_LIVE" in note and "TAPE_NO_DATA" not in note:
            tag = "ZONE_NO_LIVE(실시간시세미확인)"
        elif "TAPE_NO_DATA" in note and "ZONE_NO_LIVE" not in note:
            tag = "TAPE_NO_DATA(장중유동성미확인)"
        elif "ZONE_NO_LIVE" in note:
            tag = "ZONE_NO_LIVE(실시간시세미확인)"
        else:
            tag = "TAPE_NO_DATA(장중유동성미확인)"
        lines.append(f"- 강등 종목: {i.chart.name}({code}) - {tag}")
    lines.append("> 요약: 장중 실시간 호가·현재가 누락 종목의 맹목적 매수 통과 차단 완료")
    lines.append(SEP)
    return "\n".join(lines)


def total_blocks(result: TotalResult, top_n: int = DEFAULT_TOP_N) -> list[str]:
    """텔레그램 HTML 블록 — 종목별 4단 전문 리포트."""
    from utils.settings import get_auto_buy_settings

    min_score = get_auto_buy_settings()["min_score"]
    cond = condition_label(result.cond_seq, result.cond_name)
    head = [
        market_panel_html(result.regimes),
        "",
        bold(f"종합 추천 (recmtotal) — {weights_text()}" + (" + AI 뉴스" if result.news else "")),
        italic(f"{result.run_at:%m/%d %H:%M} · {cond} · {STRATEGIES.get(result.strategy, result.strategy)} 전략"),
    ]
    if not result.found:
        return ["\n".join(head + ["조건검색 결과 종목이 없습니다."])]
    head.append(
        esc(
            f"조건검색 {result.found}종목 → 채점 {len(result.ranked)}"
            + (f" · 제외/실패 {len(result.skipped) + len(result.failed)}" if result.skipped or result.failed else "")
            + (f" · 초과 제외 {result.over}" if result.over else "")
        )
    )
    head.append(
        italic(
            f"종합 = {weights_text(spaced=True)}"
            f" (시황·섹터 0~100 정규화 · 본점<{CORE_GUARD} 섹터½ Guard"
            f" · Mega{MEGA_PTS:+d}/Normal{NORMAL_PTS:+d}/Fake{FAKE_PTS:+d}"
            f" · Panic {market_analyzer.PANIC_TOTAL_CAP} · 매수컷 {BUY_CUTOFF}"
            + (f" · AI±{NEWS_MAX_PTS}" if result.news else "")
            + ")"
        )
    )
    head.append(
        italic(
            f"총점 {min_score}점 이상 → auto buy 후보 · 실보유 종목만 추매 판정 표시"
            " · 순위 동점=유동성 · 추매불가·진입·live/세션/TTL 규칙"
        )
    )
    if not result.ranked:
        return ["\n".join(head + ["채점 가능한 종목이 없습니다."])]

    def _buy_candidate(i) -> bool:
        act = getattr(i, "log_action", "") or ""
        if act == "buy_ok":
            return True
        if act in ("buy_block", "observe"):
            return False
        return i.total >= min_score

    above = sum(1 for i in result.ranked if _buy_candidate(i))
    head.append(esc(f"총점 {min_score}점↑ 후보 {above}종목 / 채점 {len(result.ranked)}종목"))
    if getattr(result, "timing_phase", ""):
        head.append(esc(f"* 세션위상: {result.timing_phase}"))
    if getattr(result, "signal_stale", False):
        head.append(esc(f"* STALE: 신호연령 {getattr(result, 'signal_age_sec', 0)}초 — analyze/재실행 권고"))
    if result.rule_summary:
        head.append(esc(f"* 규칙필터: {result.rule_summary}"))
    _notes = dict(getattr(result, "rule_notes", None) or {})
    _tape_n = sum(1 for n in _notes.values() if "TAPE_NO_DATA" in n)
    _zone_n = sum(1 for n in _notes.values() if "ZONE_NO_LIVE" in n)
    if _tape_n or _zone_n:
        head.append(
            esc(f"* 장중 데이터 미확인 강등: TAPE미확인 {_tape_n}건 / 시세미확인 {_zone_n}건")
        )
    _extras_n = _div_n = 0
    for _it in result.ranked:
        try:
            _br = _it.score_breakdown()
        except Exception:
            continue
        if getattr(_br, "extras_capped", 0):
            _extras_n += 1
        if getattr(_br, "divergence_guarded", False):
            _div_n += 1
    if _extras_n or _div_n:
        head.append(
            esc(f"* 점수 가드: 호재캡 {_extras_n}건 / 극단괴리 {_div_n}건")
        )
    if result.cio_summary:
        head.append(esc(f"* AI CIO: {result.cio_summary}"))
    if result.critique_summary:
        head.append(esc(f"* AI 구성비판: {result.critique_summary}"))
    if result.timing_summary:
        head.append(esc(f"* AI 진입타이밍: {result.timing_summary}"))
    if result.plan_summary:
        head.append(esc(f"* AI 계획RR: {result.plan_summary}"))
    if result.basket_lines:
        head.append(esc("* AI 바스켓:"))
        for line in result.basket_lines[:6]:
            head.append(esc(f"  - {line}"))
    if result.book_conflict_lines:
        head.append(esc("* AI 보유충돌:"))
        for line in result.book_conflict_lines[:6]:
            head.append(esc(f"  - {line}"))

    blocks = ["\n".join(head)]
    for rank, item in enumerate(result.ranked[:top_n], 1):
        code = item.chart.code
        act = getattr(item, "log_action", "") or ""
        blocked = act in ("buy_block", "observe")
        rule_note = result.rule_notes.get(code, "") or getattr(item, "log_note", "")
        if item.total >= min_score and act == "buy_ok":
            buy_tag = f"auto buy 후보 (총점 {min_score}↑)"
        elif item.total >= min_score and not act:
            buy_tag = f"auto buy 후보 (총점 {min_score}↑)"
        elif item.total >= min_score and blocked:
            buy_tag = f"auto buy 제외 — {rule_note}" if rule_note else "auto buy 제외"
        else:
            buy_tag = ""
        tags = []
        if rule_note and act == "buy_ok":
            tags.append(f"규칙 {rule_note}")
        elif rule_note and not blocked and not act:
            tags.append(f"규칙 {rule_note}")
        if result.cio_notes.get(code):
            tags.append(f"CIO {result.cio_notes[code]}")
        if result.critique_notes.get(code):
            tags.append(f"비판 {result.critique_notes[code]}")
        if result.timing_notes.get(code):
            tags.append(f"타이밍 {result.timing_notes[code]}")
        if result.book_notes.get(code):
            tags.append(f"보유 {result.book_notes[code]}")
        if result.plan_notes.get(code):
            tags.append(f"계획 {result.plan_notes[code]}")
        if tags:
            buy_tag = f"{buy_tag} · {' · '.join(tags)}".strip(" ·")
        blocks.append(
            _item_block(rank, item, show_holding=True, buy_tag=buy_tag)
        )
    panic = panic_items(result.ranked[:top_n], result.regimes)
    if panic:
        blocks.append(review_html(panic, title="상위 종목"))
    others = result.ranked[top_n : top_n + _OTHERS_SHOWN]
    tail: list[str] = []
    if others:
        tail.append(bold("그 외 순위"))
        for rank, item in enumerate(others, top_n + 1):
            act = getattr(item, "log_action", "") or ""
            buy_ok = act == "buy_ok" or (item.total >= min_score and act not in ("buy_block", "observe"))
            tail.append(format_rank_line(rank, item, buy=buy_ok))
    excluded = [f"{s.name}({s.code}): {s.excluded or s.error}" for s in result.skipped]
    excluded += [f"{label}: 수급 데이터 조회 실패" for label in result.failed]
    if excluded:
        tail.append(bold(f"제외/실패 {len(excluded)}종목"))
        tail.append(fold(excluded[:15] + ([f"외 {len(excluded) - 15}종목"] if len(excluded) > 15 else [])))
    gap_block = _gap_swap_block(result, top_n=top_n, min_score=min_score)
    if gap_block:
        blocks.append(gap_block)
    tail.append(italic("상세: analyze {종목} · 매수: auto buy {금액} [news] · 매수 판단은 직접 확인 후 진행"))
    blocks.append("\n".join(tail))
    return blocks


def _gap_swap_block(result: TotalResult, *, top_n: int, min_score: int) -> str:
    """시초가 갭 필터·교체 매매 요약 블록 (실패 시 빈 문자열)."""
    try:
        from trading.gap_queue import classify_by_gap, enqueue, format_gap_filter_report
        from trading.morning_pick import gap_from_flow
        from trading.portfolio_advisor import propose_swap_candidates
        from trading.portfolio_manager import try_portfolio
        from utils import session
        from utils.tg_format import esc

        candidates = [
            i
            for i in result.ranked[: max(top_n * 2, 6)]
            if i.total >= min_score and getattr(i, "log_action", "") != "buy_block"
        ]
        split = classify_by_gap(candidates, gap_of=lambda i: gap_from_flow(i.data))
        deferred_labels: list[tuple[str, float]] = []
        for item, g in split.deferred:
            enqueue(
                item.chart.code,
                name=item.chart.name,
                gap=g,
                score=item.total,
                source="recmtotal",
                now=result.run_at,
            )
            deferred_labels.append((item.data.label, g))
        swaps: list[str] = []
        host = session.get_host_url() or ""
        if host:
            try:
                pf = try_portfolio(host, refresh=False)
                if pf is not None:
                    buys = [
                        {"code": i.chart.code, "name": i.chart.name, "buy_score": i.total}
                        for i in list(split.immediate) + [x for x, _ in split.deferred]
                    ]
                    swaps = propose_swap_candidates(pf, buys, host=host).lines
            except Exception as exc:
                print(f"[recmtotal] 교체 후보 실패: {exc}", flush=True)
        return esc(
            format_gap_filter_report(
                total=len(candidates),
                immediate_n=len(split.immediate),
                deferred=deferred_labels,
                swaps=swaps or None,
            )
        )
    except Exception as exc:
        print(f"[recmtotal] 갭/교체 요약 실패: {exc}", flush=True)
        return ""
