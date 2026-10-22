"""
조건검색 기반 최우수 종목 추천.

recmchart(chart_only=True): 일봉 기술적 4개 항목(②~⑤)만 채점 — 수급·심층·AI 없음.
recmsd·recmtotal 은 trading/recm_sd.py · trading/recm_total.py.

조건검색(ka10171 → ka10172) 결과 종목마다 최근 데이터를 모아 최대 7개 항목을 1~5점으로 채점하고,
100점 기준으로 환산한 뒤 시황(Market Score)을 더한 총점 1위 종목을 추천한다.

  1. 3달 수급    — ka10059 외국인·기관 60일 누적 순매수 + 연속 매수 가산
  2. 3달 거래량  — ka10081 거래량 추세 + 대량 거래 방향 + 상승일 거래 비중
  3. 차트        — 이평선(5·10·20·60·120) 정배열 개수 − 이격도 과열 감점
  4. RSI(14)     — 전략(눌림목/추세추종)별 기준
  5. 스토캐스틱  — 전략별 기준
  6. 수급·공매도 심층 — 1차 상위 10종목만, analyze 심층 점수 환산 (trading/recm_flow.py)
  7. AI 종합     — Gemini 원점수 − 위험 신호 감점, 심층 분석 요약도 입력 (trading/recm_ai.py)
  채점 규칙은 trading/recm_scoring.py, 시황은 trading/market_analyzer.py

  기본 총점 = 항목 합계 ÷ (항목 수 × 5) × 100   (심층·AI 미평가 항목은 항목 수에서 제외)
  총점     = 기본 총점 + 소속 시장 Market Score(-30~+30), Panic 시장은 50점 상한

관리종목·거래정지·투자경고·스팩·거래대금 부족 종목은 채점 전에 제외한다.
실행 결과는 logs/recm/recm_log.csv 에 기록되며 recmchart perf 로 사후 성과를 확인한다.

단독 실행: python -m trading.stock_recommender {조건식번호} [paper|real] [최대종목수] [pullback|trend]
"""

from __future__ import annotations

import time
from datetime import datetime
from collections.abc import Callable
from dataclasses import dataclass, field

import pandas as pd

from api.ka10059 import fetch_investor_daily
from api.ka10081 import fetch_daily_candles
from api.ka10172 import fetch_condition_stocks
from trading import market_analyzer, recm_scoring
from trading.market_analyzer import (
    MarketStatus,
    apply_market,
    get_market_status,
    market_panel_html,
    market_status_lines,
    market_status_text,
)
from trading.recm_ai import apply_ai_scores
from trading.recm_flow import DEEP_TOP_N, apply_flow_scores
from trading.recm_log import append_run
from trading.recm_scoring import (
    DEFAULT_STRATEGY,
    STRATEGIES,
    PanicBuy,
    ScaleIn,
    chart_sections,
    evaluate_additional_buy,
    exclusion_reason,
    plan_text,
    price_metrics,
    score_all,
    score_chart_items,
    trade_plan,
    volume_zones,
)
from trading.liquidity_score import LiquidityScore, fetch_liquidity
from trading.portfolio_manager import try_portfolio
from trading.sector_analyzer import SectorFit, SectorStatus, buy_fit, get_stock_sector
from trading.supply_analyzer import SUPPLY_ROWS, compute_windows
from utils.stock_lookup import lookup_stock_meta, lookup_stock_name, sor_stk_cd
from utils.tg_format import bold, esc, fold, italic, level_icon, stars, to_plain, under

# MA120·지표 워밍업용으로 3개월보다 넉넉히 받는다.
CHART_FETCH_ROWS = 130
DEFAULT_MAX_STOCKS = 30
# 종목 간 호출 간격. http_gate(초당 4건)와 별개로 연속 호출 부담을 줄인다.
API_SLEEP_SEC = 0.3
_OHLCV_BARS = 20


