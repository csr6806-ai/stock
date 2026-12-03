"""보유 종목 분석 — 잔고(portfolio_manager) + 종목별 수급·공매도 심층 점수(smart_score).

  잔고: kt00004 최신 조회 (portfolio_manager 캐시도 함께 갱신)
  종목마다: 보유 수량·평단·현재가·수익률·평가손익·포트폴리오 비중
           + analyze 9개 영역 종합 점수 · 주포 추정 평단가와 내 평단 비교
보유 판단 점수: analyze 점수와 같은 가감점이지만 하한 0을 두지 않는다 (상한 100, 위험 요인이 많으면 음수).
  추매 90↑ 3/3 · 80~89 2/3 · 70~79 1/3 (비중 한도 도달 시 보유) / 45~69 보유 /
  매도 33~44 1/3 · 20~32 2/3 · 20 미만 3/3(전량)
  news 옵션: AI 뉴스·공시 점수(±30)를 더한다. 치명적 악재는 경고만 표시 (매도 판단은 점수 기준 그대로).
  Panic 시장 보유 종목: 🧯 패닉 추매 검토(panic_review, panic_mode 가 block 이 아닐 때) — 표시만, 주문 없음.
리포트: 계좌 요약 + 점수순 목록 → 종목별 요약 블록 (영역별 점수는 접기 인용) → 패닉 추매 검토.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from trading.ai_news_analyzer import NewsScore, analyze_news, news_brief, news_icon, news_line
from trading.kiwoom_tr_manager import FlowData, fetch_flow_data
from trading.market_analyzer import get_market_status
from trading.panic_review import PanicItem, review_holdings, review_html, stock_lines
from trading.portfolio_manager import MAX_WEIGHT_PCT, Portfolio, Position, bp_text, get_portfolio
from trading.smart_score import NEUTRAL_MIN, POSITIVE_MIN, SmartScore, calculate_smart_score, format_compact
from utils.settings import get_panic_mode
from utils.tg_format import bold, esc, italic

MAX_STOCKS = 20
PROGRESS_EVERY = 5

ADD_FULL_MIN = 90
ADD_TWO_THIRDS_MIN = 80
SELL_ONE_THIRD_MIN = 33
SELL_TWO_THIRDS_MIN = 20
# (최소 점수, 아이콘, 행동) — 점수 높은 순, 어느 구간에도 못 들면 전량 매도
ACTIONS: tuple[tuple[int, str, str], ...] = (
    (ADD_FULL_MIN, "[ADD3]", "추매 3/3"),
    (ADD_TWO_THIRDS_MIN, "[ADD2]", "추매 2/3"),
    (POSITIVE_MIN, "[ADD1]", "추매 1/3"),
    (NEUTRAL_MIN, "[HOLD]", "보유"),
    (SELL_ONE_THIRD_MIN, "[SELL1]", "1/3 매도"),
    (SELL_TWO_THIRDS_MIN, "[SELL2]", "2/3 매도"),
)
FULL_SELL = ("[FULL]", "전량 매도 (3/3)")
WEIGHT_CAPPED = ("[CAP]", "보유 (비중 한도)")


@dataclass
class HoldingResult:
    position: Position
    weight_bp: int
    data: FlowData | None = None
    score: SmartScore | None = None
    error: str = ""
    news: NewsScore | None = None

    @property
    def profit(self) -> int:
        return self.position.evaluation - self.position.purchase

    @property
    def return_text(self) -> str:
        bp = self.position.return_bp
        if bp is None:
            return "평단 정보 없음"
        return ("+" if bp > 0 else "") + bp_text(bp)

    @property
    def total(self) -> int:
        """보유 판단 점수 = 수급 원점수 + 뉴스 점수 (상·하한 없음). 분석 실패면 0."""
        if self.score is None:
            return 0
        return self.score.raw + (self.news.news_score if self.news else 0)

    @property
    def action(self) -> tuple[str, str]:
        """(아이콘, 행동) — 추매 n/3 / 보유 / n/3 매도 / 전량 매도."""
        for min_score, icon, label in ACTIONS:
            if self.total >= min_score:
                if min_score >= POSITIVE_MIN and self.weight_bp >= MAX_WEIGHT_PCT * 100:
                    return WEIGHT_CAPPED
                return icon, label
        return FULL_SELL


@dataclass
class HoldingsAnalysis:
    portfolio: Portfolio
    results: list[HoldingResult] = field(default_factory=list)
    skipped: int = 0
    news: bool = False
    panic_items: list[PanicItem] = field(default_factory=list)  # Panic 시장 보유 종목 패닉 추매 판정

    def panic_of(self, code: str) -> PanicItem | None:
        return next((i for i in self.panic_items if i.code == code), None)

    @property
    def ranked(self) -> list[HoldingResult]:
        """점수순 (분석 실패 종목은 뒤로)."""
        return sorted(self.results, key=lambda r: (r.score is not None, r.total), reverse=True)


def analyze_holdings(
    host: str, progress: Callable[[str], None] | None = None, *, news: bool = False
) -> HoldingsAnalysis:
    portfolio = get_portfolio(host, refresh=True)
    positions = list(portfolio.positions.values())
    out = HoldingsAnalysis(portfolio, skipped=max(0, len(positions) - MAX_STOCKS), news=news)
    positions = positions[:MAX_STOCKS]
    for idx, pos in enumerate(positions, 1):
        r = HoldingResult(pos, portfolio.weight_bp(pos.code))
        try:
            r.data = fetch_flow_data(host, pos.code, pos.name)
            if r.data.has_any:
                r.score = calculate_smart_score(r.data)
            else:
                r.error = ", ".join(f"{tr} {msg}" for tr, msg in r.data.errors.items()) or "조회 결과 없음"
        except Exception as exc:
            r.error = str(exc) or exc.__class__.__name__
        out.results.append(r)
        if progress and idx % PROGRESS_EVERY == 0 and idx < len(positions):
            progress(f"[anal] 보유 종목 {idx}/{len(positions)} 분석 완료")
    if news and out.results:
        if progress:
            progress(f"[anal] AI 뉴스·공시 분석 중 ({len(out.results)}종목)")
        scores = analyze_news([(r.position.code, r.position.name) for r in out.results])
        for r in out.results:
            r.news = scores.get(r.position.code)
    if get_panic_mode() != "block":
        try:
            markets = get_market_status(host)
            if any(m.panic for m in markets.values()):
                out.panic_items = review_holdings(host, portfolio, markets, progress)
        except Exception as exc:
            print(f"[anal] 패닉 추매 검토 실패: {exc}", flush=True)
    return out


def _holding_line(r: HoldingResult) -> str:
    p = r.position
    return (
        f"* 보유 {p.qty:,}주 · 평단 {p.avg_price:,}원 -> 현재가 {p.price:,}원 "
        f"({bold(r.return_text)}, 손익 {r.profit:+,}원) · 비중 {bp_text(r.weight_bp)}"
    )


def _leader_line(r: HoldingResult) -> str:
    """주포 추정 평단가와 내 평단 비교 (산출 불가면 빈 문자열)."""
    leader = r.score.leader if r.score else None
    if leader is None or not leader.avg_price or r.position.avg_price <= 0:
        return ""
    gap_bp = (r.position.avg_price - int(leader.avg_price)) * 10_000 // int(leader.avg_price)
    side = "위" if gap_bp > 0 else "아래"
    return (
        f"* 내 평단은 주포({esc(leader.name)}) 추정 평단 {int(leader.avg_price):,}원보다 "
        f"{bp_text(abs(gap_bp))} {side}"
    )


def _summary_block(a: HoldingsAnalysis) -> str:
    from trading.report_format import SEP

    pf = a.portfolio
    evaluation = sum(r.position.evaluation for r in a.results)
    purchase = sum(r.position.purchase for r in a.results)
    profit = evaluation - purchase
    ret_bp = profit * 10_000 // purchase if purchase > 0 else None
    ret = "-" if ret_bp is None else ("+" if ret_bp > 0 else "") + bp_text(ret_bp)
    basis = "수급 + AI 뉴스 점수순" if a.news else "수급 점수순"
    lines = [
        SEP,
        bold(f"[1] 보유 종목 분석 ({len(a.results)}종목, {basis})"),
        SEP,
        f"* 전체 자산 {pf.total_assets:,}원 · D+2 예수금 {pf.deposit:,}원 · 종목당 최대 비중 {MAX_WEIGHT_PCT}%",
        f"* 매입 {purchase:,}원 -> 평가 {evaluation:,}원 (손익 {bold(f'{profit:+,}원 · {ret}')})",
        "",
        "[보유 종목 현황]",
    ]
    for idx, r in enumerate(a.ranked, 1):
        head = f"{idx}. {esc(r.position.label)}"
        tail = f"수익률 {r.return_text} · 비중 {bp_text(r.weight_bp)}"
        if r.news:
            tail += f" · {esc(news_brief(r.news))}"
        if r.score:
            icon, action = r.action
            lines.append(f"{icon} {head} {bold(f'{r.total}점 · {action}')} | {tail}")
        else:
            lines.append(f"[ERR] {head} 분석 실패 | {tail}")
    if a.skipped:
        lines.append(f"* 최대 {MAX_STOCKS}종목까지만 분석 ({a.skipped}종목 제외)")
    lines += [
        SEP,
        "[시스템 판정]",
        italic(
            f"> 판단: 추매 {ADD_FULL_MIN}↑ 3/3 · {ADD_TWO_THIRDS_MIN}~{ADD_FULL_MIN - 1} 2/3 · "
            f"{POSITIVE_MIN}~{ADD_TWO_THIRDS_MIN - 1} 1/3 · {NEUTRAL_MIN}~{POSITIVE_MIN - 1} 보유 · "
            f"매도 {SELL_ONE_THIRD_MIN}~{NEUTRAL_MIN - 1} 1/3 · {SELL_TWO_THIRDS_MIN}~{SELL_ONE_THIRD_MIN - 1} 2/3 · "
            f"{SELL_TWO_THIRDS_MIN} 미만 전량 (0 미만 가능)"
            + (" · 점수 = 수급 + AI 뉴스(+/-30)" if a.news else "")
        ),
        italic("* 상세: anal {종목} · 매도 진단: auto sell"),
    ]
    return "\n".join(lines)


def _loss_guide_lines(r: HoldingResult) -> list[str]:
    bp = r.position.return_bp
    if bp is None:
        return []
    from trading.position_action import ActionRules, build_missed_stop_guide, determine_position_action

    rules = ActionRules.from_settings()
    return_pct = bp / 100.0
    score = r.total if r.score else None
    # 손절 가이드: 손절선 이하만 상세 노출
    if return_pct > rules.hard_stop_pct:
        return []
    action = determine_position_action(return_pct, score, rules)
    guide = build_missed_stop_guide(
        return_pct=return_pct,
        price=float(r.position.price),
        avg_price=float(r.position.avg_price),
        weight_pct=r.weight_bp / 100.0,
        total_score=score,
        rules=rules,
        action_kind=action.kind,
    )
    lines = ["[손절 대응 가이드]", f"* {action.label} — {action.reason}"]
    lines.extend(f"* {line}" for line in guide.guide_lines)
    lines.append(f"> {guide.position_note} · 물타기 금지")
    return lines


def _stock_block(idx: int, r: HoldingResult, panic: PanicItem | None = None) -> str:
    panic_lines = [esc(line) for line in stock_lines(panic.buy)] if panic else []
    if r.score is None or r.data is None:
        return "\n".join(
            [
                f"[ERR] {bold(f'{idx}. {r.position.label}')} 분석 실패",
                _holding_line(r),
                esc(f"* 사유: {r.error}"),
                *panic_lines,
            ]
        )
    _, _, rest = format_compact(r.data, r.score, idx).partition("\n")
    icon, action = r.action
    lines = [f"{icon} {bold(f'{idx}. {r.data.label} {r.total}점 · {action}')}", _holding_line(r)]
    leader = _leader_line(r)
    if leader:
        lines.append(leader)
    if r.news:
        tag = news_icon(r.news)
        prefix = f"{tag} " if tag else ""
        lines.append(f"{prefix}{esc(news_line(r.news))}")
    guide_lines = _loss_guide_lines(r)
    if guide_lines:
        from trading.report_format import SEP

        lines.append(SEP)
        lines.extend(guide_lines)
    lines += panic_lines
    return "\n".join(lines + ([rest] if rest else []))

def holdings_blocks(a: HoldingsAnalysis) -> list[str]:
    """텔레그램 HTML 블록 목록."""
    blocks = [_summary_block(a)]
    blocks += [_stock_block(idx, r, a.panic_of(r.position.code)) for idx, r in enumerate(a.ranked, 1)]
    if a.panic_items:
        blocks.append(review_html(a.panic_items, "review", title="보유 종목") + "\n" + italic("anal 은 검토만 표시합니다 (주문 없음)"))
    return blocks