@dataclass
class StockScore:
    code: str
    name: str
    supply: int = 0
    volume: int = 0
    chart: int = 0
    rsi: int = 0
    stoch: int = 0
    flow: int | None = None
    flow_total: int | None = None
    flow_digest: str = ""
    ai: int | None = None
    ai_raw: int | None = None
    risk_flags: list[str] = field(default_factory=list)
    market: str = ""
    regime_label: str = ""  # 시황 상태 (Strong Bull / Neutral / Bear / Panic)
    regime_market: str = ""  # KOSPI / KOSDAQ
    market_adjust: int = 0  # 소속 시장 Market Score (-30 ~ +30)
    market_panic: bool = False
    regime_lines: list[str] = field(default_factory=list)  # 소속 시장 근거 (지수·추세·수급) — 리포트 시황 항목
    sector_fit: SectorFit | None = None  # 업종 동반 상승(+10) / 나홀로 상승(-5)
    scale_in: ScaleIn | None = None  # 보유 여부·추매 판정 (잔고 조회 실패 시 None)
    panic_buy: PanicBuy | None = None  # 소속 시장 Panic 일 때 패닉 추매 판정 (panic_mode block 이면 None)
    plan_adjust: int = 0  # 목표 여력(ATR×1.5) 부족 감점
    details: dict[str, str] = field(default_factory=dict)
    chart_view: dict[str, list[str]] = field(default_factory=dict)  # 차트 4개 채점 항목별 근거 줄 (recm_scoring.chart_sections)
    liquidity: LiquidityScore | None = None  # 종합 점수 유동성 항목 (recmtotal·watch 만 산출)
    metrics: dict[str, float] = field(default_factory=dict)
    plan: dict = field(default_factory=dict)
    ohlcv: list[str] = field(default_factory=list)
    excluded: str = ""
    error: str = ""
    chart_only: bool = False  # recmchart: 수급 제외, 기술적 4개 항목만

    @property
    def item_scores(self) -> list[int]:
        items = [self.volume, self.chart, self.rsi, self.stoch]
        if not self.chart_only:
            items.insert(0, self.supply)
        if self.flow is not None:
            items.append(self.flow)
        if self.ai is not None:
            items.append(self.ai)
        return items

    @property
    def base_total(self) -> int:
        """항목 합계 ÷ (항목 수 × 5) × 100."""
        items = self.item_scores
        return round(sum(items) * 100 / (5 * len(items)))

    @property
    def raw_total(self) -> int:
        """시황 보정 전: 기본 총점 + 목표 여력 감점 (상·하한 없음)."""
        return self.base_total + self.plan_adjust

    @property
    def sector_adjust(self) -> int:
        return self.sector_fit.adjust if self.sector_fit else 0

    @property
    def scale_adjust(self) -> int:
        return self.scale_in.adjust if self.scale_in else 0

    @property
    def context_adjust(self) -> int:
        """종목 점수 밖에서 더하는 보정 합: 시황 + 섹터 + 추매."""
        return self.market_adjust + self.sector_adjust + self.scale_adjust

    @property
    def total(self) -> int:
        """기본 총점 + 시황 Market Score + 섹터 + 추매 보정 + 목표 여력 감점 (상·하한 없음), 소속 시장 Panic 이면 50점 상한."""
        return apply_market(self.raw_total, self.context_adjust, self.market_panic)

    @property
    def uncapped_total(self) -> int:
        """Panic 50점 상한을 적용하지 않은 총점 (패닉 추매 검토 표시용)."""
        return apply_market(self.raw_total, self.context_adjust, False)

    @property
    def scored(self) -> bool:
        return not self.error and not self.excluded


@dataclass
class RecommendResult:
    ranked: list[StockScore]
    skipped: list[StockScore]
    total_found: int
    strategy: str
    ai_note: str
    regimes: dict[str, MarketStatus]
    logged: int = 0
    flow_note: str = ""
    chart_only: bool = False


def _to_int(raw) -> int:
    """'+61300', '-7', '--19'(음수), '1,234' → int. 해석 불가면 0."""
    text = str(raw or "").replace(",", "").strip()
    negative = text.startswith("-")
    digits = text.lstrip("+-")
    if not digits:
        return 0
    try:
        value = int(float(digits))
    except ValueError:
        return 0
    return -value if negative else value


# ---------------------------------------------------------------------------
# 데이터 수집
# ---------------------------------------------------------------------------


def daily_frame_from_rows(rows: list[dict]) -> pd.DataFrame:
    """ka10081 행 → 일봉 DataFrame(과거→최신): date, open, high, low, close, volume, trade_value."""
    records = [
        {
            "date": str(r.get("dt", "")),
            "open": abs(_to_int(r.get("open_pric"))),
            "high": abs(_to_int(r.get("high_pric"))),
            "low": abs(_to_int(r.get("low_pric"))),
            "close": abs(_to_int(r.get("cur_prc"))),
            "volume": abs(_to_int(r.get("trde_qty"))),
            "trade_value": abs(_to_int(r.get("trde_prica"))),
        }
        for r in rows
        if r.get("dt")
    ]
    df = pd.DataFrame(records)
    if df.empty:
        return df
    df = df[df["close"] > 0].drop_duplicates("date").sort_values("date")
    return df.reset_index(drop=True)


def supply_frame_from_rows(rows: list[dict]) -> pd.DataFrame:
    """ka10059 행 → 일별 순매수 금액(백만원) DataFrame(과거→최신):
    date, foreign(외국인+기타외국인), institution, trade_value(거래대금, 백만원), provisional.

    provisional = 오늘 행이 확정 전 잠정치(외국인·기관 추정치만 있고 개인이 0)인지.
    """
    today = datetime.now().strftime("%Y%m%d")
    records = [
        {
            "date": str(r.get("dt", "")),
            "foreign": _to_int(r.get("frgnr_invsr")) + _to_int(r.get("natfor")),
            "institution": _to_int(r.get("orgn")),
            "trade_value": abs(_to_int(r.get("acc_trde_prica"))),
            "provisional": str(r.get("dt", "")) == today and _to_int(r.get("ind_invsr")) == 0,
        }
        for r in rows
        if r.get("dt")
    ]
    df = pd.DataFrame(records)
    if df.empty:
        return df
    return df.drop_duplicates("date").sort_values("date").reset_index(drop=True)


def load_daily_frame(host: str, stk_cd: str, min_rows: int = CHART_FETCH_ROWS) -> pd.DataFrame:
    return daily_frame_from_rows(fetch_daily_candles(host, stk_cd, min_rows))


def load_supply_frame(host: str, stk_cd: str, min_rows: int | None = None) -> pd.DataFrame:
    """투자자별 순매수 금액 (KRX+NXT 통합, 키움 HTS 기본 화면과 같은 기준). min_rows 기본 = recm_scoring.LOOKBACK_DAYS."""
    rows = fetch_investor_daily(host, sor_stk_cd(stk_cd), min_rows or recm_scoring.LOOKBACK_DAYS, amt_qty_tp="1")
    return supply_frame_from_rows(rows)


def _ohlcv_lines(daily: pd.DataFrame) -> list[str]:
    tail = daily.tail(_OHLCV_BARS)
    return [
        f"{str(r.date)[4:]} {r.open}/{r.high}/{r.low}/{r.close} {r.volume}"
        for r in tail.itertuples(index=False)
    ]


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------


def evaluate_stock(
    host: str,
    code: str,
    name: str = "",
    *,
    strategy: str = DEFAULT_STRATEGY,
    regimes: dict[str, MarketStatus] | None = None,
    chart_only: bool = False,
    daily: pd.DataFrame | None = None,
    with_liquidity: bool = False,
) -> StockScore:
    """daily: 이미 조회한 일봉(load_daily_frame)이 있으면 재사용 (없으면 조회).
    with_liquidity: 종합 점수 유동성 항목 산출 (장중이면 체결강도·호가 TR 2회 추가)."""
    result = StockScore(code=code, name=name or lookup_stock_name(code, host=host) or code, chart_only=chart_only)
    meta = lookup_stock_meta(code, host=host)
    result.market = meta.get("market", "")
    status = (regimes or {}).get(result.market)
    if status:
        result.regime_label = status.state
        result.regime_market = status.name
        result.market_adjust = status.score
        result.market_panic = status.panic
        result.regime_lines = market_status_lines(status)
    try:
        if daily is None:
            daily = load_daily_frame(host, code)
    except Exception as exc:
        result.error = str(exc)
        return result
    if daily.empty or len(daily) < 21:
        result.error = "일봉 데이터 부족"
        return result
    result.excluded = exclusion_reason(daily, meta, result.name)
    if result.excluded:
        return result
    sector = get_stock_sector(host, code)
    result.sector_fit = buy_fit(sector, daily)
    result.scale_in = _scale_in(host, code, daily, sector)
    supply_full = None
    if chart_only:
        items = score_chart_items(daily, strategy)
    else:
        try:
            time.sleep(API_SLEEP_SEC)
            supply_full = load_supply_frame(host, code)
            supply = supply_full.tail(recm_scoring.LOOKBACK_DAYS)
        except Exception as exc:
            result.error = str(exc)
            return result
        items = score_all(daily, supply, strategy)
    if status is not None and status.panic:
        result.panic_buy = _panic_buy(host, result, status, daily, sector, supply_full)

    for attr, (score, detail) in items.items():
        setattr(result, attr, score)
        result.details[attr] = detail
    result.chart_view = chart_sections(daily, strategy, items=items)
    if with_liquidity:
        result.liquidity = fetch_liquidity(host, code, daily, result.market)
    result.metrics = price_metrics(daily)
    result.plan = trade_plan(result.metrics, volume_zones(daily))
    if result.plan.get("low_reward"):
        result.plan_adjust = recm_scoring.LOW_REWARD_PENALTY
    result.ohlcv = _ohlcv_lines(daily)
    return result


def _scale_in(host: str, code: str, daily: pd.DataFrame, sector: SectorStatus | None) -> ScaleIn | None:
    """캐시된 잔고로 보유 여부 판정. 보유 종목만 60일 수급(ka10059)을 추가 조회해 물타기 주포 조건을 본다."""
    portfolio = try_portfolio(host)
    if portfolio is None:
        return None
    windows = None
    if portfolio.position(code) is not None:
        try:
            time.sleep(API_SLEEP_SEC)
            windows = compute_windows(load_supply_frame(host, code, SUPPLY_ROWS))
        except Exception as exc:
            print(f"[recm] {code} 추매 수급 조회 실패: {exc}", flush=True)
    return evaluate_additional_buy(code, portfolio, daily, sector, windows)


def _panic_buy(
    host: str,
    result: StockScore,
    status: MarketStatus,
    daily: pd.DataFrame,
    sector: SectorStatus | None,
    supply: pd.DataFrame | None,
) -> PanicBuy | None:
    """Panic 시장 종목의 패닉 추매 판정 (panic_mode block 이면 계산하지 않음)."""
    from trading.panic_review import review_stock
    from utils.settings import get_panic_mode

    if get_panic_mode() == "block":
        return None
    return review_stock(
        host, result.code, result.name, status, try_portfolio(host), daily=daily, sector=sector, supply=supply
    )


def _rank_key(s: StockScore) -> tuple[int, int, int, int]:
    """동점이면 수급 → 차트 → 거래량 점수 순으로 우선."""
    return (s.total, s.supply, s.chart, s.volume)


def recommend(
    host: str,
    cond_seq: str,
    *,
    max_stocks: int = DEFAULT_MAX_STOCKS,
    strategy: str = DEFAULT_STRATEGY,
    progress: Callable[[int, int, StockScore], None] | None = None,
    use_ai: bool = True,
    use_flow: bool = True,
    on_status: Callable[[str], None] | None = None,
    mode: str = "",
    chart_only: bool = False,
) -> RecommendResult:
    """종목마다 progress(순번, 대상수, 결과), 단계 진행은 on_status(msg) 로 알린다.
    chart_only 면 기술적 4개 항목만 채점하고 심층·AI 는 건너뛴다."""
    if chart_only:
        use_flow = use_ai = False
    regimes = get_market_status(host)
    if on_status:
        on_status(f"[recm] {market_status_text(regimes)}")
    stocks = fetch_condition_stocks(cond_seq)
    total_found = len(stocks)
    targets = stocks[:max_stocks]
    scores: list[StockScore] = []
    for idx, (code, name) in enumerate(targets, start=1):
        score = evaluate_stock(host, code, name, strategy=strategy, regimes=regimes, chart_only=chart_only)
        scores.append(score)
        if progress:
            progress(idx, len(targets), score)
        time.sleep(API_SLEEP_SEC)

    ok = [s for s in scores if s.scored]
    flow_note = ""
    if use_flow and ok:
        ok.sort(key=_rank_key, reverse=True)
        if on_status:
            on_status(
                f"[recm] 1차 상위 {min(DEEP_TOP_N, len(ok))}종목 수급·공매도 심층 분석 중 "
                "(투자자·프로그램·공매도·외국인지분·신용·대차, 종목당 약 4초)"
            )
        flow_note = apply_flow_scores(ok, host, progress=lambda m: print(m, flush=True))
        if on_status and flow_note:
            on_status(f"[recm] {flow_note}")

    ai_note = "" if chart_only else "AI 평가 생략"
    if use_ai and ok:
        if on_status:
            on_status(f"[recm] AI 종합 분석 중 (Gemini, {len(ok)}종목)")
        ai_note = apply_ai_scores(ok, strategy)
        if on_status:
            on_status(f"[recm] {ai_note}")

    ok.sort(key=_rank_key, reverse=True)
    result = RecommendResult(
        ranked=ok,
        skipped=[s for s in scores if not s.scored],
        total_found=total_found,
        strategy=strategy,
        ai_note=ai_note,
        regimes=regimes,
        flow_note=flow_note,
    )
    result.chart_only = chart_only
    try:
        result.logged = append_run(ok, cond_seq, strategy, mode)
    except OSError as exc:
        print(f"[recm] 성과 기록 실패: {exc}", flush=True)
    return result


# ---------------------------------------------------------------------------
# 출력
# ---------------------------------------------------------------------------

_LABELS = (
    ("supply", "3달 수급"),
    ("volume", "3달 거래량"),
    ("chart", "차트(이평 정배열)"),
    ("rsi", "RSI(14)"),
    ("stoch", "스토캐스틱"),
    ("flow", "수급·공매도 심층"),
    ("ai", "AI 종합"),
)


def format_progress(idx: int, total: int, s: StockScore) -> str:
    head = f"[recm] ({idx:>{len(str(total))}}/{total}) {s.name}({s.code})"
    if s.error:
        return f"{head}  분석 실패: {s.error}"
    if s.excluded:
        return f"{head}  제외: {s.excluded}"
    supply = "" if s.chart_only else f"수급 {s.supply} · "
    return (
        f"{head}  {'차트 총점' if s.chart_only else '1차 총점'} {s.total:>3}/100  "
        f"{supply}거래량 {s.volume} · 차트 {s.chart} · RSI {s.rsi} · 스토캐스틱 {s.stoch}"
    )


_SHORT_LABELS = (
    ("supply", "수급"),
    ("volume", "거래량"),
    ("chart", "차트"),
    ("rsi", "RSI"),
    ("stoch", "스토"),
    ("flow", "심층"),
    ("ai", "AI"),
)


_CHART_ATTRS = ("volume", "chart", "rsi", "stoch")
_PULLBACK_LABELS = {
    "volume": "거래량/수급(OBV)",
    "chart": "차트(눌림목 & 매물대)",
    "rsi": "RSI(14)·MACD",
}


def _labels(labels: tuple[tuple[str, str], ...], chart_only: bool) -> tuple[tuple[str, str], ...]:
    return tuple(item for item in labels if item[0] in _CHART_ATTRS) if chart_only else labels


def _item_icon(score: int | None) -> str:
    if score is None:
        return "[N/A]"
    return "[OK]" if score >= 4 else "[WATCH]" if score == 3 else "[RISK]"


def report_sections(cond_seq: str, result: RecommendResult, top_n: int = 5) -> list[str]:
    """텔레그램 HTML 섹션(요약·추천 종목·항목별 근거·상위 종목·제외/실패) 목록."""
    ok = result.ranked
    skipped = result.skipped
    analyzed = len(ok) + len(skipped)
    from utils.condition_names import condition_label

    cond = condition_label(cond_seq)
    title = f"{cond} 차트 추천" if result.chart_only else f"{cond} 종목 추천"
    header = [
        market_panel_html(result.regimes),
        "",
        "====================",
        bold(f"[1] {title} — {STRATEGIES.get(result.strategy, result.strategy)} 전략"),
        "====================",
        italic(
            f"검색 {result.total_found}종목 · 분석 {analyzed} · 채점 {len(ok)} · 제외/실패 {len(skipped)}"
        ),
    ]
    if result.chart_only:
        header.append(
            italic(
                "기술적 4개 항목(거래량·OBV / 차트·볼린저·매물대 / RSI·MACD / 스토캐스틱) + 시장 보정 · 수급은 recmsd"
            )
        )
    header += [italic(note) for note in (result.flow_note, result.ai_note) if note]
    if result.total_found > analyzed:
        header.append(italic(f"※ 검색 결과 앞 {analyzed}종목만 분석"))
    if not ok:
        header += ["", "점수를 계산할 수 있는 종목이 없습니다."]
        return ["\n".join(header)] + ([_skipped_section(skipped)] if skipped else [])

    best = ok[0]
    items = best.item_scores
    adjust = (
        f", 시황 {best.market_adjust:+d} ({best.regime_market} {best.regime_label})"
        if best.market_adjust
        else ""
    )
    if best.sector_adjust:
        adjust += f", 섹터 {best.sector_adjust:+d}"
    if best.scale_adjust:
        adjust += f", 추매 {best.scale_adjust:+d}"
    if best.plan_adjust:
        adjust += f", 목표 여력 부족 {best.plan_adjust:+d}"
    if best.market_panic and best.total == market_analyzer.PANIC_TOTAL_CAP:
        adjust += f", Panic 상한 {market_analyzer.PANIC_TOTAL_CAP}점"
    summary = [
        bold("[추천 종목]") + "  " + under(f"{best.name}({best.code})"),
        f"{level_icon(best.total)} {bold(f'총점 {best.total}/100')}",
        italic(f"항목 합계 {sum(items)}/{5 * len(items)} → {best.base_total}점{adjust}"),
    ]
    if best.sector_fit:
        summary.append(esc(f"* 섹터 동향: {best.sector_fit.line}"))
    if best.scale_in and best.scale_in.held:
        summary.append(esc(f"* {best.scale_in.label} · {best.scale_in.holding_text}"))
        summary.append(italic(best.scale_in.reason))
    if best.panic_buy:
        from trading.panic_review import stock_lines

        summary += [esc(line) for line in stock_lines(best.panic_buy)]
    if best.plan:
        summary += plan_html(best.plan)

    item_blocks: list[str] = []
    for attr, label in _labels(_LABELS, result.chart_only):
        if result.strategy == "pullback":
            label = _PULLBACK_LABELS.get(attr, label)
        score = getattr(best, attr)
        mark = "미평가" if score is None else f"{stars(score)} {bold(f'{score}/5')}"
        lines = [f"{_item_icon(score)} {esc(label)}  {mark}"]
        detail = best.details.get(attr, "").splitlines()
        if detail:
            lines.append(fold(detail))
        item_blocks.append("\n".join(lines))
    if best.plan.get("basis"):
        item_blocks.append("\n".join([bold("[매매 계획 근거]"), fold(best.plan["basis"])]))
    item_blocks[0] = f"{bold('[항목별 점수]')} — 인용 블록을 누르면 근거가 펼쳐집니다\n{item_blocks[0]}"

    sections = [
        "\n".join(header),
        "\n".join(summary),
        *item_blocks,
        _ranking_section(ok[:top_n], result.chart_only),
    ]
    panic = panic_section(ok[:top_n], result.regimes)
    if panic:
        sections.append(panic)
    if skipped:
        sections.append(_skipped_section(skipped))
    return sections


def panic_section(scores: list[StockScore], regimes: dict[str, MarketStatus]) -> str:
    """상위 종목 중 Panic 시장 종목의 '🧯 패닉 추매 검토' HTML 블록 (없으면 빈 문자열)."""
    from trading.panic_review import PanicItem, review_html

    items = [
        PanicItem(s.code, s.name, regimes[s.market], s.panic_buy, s.uncapped_total)
        for s in scores
        if s.panic_buy is not None and s.market in regimes
    ]
    return review_html(items, title="상위 종목") if items else ""


def plan_html(plan: dict) -> list[str]:
    """🎯 타점(지지·저항 근거 포함) + 손익비 + 계산 기준 (HTML 줄 목록)."""
    head, rr = plan_text(plan)
    return [
        f"* {esc(head)}",
        bold(esc(rr)),
        italic(
            f"손절 = 아래 지지(이평·매물대) −1% (ATR×1~{recm_scoring.PLAN_MAX_STOP_ATR:g}) · "
            f"목표 = 위 첫 저항(매물대 하단·MA60/MA120, ATR×{recm_scoring.PLAN_MIN_TARGET_ATR:g} 미만이면 감점)"
        ),
    ]


def chart_item_text(s: StockScore, *, with_market: bool = True) -> str:
    """'거래량4 · 차트5 · RSI3 · 스토4 · KOSPI Bear-10' — recmtotal 은 시황을 따로 표시(with_market=False)."""
    parts = [
        f"{label}{'-' if getattr(s, attr) is None else getattr(s, attr)}"
        for attr, label in _labels(_SHORT_LABELS, s.chart_only)
    ]
    if with_market and s.market_adjust:
        where = f"{s.regime_market} {s.regime_label}" if s.regime_market else "시황"
        parts.append(f"{where}{s.market_adjust:+d}")
    if with_market and s.sector_adjust:
        parts.append(f"섹터{s.sector_adjust:+d}")
    if with_market and s.scale_in and s.scale_in.held:
        parts.append(f"보유·추매{s.scale_adjust:+d}" if s.scale_adjust else "보유")
    if s.plan_adjust:
        parts.append(f"목표여력{s.plan_adjust:+d}")
    return " · ".join(parts)


def _ranking_section(top: list[StockScore], chart_only: bool = False) -> str:
    lines = [
        "====================",
        bold(f"[상위 {len(top)}종목]"),
        "====================",
        italic(
            "항목별 5점 · 끝의 'KOSPI Bear-10' = 종목 소속 시장 Market Score · '섹터+10/-5' = 업종 동반 상승/나홀로 상승"
            + ("" if chart_only else " · '-'=미평가")
        ),
    ]
    for rank, s in enumerate(top, start=1):
        lines.append(f"[{rank}] {bold(f'{s.name}({s.code})')} {bold(f'{s.total}점')}")
        lines.append(f" - {esc(chart_item_text(s))}")
    return "\n".join(lines)


def _skipped_section(skipped: list[StockScore]) -> str:
    excluded = [s for s in skipped if s.excluded]
    failed = [s for s in skipped if s.error]
    lines: list[str] = []
    if excluded:
        lines.append(bold(f"[제외 {len(excluded)}종목]") + " (관리·경고·스팩·유동성)")
        rows = [f"{s.name}({s.code}): {s.excluded}" for s in excluded[:10]]
        if len(excluded) > 10:
            rows.append(f"외 {len(excluded) - 10}종목")
        lines.append(fold(rows))
    if failed:
        lines.append(bold(f"[분석 실패 {len(failed)}종목]"))
        rows = [f"{s.name}({s.code}): {s.error}" for s in failed[:10]]
        if len(failed) > 10:
            rows.append(f"외 {len(failed) - 10}종목")
        lines.append(fold(rows))
    return "\n".join(lines)


def format_report(cond_seq: str, result: RecommendResult, top_n: int = 5) -> str:
    """터미널 출력용 일반 텍스트."""
    return to_plain("\n\n".join(report_sections(cond_seq, result, top_n)))


def _main() -> None:
    import sys

    from telegram.commands.login import handle_login
    from trading.recm_scoring import parse_strategy
    from utils import session

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    if len(sys.argv) < 2:
        print(
            "사용법: python -m trading.stock_recommender {조건식번호} [paper|real] [최대종목수] [pullback|trend]"
        )
        return
    cond_seq = sys.argv[1]
    mode = sys.argv[2] if len(sys.argv) > 2 else "paper"
    max_stocks = int(sys.argv[3]) if len(sys.argv) > 3 else DEFAULT_MAX_STOCKS
    strategy = parse_strategy(sys.argv[4] if len(sys.argv) > 4 else None) or DEFAULT_STRATEGY

    login_msg = handle_login(mode)
    if not session.get_token():
        print(login_msg)
        return
    host = session.get_host_url()
    result = recommend(
        host,
        cond_seq,
        max_stocks=max_stocks,
        strategy=strategy,
        progress=lambda i, n, s: print(format_progress(i, n, s), flush=True),
        on_status=lambda m: print(m, flush=True),
        mode=mode,
    )
    print(format_report(cond_seq, result))


if __name__ == "__main__":
    _main()
