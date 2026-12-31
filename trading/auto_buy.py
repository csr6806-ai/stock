"""auto buy — recmtotal 총점 순위대로 예산을 순차 배정(Cascading)해 매수 + 자동 손절 연동.

  0) 시황 게이트(최우선): 종목 소속 시장 Panic → 그 종목 일반 매수 차단 · Bear → 배정 금액 = 잔액 × 50%
     패닉 추매 검토(auto_buy.panic_mode, trading/panic_review.py): block 이 아니면
       Panic 시장 종목은 Panic 상한(50점) 전 총점으로 min_score 를 보고 차단 대신 패닉 추매 판정 노출
       (양 시장 Panic 이어도 조건검색·채점은 진행 · 일반 매수만 종목별로 skip · 추매 검토만)
       review 는 주문 없음, approve 는 [ADD] 종목만 y 승인 후 주문
     섹터 게이트: Fake Rise → 배정 × 50% · Mega Theme → 배정 × 120% (시황 축소와 곱)
  1) run_total(조건식) 로 수급55%+차트25%+섹터5%+시황5%+유동성5%+재료5% 가중 통합 점수 → 총점 ≥ min_score 만 후보
     news 옵션: AI 뉴스·공시 점수(±30) 가감, 치명적 악재 종목은 0점으로 차단 (리포트에 차단 사유 표시)
  2) 순위: 총점 → 수급 점수 → 20일 평균 거래대금 (모두 내림차순)
  3) 매수 불가 종목 제외: 분할 매수 한도 완료(기본 3/3, 평가≤500만원이면 최대 7회)·같은 종목 당일 분할 매수 1회(총점 70점 초과는 오전·오후 각 1회)·분할 주문 체결 대기·블랙리스트·매도 쿨다운·체결 대기 중·손절가 없음
     보유 종목은 추매 판정(recm_scoring.evaluate_additional_buy) 통과 시에만 추매 — 물타기 차단·비중 한도는 제외
  4) D+2 추정예수금 ≥ 예산 확인 후 1순위부터 순서대로
       현재가 조회 → 현재가 ≤ 손절가면 건너뜀
       3분할 매수(fractional_manager): buy_step 0 이면 타겟 예산 = min(잔액 × 시황·섹터 비율, Max Weight 여력) 저장,
       이번 집행액 = 타겟 예산의 1/3.
       buy_step 1·2(2·3차): target_budget_reclamp 시 저장 타겟을 min(저장, 현재여력)으로만 하향 재클램프
       (상향 금지) · 이미 집행분(stored×step/3)을 반영한 회차 금액으로 과추매 방지 · 하향분은 fractional 상태에 저장
       배정액 = min(집행액, 잔액 × 시황·섹터 비율, ⌊전체 자산 × 20%⌋ − 현재 매입금액)  (portfolio_manager Max Weight)
       — 쓰지 않은 잔액은 다음 순위 종목에 넘어간다 · buy_step 은 체결 확인 후에만 오른다
       수량 = 배정액 // 주문가 → 1주 이상이면 진입 필터(entry_guard: 시간·시황·유동성·거래량·체결강도·호가·VWAP·
       RSI·MACD·추격·계획 손익비·업종 분산·재진입) 통과 시 매수 주문, 접수되면 잔액 -= 수량 × 주문가
       1주도 못 사거나 필터에 막히면 건너뛰고 다음 순위 확인 (주문 간 0.3초)
     잔액으로 살 수 있는 후보가 없거나 보유 종목 상한(신규 종목만)에 닿으면 종료
  5) 접수 즉시 auto_stop 청산 큐 등록 (exit_policy: ATR 손절 3~6%·하한선 −7%·1/2차 익절·트레일링)
       신규: max(recmchart 매매 계획 손절가, 정책 손절가) · 2차 익절 = 추천 목표가
       추매: 예상 새 평단 = (기존 수량×평단 + 추매 수량×주문가) // 합계 수량,
             손절가 = max(지지선 손절가, 새 평단 × 93%, 정책 손절가) 로 교체 (보유 전체 수량 감시)

주문가 = 현재가 +limit_ticks 틱 지정가 (0 이면 시장가, 차감 기준은 현재가).
지정가를 쓰는 이유: 시장가 매수는 상한가 기준으로 주문가능금액을 잡아 예산만큼의 예수금으로는 거부될 수
있고, 체결가가 잔액을 넘을 수 있다. 현재가 +2틱 지정가는 즉시 체결되면서 잔액을 넘지 않는다.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from pathlib import Path
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from api.ka10001 import fn_ka10001
from api.kt00001 import fetch_d2_deposit
from trading.safety_guard import get_warmup_scale, guarded_buy
from trading import auto_stop
from trading import market_analyzer
from trading.market_analyzer import MarketStatus, get_market_status, market_panel_lines
from trading.ai_news_analyzer import NewsScore, news_line
from trading.fractional_manager import (
    EXTENDED_BUY_MAX_STEP,
    MAX_STEP,
    SIDE_BUY,
    SMALL_HOLDING_KRW,
    badge,
    buy_cap_for_holding,
    clamp_followup_target,
    is_buy_maxed,
    split_buy_skip_reason,
    manager as fractional,
    position_notional_krw,
    tranche_amount,
)
from trading.panic_review import PanicItem, PanicPending, orders_from, review_holdings, review_lines
from trading.portfolio_manager import MAX_WEIGHT_PCT, Portfolio, get_portfolio, sync_portfolio_deposit
from trading.entry_guard import SOURCE_AUTO, GuardResult, check_entry, record_entry
from trading.recm_scoring import DEFAULT_STRATEGY, PanicBuy, ScaleIn
from trading.recm_total import TotalItem, run_total
from trading.sector_analyzer import SectorFit
from trading.signal_log import record_buy_decisions
from trading.trade_journal import score_columns
from utils.condition_names import condition_label
from utils.krx_tick import align_krx_price, price_plus_ticks
from utils.market_hours import is_market_open
from utils.sell_cooldown import buy_block_reason
from utils.settings import get_auto_buy_settings, get_exit_policy, get_market_hours, get_max_holdings
from utils.stock_blacklist import trade_block_reason

ORDER_INTERVAL_SEC = 0.3  # 키움 주문 TR 초당 5회 제한
SCALE_STOP_PCT = 7  # 추매 후 손절가 하한: 새 평단 대비 최대 -7%
STRATEGY_TAG = "auto_buy"
REPORT_MAX_RANKS = 15

class AutoBuyError(Exception):
    """실행을 취소해야 하는 사유 (사용자 안내 문구)."""


@dataclass
class BuyCandidate:
    rank: int
    code: str
    name: str
    score: int
    sd_score: int
    avg_value: float  # 20일 평균 거래대금(백만원)
    stop: int
    market: MarketStatus | None = None
    sector: SectorFit | None = None
    scale_in: ScaleIn | None = None
    news: NewsScore | None = None
    step: int = 0  # 체결 확인된 분할 매수 회차 (fractional buy_step)
    target_budget: int = 0  # 분할 매수 총 타겟 예산
    target_budget_prev: int = 0  # 재클램프 전 타겟 (0 = 미클램프)
    risk_stop_pct: float = 0.0  # 1R 사이징에 쓴 손절폭 %
    risk_alloc_before: int = 0  # 1R 캡 전 배정
    risk_alloc_after: int = 0  # 1R 캡 후 배정
    buy_to_step: int | None = None  # 주문 시 fractional to_step 오버라이드 (최대예수금 1차 전액 등)
    buy_step_cap: int = MAX_STEP  # 보유금액 기준 회차 상한 (소액이면 7)
    holding_krw: int = 0  # 필터 시점 평가금액
    max_deposit_full: bool = False  # 최대예수금 모드에서 1차 타겟 전액 집행
    maxed: bool = False  # 분할 매수 회차 상한 도달로 차단
    price: int = 0
    order_price: int = 0  # 0 = 시장가
    qty: int = 0
    ord_no: str = ""
    error: str = ""  # 주문 거부·오류
    skip: str = ""  # 주문하지 않은 사유
    note: str = ""  # 시황 비중 축소 안내
    capped: bool = False  # Max Weight 한도로 배정액을 줄임
    weight_locked: bool = False  # Max Weight 여력이 1주 가격 미만이라 스킵
    held_qty: int = 0  # 추매 전 보유 수량
    held_avg: int = 0  # 추매 전 평단
    new_avg: int = 0  # 추매 후 예상 평단
    new_stop: int = 0  # 추매 후 재설정 손절가
    panic: PanicBuy | None = None  # 소속 시장 Panic 일 때 패닉 추매 판정
    uncapped: int = 0  # Panic 50점 상한 적용 전 총점
    plan: dict = field(default_factory=dict)  # 추천 매매 계획 (entry·stop·target)
    target: int = 0  # 추천 목표가 → 2차 익절가
    atr_pct: float = 0.0
    strategy: str = DEFAULT_STRATEGY
    guard: GuardResult | None = None  # 진입 필터 결과
    tp1: int = 0  # 등록된 1·2차 익절가
    tp2: int = 0
    chart_score: int = 0  # 차트 raw_total (시황 보정 전)
    stock_total: int = 0  # 차트·수급 본점수(재정규화, Guard용)
    market_adjust: int = 0
    scores: dict = field(default_factory=dict)  # 주문 근거 기록용 종합 점수 구성 (trade_journal.score_columns)
    gemini_scale: float = 1.0  # CAUTION 시 0.5 등 — cascade 배정액 배율
    gemini_verdict: str = ""  # APPROVE/CAUTION/REJECT/SKIP
    tranche_action: str = ""  # CONTINUE/HALF/HALT (AG2)
    timing_action: str = ""  # OK/WAIT/SCALE (AG4)
    scale_in_action: str = ""  # CONTINUE/HALF/HALT (AG5)
    cond_seqs: list[str] = field(default_factory=list)  # 조건검색식 출처
    soften_reasons: list[str] = field(default_factory=list)  # 복합감액 사유 태그
    scale_factors: dict[str, float] = field(default_factory=dict)  # 사유별 배율
    soften_details: list[str] = field(default_factory=list)  # ENTRY_SOFT 세부 (NEAR_MISS_* 등, 배율 미적용)
    cap_reason: str = ""  # 배정액을 줄인 상한 체인 (ROOM_20PCT>1R_CAP 등)
    requested_alloc: int = 0  # 상한 적용 전 요청 배정
    daily_cap_trimmed: bool = False  # 일일 매수 한도 잔여로 배정을 줄임
    sizing_steps: list[dict] = field(default_factory=list)  # 최종 매수 금액이 정해진 단계
    cond_strategy_key: str = "default"  # 단타/스윙/역매공파/default
    primary_cond_seq: str = ""
    strategy_key: str = "default"
    max_hold_bdays: int | None = None
    cond_max_amount_krw: int | None = None  # 전략별 종목당 누적 상한
    cond_room_krw: int | None = None  # 보유+예정 차감 후 잔여 한도
    cond_adv_cap_krw: int | None = None  # 거래대금 대비 유동성 캡
    filled_today: bool = False  # 이번 실행 주문은 아니어도 오늘 매수 체결이 확인됨

    @property
    def ordered(self) -> bool:
        return bool(self.ord_no) and not self.error

    @property
    def adding(self) -> bool:
        return self.scale_in is not None and self.scale_in.held

    @property
    def next_step(self) -> int:
        cap = max(1, int(self.buy_step_cap or MAX_STEP))
        if self.buy_to_step is not None:
            return min(max(int(self.buy_to_step), self.step + 1), cap)
        return min(self.step + 1, cap)

    @property
    def label(self) -> str:
        if self.maxed:
            return "매수 차단"
        n = self.next_step
        cap = max(1, int(self.buy_step_cap or MAX_STEP))
        if n == 1:
            return "1차 분할 추매 진입" if self.adding else "1차 매수 진입"
        return f"{n}차 {'최종' if n >= cap else '추가'} 매수"

    @property
    def market_pct(self) -> int:
        return int(round(market_analyzer.BUY_BEAR_RATIO * 100)) if self.market is not None and self.market.state == "Bear" else 100

    @property
    def sector_pct(self) -> int:
        return int(round(self.sector.budget_ratio * 100)) if self.sector else 100

    @property
    def budget_pct(self) -> int:
        """잔액 중 이 종목에 쓸 비율(%) = 시황(Bear 시 BUY_BEAR_RATIO) × 섹터(Fake 50% / Mega 120%), 정수 내림."""
        return self.market_pct * self.sector_pct // 100

    def cut_note(self) -> str:
        """비중 축소·확대 안내 (변동 없으면 빈 문자열)."""
        reasons = []
        if self.market_pct < 100:
            reasons.append(f"시황 악화({self.market.kr_name} {self.market.state}) {self.market_pct}%")
        if self.sector_pct < 100:
            reasons.append(f"섹터 Fake({self.sector.sector.name} 엇박자) {self.sector_pct}%")
        elif self.sector_pct > 100:
            reasons.append(f"섹터 Mega({self.sector.sector.name} 주도테마) {self.sector_pct}%")
        if not reasons:
            return ""
        if len(reasons) == 1 and self.market_pct < 100 and self.sector_pct == 100:
            return (
                f"시황 악화({self.market.kr_name} {self.market.state})로 인해 {self.name}의 매수 비중을 "
                f"{100 - self.budget_pct}% 축소 집행합니다."
            )
        if self.budget_pct > 100:
            return f"{' × '.join(reasons)} → {self.name}의 할당 예산을 {self.budget_pct}%로 확대합니다."
        return f"{' × '.join(reasons)} → {self.name}의 할당 예산 중 {self.budget_pct}%만 부분 매수합니다."

    @property
    def unit(self) -> int:
        """잔액 차감 기준 1주 가격."""
        return self.order_price or self.price

    @property
    def amount(self) -> int:
        return self.qty * self.unit


@dataclass
class AutoBuyResult:
    budget: int
    cond_seq: str
    min_score: int
    deposit: int = 0
    screened: int = 0
    top_scores: list[tuple[str, int]] = field(default_factory=list)
    ranked: list[BuyCandidate] = field(default_factory=list)
    markets: dict[str, MarketStatus] = field(default_factory=dict)
    blocked_all: str = ""  # 예약 필드(미사용) — 양 시장 Panic 전면 차단은 제거됨
    news: bool = False
    news_blocked: list[str] = field(default_factory=list)  # 치명적 악재로 0점 차단된 종목 (사유 포함)
    portfolio: Portfolio | None = None
    panic_mode: str = "block"
    panic_items: list[PanicItem] = field(default_factory=list)
    panic_pending: PanicPending | None = None  # approve 모드 승인 대기 주문 (텔레그램이 큐 등록)
    buy_review: object | None = None  # expert_review.ReviewResult (경계 점수 게이트)
    gemini_gate_summary: str = ""
    tranche_gate_summary: str = ""  # AG2 분할 회차
    timing_gate_summary: str = ""  # AG4 고득점 타이밍
    scale_in_gate_summary: str = ""  # AG5 추매
    basket_gate_summary: str = ""  # AG3 바스켓 집중
    basket_gate_lines: list[str] = field(default_factory=list)
    run_at: datetime = field(default_factory=datetime.now)
    signal_age_sec: int = 0  # A14
    signal_stale: bool = False  # A14
    crowd_summary: str = ""  # A13
    risk_sizing_report: str = ""  # 1R 리스크 사이징 요약
    vi_guard_report: str = ""  # 장중 VI 변동성 안전장치 요약
    compound_soften_summary: str = ""  # 복합감액·재배분 요약
    sizing_cap_summary: str = ""  # 배정 상한 사유 요약
    condition_amount_cap_report: str = ""  # 조건식 전략별 금액 상한 요약
    max_deposit_mode: bool = False  # 예산≈예수금 최대예수금 모드
    budget_fit_note: str = ""  # 예수금 하향 조정 안내

    @property
    def spent(self) -> int:
        return sum(c.amount for c in self.ranked if c.ordered)


# 가드 soft 묶음 태그 — soft_passes / preflight 는 이 한 장으로만 배율 적용
ENTRY_SOFT_TAG = "ENTRY_SOFT"
_SOFTEN_LABELS = {
    "GEMINI_BORDER": "AI 매수 경계",
    "ENTRY_SOFT": "진입 필터 근접 완화",
    "STALE_SIGNAL": "매수 신호 지연",
    "SECTOR_CROWD": "섹터 과밀",
    "PREFLIGHT_DRIFT": "주문 직전 가격 차이",
    "NEAR_MISS_RR": "손익비 근접",
    "NEAR_MISS_LIQ": "유동성 근접",
    "NEAR_MISS_SPREAD": "호가 차이 근접",
    "NEAR_MISS_BOOK": "호가 잔량 근접",
    "NEAR_MISS_VWAP": "VWAP 근접",
    "NEAR_MISS_VOLUME": "거래량 근접",
    "NEAR_MISS_RSI": "RSI 근접",
    "NEAR_MISS_MACD": "MACD 근접",
    "NEAR_MISS_CHASE": "추격 근접",
    "NEAR_MISS": "진입 조건 근접",
}
_GRADE_LABELS = {
    "GEMINI_CAUTION_HIGH": "AI 주의 · 75점 이상",
    "GEMINI_CAUTION_MID": "AI 주의 · 75점 미만",
    "GEMINI_REJECT_MID": "AI 거절 · 70점 이상",
    "GEMINI_REJECT_LOW": "AI 거절 · 70점 미만",
    "GEMINI_NONE": "AI 감액 없음",
    "GEMINI_FLAT": "AI 일괄 감액",
    "ENTRY_SOFT_SINGLE": "진입 근접 1개",
    "ENTRY_SOFT_MULTI_2": "진입 근접 2개",
    "ENTRY_SOFT_MULTI_3+": "진입 근접 3개 이상",
    "ENTRY_SOFT_DRIFT_MID": "주문 직전 가격 차이",
    "ENTRY_SOFT_NONE": "진입 근접 없음",
    "ENTRY_SOFT_FLAT": "진입 근접 일괄 감액",
    "STALE_MILD": "신호 지연 가벼움",
    "STALE_MID": "신호 지연 보통",
    "STALE_SEVERE": "신호 지연 큼",
    "STALE_FRESH": "신호 유효",
    "STALE_FLAT": "신호 지연 일괄 감액",
    "CROWD_OVER_1": "섹터 유지 순위 1칸 초과",
    "CROWD_OVER_2": "섹터 유지 순위 2칸 초과",
    "CROWD_OVER_3+": "섹터 유지 순위 3칸 이상 초과",
    "CROWD_KEEP": "섹터 유지 순위 안",
    "CROWD_FLAT": "섹터 과밀 일괄 감액",
}


def soften_reason_label(tag: str) -> str:
    """리포트에 보이는 감액 사유 이름."""
    raw = str(tag or "").strip()
    if not raw:
        return ""
    if raw in _SOFTEN_LABELS:
        return _SOFTEN_LABELS[raw]
    if raw.startswith("NEAR_MISS_"):
        return "진입 조건 근접"
    return raw


def soften_grade_label(grade: str) -> str:
    """등급 토큰을 한글 설명으로 바꾼다. 배율 숫자는 뒤에 남긴다."""
    text = str(grade or "").strip()
    if not text:
        return ""
    name, _, scale = text.partition(":")
    label = _GRADE_LABELS.get(name, soften_reason_label(name))
    return f"{label} · 배율 {scale}" if scale else label
# 플래그 개수·배율 하한 검사에서 제외 (배정 곱에는 포함) — AI 경계는 가드 soft 와 독립
_DEFAULT_ORTHOGONAL_SOFTEN = frozenset({"GEMINI_BORDER"})
# 레거시·세부 태그를 ENTRY_SOFT 버킷으로 접기
_ENTRY_SOFT_ALIASES = frozenset({"ENTRY_SOFT", "PREFLIGHT_DRIFT"})


def _clamp_scale(scale: float | None) -> float:
    """Invalid/NaN → 1.0, scale<=0 → 0.0, else clamp to [0, 1]."""
    try:
        v = float(scale)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 1.0
    if math.isnan(v) or math.isinf(v):
        return 1.0
    if v <= 0:
        return 0.0
    return max(0.0, min(1.0, v))


def _tiered_soften_enabled(cfg: dict | None) -> bool:
    if not cfg:
        return True
    return bool(cfg.get("tiered_soften_enabled", True))


def _soften_tier_scales(cfg: dict | None) -> tuple[float, float, float]:
    """경미/보통/심각 배율. 타입·NaN 이면 (0.75, 0.50, 0.25)."""
    cfg = cfg or {}
    fallback = (0.75, 0.50, 0.25)
    keys = ("soften_tier_mild", "soften_tier_mid", "soften_tier_severe")
    out: list[float] = []
    for key, default in zip(keys, fallback):
        try:
            raw = float(cfg.get(key, default))
        except (TypeError, ValueError):
            return fallback
        if math.isnan(raw) or math.isinf(raw):
            return fallback
        clamped = _clamp_scale(raw)
        out.append(max(0.1, min(1.0, clamped if clamped > 0 else default)))
    return out[0], out[1], out[2]


def _cfg_float(cfg: dict | None, key: str, default: float) -> float:
    try:
        value = float((cfg or {}).get(key, default))
    except (TypeError, ValueError):
        return default
    if math.isnan(value) or math.isinf(value):
        return default
    return value


def _append_soften_detail(c: BuyCandidate, detail: str) -> None:
    text = str(detail or "").strip()
    if text and text not in c.soften_details:
        c.soften_details.append(text)


def _entry_soft_detail_tags(details: list[str] | None) -> list[str]:
    """등급 라벨을 빼고 실제 진입 soft 사유만 남긴다."""
    clean: list[str] = []
    for raw in details or []:
        tag = str(raw or "").strip()
        if not tag or tag in clean:
            continue
        head = tag.split(":", 1)[0]
        if head.startswith(("ENTRY_SOFT_", "GEMINI_", "STALE_", "CROWD_")):
            continue
        clean.append(tag)
    return clean


def _resolve_gemini_border_scale(verdict: str, score: float, min_score: float, cfg: dict) -> float:
    """CAUTION/REJECT 경중에 따라 GEMINI_BORDER 배율을 고른다."""
    cfg = cfg or {}
    mild, mid, severe = _soften_tier_scales(cfg)
    label = str(verdict or "").upper().strip()
    try:
        sc = float(score)
    except (TypeError, ValueError):
        sc = 0.0
    try:
        floor = float(min_score)
    except (TypeError, ValueError):
        floor = 0.0
    if not _tiered_soften_enabled(cfg):
        if label in ("CAUTION", "REJECT"):
            return 0.5
        return 1.0
    if label == "CAUTION":
        high = _cfg_float(cfg, "gemini_caution_high_score", 75.0)
        return mild if sc >= high else mid
    if label == "REJECT":
        if not bool(cfg.get("gemini_reject_soften", True)) or sc < floor:
            return 1.0
        mid_score = _cfg_float(cfg, "gemini_reject_mid_score", 70.0)
        return mid if sc >= mid_score else severe
    return 1.0


def _gemini_border_grade(verdict: str, score: float, min_score: float, cfg: dict) -> str:
    scale = _resolve_gemini_border_scale(verdict, score, min_score, cfg)
    label = str(verdict or "").upper().strip()
    if not _tiered_soften_enabled(cfg):
        return f"GEMINI_FLAT:{scale:g}"
    if label == "CAUTION":
        high = _cfg_float(cfg, "gemini_caution_high_score", 75.0)
        name = "GEMINI_CAUTION_HIGH" if float(score) >= high else "GEMINI_CAUTION_MID"
        return f"{name}:{scale:g}"
    if label == "REJECT":
        mid_score = _cfg_float(cfg, "gemini_reject_mid_score", 70.0)
        name = "GEMINI_REJECT_MID" if float(score) >= mid_score else "GEMINI_REJECT_LOW"
        return f"{name}:{scale:g}"
    return f"GEMINI_NONE:{scale:g}"


def _resolve_stale_signal_scale(age_sec: float, max_age_sec: float, cfg: dict) -> float:
    """신호 노후 배수에 따라 STALE_SIGNAL 배율을 고른다."""
    cfg = cfg or {}
    try:
        age = float(age_sec)
        max_age = float(max_age_sec)
    except (TypeError, ValueError):
        return 1.0
    if math.isnan(age) or math.isinf(age) or age < 0:
        return 1.0
    if max_age <= 0 or age <= max_age:
        return 1.0
    if not _tiered_soften_enabled(cfg):
        return max(0.1, min(1.0, _cfg_float(cfg, "buy_stale_scale", 0.5)))
    mild, mid, severe = _soften_tier_scales(cfg)
    ratio = age / max_age
    mild_max = _cfg_float(cfg, "stale_mild_ratio_max", 1.5)
    mid_max = _cfg_float(cfg, "stale_mid_ratio_max", 2.5)
    if ratio <= mild_max:
        return mild
    if ratio <= mid_max:
        return mid
    return severe


def _stale_signal_grade(age_sec: float, max_age_sec: float, cfg: dict) -> str:
    scale = _resolve_stale_signal_scale(age_sec, max_age_sec, cfg)
    if scale >= 1.0:
        return f"STALE_FRESH:{scale:g}"
    if not _tiered_soften_enabled(cfg):
        return f"STALE_FLAT:{scale:g}"
    try:
        ratio = float(age_sec) / float(max_age_sec)
    except (TypeError, ValueError, ZeroDivisionError):
        return f"STALE_FRESH:1"
    mild_max = _cfg_float(cfg, "stale_mild_ratio_max", 1.5)
    mid_max = _cfg_float(cfg, "stale_mid_ratio_max", 2.5)
    if ratio <= mild_max:
        name = "STALE_MILD"
    elif ratio <= mid_max:
        name = "STALE_MID"
    else:
        name = "STALE_SEVERE"
    return f"{name}:{scale:g}"


def _resolve_sector_crowd_scale(rank_over: int, cfg: dict) -> float:
    """섹터 유지 순위를 넘긴 칸 수에 따라 SECTOR_CROWD 배율을 고른다."""
    cfg = cfg or {}
    try:
        over = int(rank_over)
    except (TypeError, ValueError):
        return 1.0
    if over <= 0:
        return 1.0
    if not _tiered_soften_enabled(cfg):
        return 0.5
    mild, mid, severe = _soften_tier_scales(cfg)
    if over == 1:
        return mild
    if over == 2:
        return mid
    return severe


def _sector_crowd_grade(rank_over: int, cfg: dict) -> str:
    scale = _resolve_sector_crowd_scale(rank_over, cfg)
    if scale >= 1.0:
        return f"CROWD_KEEP:{scale:g}"
    if not _tiered_soften_enabled(cfg):
        return f"CROWD_FLAT:{scale:g}"
    try:
        over = int(rank_over)
    except (TypeError, ValueError):
        over = 0
    if over <= 1:
        name = "CROWD_OVER_1"
    elif over == 2:
        name = "CROWD_OVER_2"
    else:
        name = "CROWD_OVER_3+"
    return f"{name}:{scale:g}"


def _resolve_entry_soft_scale(
    details: list[str],
    *,
    drift_pct: float | None = None,
    preflight_max_drift_pct: float | None = None,
    cfg: dict | None = None,
) -> float:
    """세부 사유 건수와 드리프트 비율로 ENTRY_SOFT 배율을 고른다."""
    cfg = cfg or {}
    clean = _entry_soft_detail_tags(details)
    if not clean:
        return 1.0
    if not _tiered_soften_enabled(cfg):
        if any(tag == "PREFLIGHT_DRIFT" or tag.startswith("PREFLIGHT") for tag in clean) and not any(
            tag.startswith("NEAR_MISS_") for tag in clean
        ):
            return max(0.1, min(1.0, _cfg_float(cfg, "preflight_soft_scale", 0.5)))
        return max(0.1, min(1.0, _cfg_float(cfg, "near_miss_scale", 0.5)))
    mild, mid, severe = _soften_tier_scales(cfg)
    severe_n = int(_cfg_float(cfg, "entry_soft_severe_count", 3))
    # 진입 필터 근접 완화는 심각 배율 0.25까지 내리지 않는다. 3개 이상이어도 0.50.
    if len(clean) >= max(3, severe_n):
        return mid
    if len(clean) == 2:
        return mid
    if len(clean) == 1 and clean[0] == "PREFLIGHT_DRIFT":
        try:
            drift = abs(float(drift_pct)) if drift_pct is not None else None
            limit = float(preflight_max_drift_pct) if preflight_max_drift_pct is not None else None
        except (TypeError, ValueError):
            drift = None
            limit = None
        ratio_cut = _cfg_float(cfg, "entry_soft_drift_mid_ratio", 0.7)
        if drift is not None and limit is not None and limit > 0 and (drift / limit) >= ratio_cut:
            return mild
    return mild


def _entry_soft_grade(
    details: list[str],
    *,
    drift_pct: float | None = None,
    preflight_max_drift_pct: float | None = None,
    cfg: dict | None = None,
) -> str:
    scale = _resolve_entry_soft_scale(
        details,
        drift_pct=drift_pct,
        preflight_max_drift_pct=preflight_max_drift_pct,
        cfg=cfg,
    )
    clean = _entry_soft_detail_tags(details)
    if not clean:
        return f"ENTRY_SOFT_NONE:{scale:g}"
    if not _tiered_soften_enabled(cfg):
        return f"ENTRY_SOFT_FLAT:{scale:g}"
    if len(clean) >= 3:
        name = "ENTRY_SOFT_MULTI_3+"
    elif len(clean) == 2:
        name = "ENTRY_SOFT_MULTI_2"
    elif clean == ["PREFLIGHT_DRIFT"] and abs(scale - _soften_tier_scales(cfg)[1]) < 1e-9:
        name = "ENTRY_SOFT_DRIFT_MID"
    else:
        name = "ENTRY_SOFT_SINGLE"
    return f"{name}:{scale:g}"


def _record_soften(c: BuyCandidate, reason: str, scale: float) -> None:
    """Append unique soften reason and store clamped scale_factors[reason]."""
    tag = str(reason or "").strip()
    if not tag:
        return
    clamped = _clamp_scale(scale)
    if tag not in c.soften_reasons:
        c.soften_reasons.append(tag)
    c.scale_factors[tag] = clamped


def _soft_detail_tag(sp: object) -> str:
    """GuardCheck → 표시용 세부 태그 (배율에는 쓰지 않음)."""
    tag = (getattr(sp, "tag", "") or "").strip()
    if tag:
        return tag
    key = (getattr(sp, "key", "") or "").strip().lower()
    if key in ("plan", "rr"):
        return "NEAR_MISS_RR"
    if key in ("liquidity", "volume"):
        return "NEAR_MISS_LIQ"
    if key in ("drift", "preflight"):
        return "PREFLIGHT_DRIFT"
    return f"NEAR_MISS_{key.upper()}" if key else "NEAR_MISS"


def _record_entry_soft(c: BuyCandidate, scale: float, details: list[str] | None = None) -> None:
    """가드 soft 를 ENTRY_SOFT 한 장으로 기록. 세부 태그는 soften_details 만."""
    for d in details or []:
        t = str(d or "").strip()
        if t and t not in c.soften_details:
            c.soften_details.append(t)
    prev = c.scale_factors.get(ENTRY_SOFT_TAG)
    # 이미 있으면 더 작은(강한) 배율 유지 — preflight 가 이어서 와도 ×0.25 되지 않음
    if prev is not None:
        scale = min(_clamp_scale(prev), _clamp_scale(scale))
    _record_soften(c, ENTRY_SOFT_TAG, scale)


def _orthogonal_soften_flags(cfg: dict) -> frozenset[str]:
    raw = cfg.get("orthogonal_soften_flags")
    if raw is None:
        return _DEFAULT_ORTHOGONAL_SOFTEN
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, (list, tuple, set, frozenset)):
        items = list(raw)
    else:
        return _DEFAULT_ORTHOGONAL_SOFTEN
    out = {str(x).strip() for x in items if str(x).strip()}
    return frozenset(out) if out else _DEFAULT_ORTHOGONAL_SOFTEN


def _is_entry_soft_family(tag: str) -> bool:
    t = (tag or "").strip()
    if not t:
        return False
    if t in _ENTRY_SOFT_ALIASES or t.startswith("NEAR_MISS_"):
        return True
    return False


def _bucket_soften_reasons(
    reasons: list[str], orthogonal: frozenset[str]
) -> tuple[list[str], list[str]]:
    """표시용 전체 태그 / 플래그·하한 검사용(직교 제외·ENTRY 계열 1개로 접기)."""
    unique = list(dict.fromkeys(r for r in reasons if r))
    counted: list[str] = []
    entry_seen = False
    for r in unique:
        if r in orthogonal:
            continue
        if _is_entry_soft_family(r):
            if not entry_seen:
                counted.append(ENTRY_SOFT_TAG)
                entry_seen = True
            continue
        counted.append(r)
    return unique, counted


def _strongest_soften_scale(factors: dict, *, skip_tags: frozenset[str] | None = None) -> float:
    """여러 감액 배율은 곱하지 않고, 가장 강한(작은) 배율 하나만 쓴다.

    ENTRY_SOFT 계열은 한 배율로 접고, skip_tags 에 있는 태그는 하한 검사에서 뺀다.
    """
    skip = skip_tags or frozenset()
    scales: list[float] = []
    entry_scale: float | None = None
    for tag, raw in (factors or {}).items():
        name = str(tag or "").strip()
        if not name or name in skip:
            continue
        scale = _clamp_scale(raw)
        if _is_entry_soft_family(name):
            entry_scale = scale if entry_scale is None else min(entry_scale, scale)
            continue
        scales.append(scale)
    if entry_scale is not None:
        scales.append(entry_scale)
    if not scales:
        return 1.0
    return max(0.0, min(1.0, min(scales)))


def _format_soften_labels(c: BuyCandidate) -> list[str]:
    """스킵 메시지용 — ENTRY_SOFT 에 세부 태그를 붙여 표시."""
    labels: list[str] = []
    details = list(dict.fromkeys(c.soften_details or []))
    for r in list(dict.fromkeys(c.soften_reasons or [])):
        if r == ENTRY_SOFT_TAG and details:
            shown = [soften_reason_label(item) for item in _entry_soft_detail_tags(details)]
            labels.append(f"{soften_reason_label(r)}({', '.join(shown)})" if shown else soften_reason_label(r))
        else:
            labels.append(soften_reason_label(r))
    return labels


_SKIP_AUDIT = Path(__file__).resolve().parent.parent / "logs" / "buy_skip_audit.jsonl"


def _soften_count_exclude_tags(cfg: dict) -> frozenset[str]:
    raw = cfg.get("soften_count_exclude_tags", ["SECTOR_CROWD"])
    if raw is None:
        return frozenset({"SECTOR_CROWD"})
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, (list, tuple, set, frozenset)):
        items = list(raw)
    else:
        return frozenset()
    return frozenset(str(x).strip() for x in items if str(x).strip())


def record_buy_skip_event(
    *,
    code: str,
    score: float,
    ref_price: float,
    reason_code: str,
    soften_reasons: list[str] | None = None,
    combined_scale: float = 1.0,
    regime: str = "",
    path: Path | None = None,
) -> bool:
    """스킵 사유를 JSONL에 남긴다. 쓰기 실패는 매수를 막지 않는다."""
    target = path or _SKIP_AUDIT
    row = {
        "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "code": str(code or ""),
        "score": float(score or 0.0),
        "ref_price": float(ref_price or 0.0),
        "reason_code": str(reason_code or ""),
        "soften_reasons": list(soften_reasons or []),
        "combined_scale": float(combined_scale or 0.0),
        "regime": str(regime or ""),
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except OSError as exc:
        print(f"[WARN] buy skip audit write failed: {exc}", flush=True)
        return False


DEFAULT_MIN_COMBINED_SCALE = 0.20  # settings-default.json auto_buy.min_combined_scale
DEFAULT_MAX_SOFTEN_FLAGS = 4  # settings-default.json auto_buy.max_soften_flags


_CAP_PLAIN = {
    "ROOM_20PCT": "계좌 20% 한도",
    "1R_CAP": "1회 손절 한도",
    "PORTFOLIO_RISK": "포트폴리오 리스크",
    "COMBINED_SCALE": "복합감액",
    "WARMUP_SCALE": "연패 워밍업",
    "DAILY_BUY_CAP": "일일 매수 한도",
    "TRANCHE_1_3": "분할 매수 1회분",
}

_CAP_REASON_KO = {
    "ROOM_20PCT": "1종목 최대 비중(20%) 한도",
    "TRANCHE_1_3": "분할 매수(1차 비중) 배정",
    "PORTFOLIO_RISK": "포트폴리오 위험 한도",
    "1R_CAP": "1회 손실 허용(1R) 한도",
    "GEMINI_SCALE": "AI(Gemini) 경계 판정 배정",
    "WARMUP_SCALE": "초기 워밍업 비중 축소",
    "COMBINED_SCALE": "복합 감액",
    "DAILY_BUY_CAP": "일일 총 매수 한도",
    "MIN_ORDER": "최소 주문 금액 미달",
}


def _cap_reason_to_ko(tag: str) -> str:
    """약어 체인 ROOM_20PCT>1R_CAP 을 쉬운 한글 체인으로 바꾼다."""
    raw = str(tag or "").strip()
    if not raw:
        return ""
    parts = []
    for piece in raw.split(">"):
        item = piece.strip()
        if not item:
            continue
        if item in _CAP_REASON_KO:
            parts.append(_CAP_REASON_KO[item])
        elif item.startswith("COND_CAP_"):
            parts.append("전략별 누적 상한")
        elif item.startswith("ADV_CAP_"):
            parts.append("거래대금(ADV) 한도")
        elif item.startswith("GROUP_CAP_"):
            parts.append("그룹 누적 한도")
        else:
            parts.append(item)
    return " -> ".join(parts)


def _plain_cap_tag(tag: str) -> str:
    raw = str(tag or "").strip()
    if raw in _CAP_PLAIN:
        return _CAP_PLAIN[raw]
    if raw.startswith("COND_CAP_"):
        return f"{raw[len('COND_CAP_'):]} 전략 누적 한도"
    if raw.startswith("ADV_CAP_"):
        return f"{raw[len('ADV_CAP_'):]} 거래대금 한도"
    if raw.startswith("GROUP_CAP_"):
        return f"{raw[len('GROUP_CAP_'):]} 전략군 한도"
    return raw


def _size_step(candidate: BuyCandidate, title: str, amount: int, detail: str = "") -> None:
    """최종 매수 금액 산정 단계를 순서대로 남긴다."""
    steps = list(getattr(candidate, "sizing_steps", None) or [])
    try:
        amt = max(0, int(amount or 0))
    except (TypeError, ValueError):
        amt = 0
    steps.append({"title": str(title or "").strip(), "amount": amt, "detail": str(detail or "").strip()})
    candidate.sizing_steps = steps


def format_buy_amount_reason(candidate: BuyCandidate) -> list[str]:
    """종목별 최종 매수 금액이 정해진 과정을 쉬운 문장으로 돌려준다."""
    steps = list(getattr(candidate, "sizing_steps", None) or [])
    if not steps:
        return []
    lines = ["* 최종 매수 금액 선정"]
    prev = None
    for idx, step in enumerate(steps, 1):
        title = str(step.get("title") or "단계")
        detail = str(step.get("detail") or "")
        try:
            amt = int(step.get("amount") or 0)
        except (TypeError, ValueError):
            amt = 0
        change = ""
        if prev is not None and amt < prev:
            change = f" · {prev:,}원에서 축소"
        elif prev is not None and amt > prev:
            change = f" · {prev:,}원에서 확대"
        bit = f"  {idx}. {title} {amt:,}원{change}"
        if detail:
            bit += f" — {detail}"
        lines.append(bit)
        prev = amt
    order_amt = int(getattr(candidate, "amount", 0) or 0)
    qty = int(getattr(candidate, "qty", 0) or 0)
    unit = int(getattr(candidate, "unit", 0) or 0)
    if getattr(candidate, "ordered", False):
        lines.append(f"  최종 주문 {order_amt:,}원 ({qty:,}주 × {unit:,}원)")
    elif already_bought_today(candidate):
        lines.append("  오늘 매수는 이미 반영됨 — 이 금액으로 추가 주문하지 않음")
    return lines


def _note_cap(candidate: BuyCandidate, before_amt: int, after_amt: int, tag: str) -> None:
    """배정액이 줄면 구속 상한 태그를 실행 순서대로 이어 붙인다."""
    try:
        before = int(before_amt)
        after = int(after_amt)
    except (TypeError, ValueError):
        return
    if after >= before or not tag:
        return
    prev = str(getattr(candidate, "cap_reason", "") or "")
    candidate.cap_reason = f"{prev}>{tag}" if prev else tag


def _holding_value_krw(portfolio, code: str) -> int:
    """기존 보유 평가액. holding_value 가 있으면 재사용, 없으면 평가·수량×단가 폴백."""
    if portfolio is None:
        return 0
    getter = getattr(portfolio, "holding_value", None)
    if callable(getter):
        try:
            return max(0, int(getter(code) or 0))
        except Exception:
            pass
    try:
        pos = portfolio.position(code)
    except Exception:
        pos = None
    return position_notional_krw(pos)


def _pending_value_krw(placed: list[tuple[str, int]], code: str) -> int:
    total = 0
    for item_code, amount in placed or []:
        if str(item_code) == str(code):
            try:
                total += max(0, int(amount or 0))
            except (TypeError, ValueError):
                continue
    return total


def _group_codes(cands: list[BuyCandidate], strategy_key: str) -> set[str]:
    key = str(strategy_key or "default")
    return {str(c.code) for c in cands if str(getattr(c, "cond_strategy_key", "") or "") == key}


def _group_held_krw(portfolio, cands: list[BuyCandidate], strategy_key: str) -> int:
    return sum(_holding_value_krw(portfolio, code) for code in _group_codes(cands, strategy_key))


def _group_pending_krw(placed: list[tuple[str, int]], cands: list[BuyCandidate], strategy_key: str) -> int:
    codes = _group_codes(cands, strategy_key)
    total = 0
    for item_code, amount in placed or []:
        if str(item_code) in codes:
            try:
                total += max(0, int(amount or 0))
            except (TypeError, ValueError):
                continue
    return total


def _bind_condition_amount_caps(
    c: BuyCandidate,
    share: int,
    room: int,
    *,
    portfolio,
    placed: list[tuple[str, int]],
    cands: list[BuyCandidate],
    min_order: int,
    cond_cfg: dict,
) -> tuple[int, int, str]:
    """Step 1.5: COND_CAP → ADV_CAP → GROUP_CAP. returns (share, room, skip_reason)."""
    from trading.condition_strategy import (
        avg_value_to_krw,
        calc_remaining_cond_cap,
        check_group_exposure_cap,
        format_manwon,
        resolve_liquidity_cap_krw,
        resolve_min_order_override_krw,
    )

    share_i = int(share)
    room_i = int(room)
    if room_i < share_i and "ROOM_20PCT" not in str(c.cap_reason or ""):
        _note_cap(c, share_i, room_i, "ROOM_20PCT")
    working = min(share_i, room_i)
    held = _holding_value_krw(portfolio, c.code)
    pending = _pending_value_krw(placed, c.code)
    c.holding_krw = c.holding_krw or held
    override = resolve_min_order_override_krw(c.cond_strategy_key, cond_cfg)
    floor = int(override) if override is not None else int(min_order)
    unit = max(1, int(c.unit or 0) or 1)

    cond_room = calc_remaining_cond_cap(c.cond_max_amount_krw, held, pending)
    c.cond_room_krw = cond_room
    if cond_room is not None:
        if cond_room < floor or cond_room < unit:
            used = held + pending
            reason = (
                f"{c.cond_strategy_key} 전략 최대 금액 {format_manwon(c.cond_max_amount_krw)} 도달 "
                f"(보유+예정 {format_manwon(used)}, 잔여 {format_manwon(cond_room)})"
            )
            return working, room, reason
        if working > cond_room:
            _note_cap(c, working, cond_room, f"COND_CAP_{c.cond_strategy_key}")
            working = cond_room

    adv_krw = avg_value_to_krw(getattr(c, "avg_value", None))
    adv_cap = resolve_liquidity_cap_krw(adv_krw, c.cond_strategy_key, cond_cfg)
    c.cond_adv_cap_krw = adv_cap
    if adv_cap is not None and adv_cap < floor:
        return working, room, (
            f"최소주문금액 미달 (유동성 캡 {adv_cap:,}원 < {floor:,}원)"
        )
    if adv_cap is not None and working > adv_cap:
        _note_cap(c, working, adv_cap, f"ADV_CAP_{c.cond_strategy_key}")
        working = adv_cap

    group_held = _group_held_krw(portfolio, cands, c.cond_strategy_key)
    group_pending = _group_pending_krw(placed, cands, c.cond_strategy_key)
    group_after, group_hit = check_group_exposure_cap(
        c.cond_strategy_key, working, group_held, group_pending, cond_cfg
    )
    if group_hit:
        if group_after < floor or group_after < unit:
            reason = (
                f"{c.cond_strategy_key} 전략군 최대 금액 도달 "
                f"(전략군 보유+예정 {format_manwon(group_held + group_pending)}, "
                f"잔여 {format_manwon(group_after)})"
            )
            return working, room, reason
        _note_cap(c, working, group_after, f"GROUP_CAP_{c.cond_strategy_key}")
        working = group_after

    # share 를 줄여도 room 은 계좌 비중 여력 그대로 두고, 이후 min(share, room) 이 실효 상한이 된다.
    return working, room, ""


def _daily_buy_remaining(portfolio) -> tuple[int | None, float | None]:
    """일일 매수 한도 잔여(원)와 설정 %. 조회 실패·총자산 0 이면 (None, None)."""
    try:
        from datetime import datetime

        from trading.safety_guard import _load_state
        from utils.settings import get_safety_guard

        cfg = get_safety_guard() or {}
        pct = float(cfg.get("max_daily_buy_pct") or 0)
        assets = int(getattr(portfolio, "total_assets", 0) or 0)
        if pct <= 0 or assets <= 0:
            return None, (pct if pct > 0 else None)
        state = _load_state(datetime.now()) or {}
        spent = int(state.get("buy_amount", 0) or 0)
        cap = int(assets * pct / 100.0)
        return max(0, cap - spent), pct
    except Exception:
        return None, None


def evaluate_compound_soften(
    c: BuyCandidate, settings: dict | None = None
) -> tuple[bool, float, str]:
    """복합 완화 게이트.

    - 배정 배율은 사유를 곱하지 않고 가장 강한 배율 하나만 적용한다.
    - GEMINI_BORDER 등 orthogonal 태그는 플래그 개수·배율 하한에서 제외(배정 배율에는 포함).
    - SECTOR_CROWD 는 기본으로 플래그 개수에서 제외(배율만 반영).
    - NEAR_MISS_* / PREFLIGHT_DRIFT / ENTRY_SOFT 는 플래그 1개(ENTRY_SOFT)로 접음.
    Returns (allowed, combined_scale, code). code is "" when allowed,
    SOFTEN_OVERRIDE_HIGH_SCORE when high score overrides the flag limit,
    else COMPOUND_SOFTEN_LIMIT / MIN_COMBINED_SCALE.
    """
    cfg = settings or get_auto_buy_settings()
    try:
        max_flags = int(cfg.get("max_soften_flags", DEFAULT_MAX_SOFTEN_FLAGS))
    except (TypeError, ValueError):
        max_flags = DEFAULT_MAX_SOFTEN_FLAGS
    if max_flags < 0:
        max_flags = 999
    try:
        min_combined = float(cfg.get("min_combined_scale", DEFAULT_MIN_COMBINED_SCALE))
    except (TypeError, ValueError):
        min_combined = DEFAULT_MIN_COMBINED_SCALE
    min_combined = max(0.0, min(1.0, min_combined))
    try:
        hard_skip_below = float(cfg.get("soften_hard_skip_score_below", 72.0))
    except (TypeError, ValueError):
        hard_skip_below = 72.0

    orthogonal = _orthogonal_soften_flags(cfg)
    exclude = _soften_count_exclude_tags(cfg)
    _, counted = _bucket_soften_reasons(list(c.soften_reasons or []), orthogonal | exclude)
    soften_count = len(counted)
    factors = c.scale_factors or {}
    combined = _strongest_soften_scale(factors)
    # 하한 검사는 직교 태그를 뺀 가장 강한 배율만 본다.
    counted_floor = _strongest_soften_scale(factors, skip_tags=orthogonal)

    try:
        score = float(getattr(c, "score", 0.0) or 0.0)
    except (TypeError, ValueError):
        score = 0.0
    if counted_floor < min_combined:
        return False, combined, "MIN_COMBINED_SCALE"
    if soften_count > max_flags:
        if score >= hard_skip_below and combined >= min_combined:
            return True, combined, "SOFTEN_OVERRIDE_HIGH_SCORE"
        return False, combined, "COMPOUND_SOFTEN_LIMIT"
    return True, combined, ""


def market_closed_reason() -> str | None:
    from utils.krx_calendar import krx_holiday_name

    now = datetime.now()
    if now.weekday() >= 5:
        return "주말에는 auto buy 를 실행하지 않습니다."
    holiday = krx_holiday_name(now)
    if holiday:
        return f"휴장일({holiday})에는 자동 매수·자동 매도를 실행하지 않습니다."
    if not is_market_open():
        start, end = get_market_hours()
        return f"장 운영 시간(mkhr {start}~{end})이 아니라 매수를 거부합니다."
    return None


def available_deposit(host: str) -> int:
    """D+2 추정예수금(원) — auto buy 무인자·스케줄 최대 예산용."""
    return int(fetch_d2_deposit(host))


_MIN_BUY_BUDGET = 10_000


def fit_budget_to_deposit(
    host: str,
    budget: int,
    *,
    min_budget: int = _MIN_BUY_BUDGET,
) -> tuple[int, int]:
    """요청 예산을 D+2 예수금에 맞춘다. returns (effective_budget, deposit).

    분석·대기 중 예수금이 소폭 줄거나, 스케줄이 찍어 둔 전액 예산이
    최신 예수금보다 커져도 바로 취소하지 않고 예수금 한도로 하향한다.
    예수금이 min_budget 미만일 때만 AutoBuyError.
    """
    deposit = available_deposit(host)
    bud = max(0, int(budget))
    min_b = max(0, int(min_budget))
    if deposit >= bud:
        return bud, deposit
    if deposit < min_b:
        raise AutoBuyError(
            f"예수금 부족 — D+2 추정예수금 {deposit:,}원 < 최소 투자금액 {min_b:,}원. "
            "실행을 취소합니다."
        )
    print(
        f"[auto_buy] 예산 하향: 요청 {bud:,}원 → D+2 예수금 {deposit:,}원",
        flush=True,
    )
    return deposit, deposit


def check_deposit(host: str, budget: int) -> int:
    """D+2 추정예수금 조회. 예산이 더 커도 취소하지 않고 예수금만 반환한다.

    실제 집행 예산은 fit_budget_to_deposit / _buy_from_total 에서 맞춘다.
    예수금이 최소 투자금액 미만이면 AutoBuyError.
    """
    _fitted, deposit = fit_budget_to_deposit(host, budget)
    return deposit


def is_max_deposit_mode(
    budget: int,
    deposit: int,
    cfg: dict | None = None,
) -> bool:
    """예산이 예수금×threshold 이상이면 최대예수금 모드.

    auto / auto buy / 스케줄 budget=0 → 예수금 전액 배정 시 True.
    """
    from utils.settings import get_auto_buy_settings

    buy_cfg = {**get_auto_buy_settings(), **(cfg or {})}
    try:
        thr = float(buy_cfg.get("max_deposit_mode_threshold", 0.9))
    except (TypeError, ValueError):
        thr = 0.9
    thr = max(0.0, min(1.0, thr))
    bud = max(0, int(budget))
    dep = max(0, int(deposit))
    if bud <= 0 or dep <= 0:
        return False
    return bud >= int(dep * thr)


def max_deposit_first_tranche(target_budget: int, cfg: dict | None = None) -> tuple[int, float]:
    """최대예수금 모드 1차 집행액. returns (tranche, ratio).

    ratio 는 1/MAX_STEP ~ 1.0 으로 클램프. 기본 1/MAX_STEP = 타겟의 1/3.
    """
    from utils.settings import get_auto_buy_settings

    buy_cfg = {**get_auto_buy_settings(), **(cfg or {})}
    target = max(0, int(target_budget))
    default_ratio = 1.0 / MAX_STEP
    if target <= 0:
        return 0, default_ratio
    try:
        ratio = float(buy_cfg.get("max_deposit_first_tranche_ratio", default_ratio))
    except (TypeError, ValueError):
        ratio = default_ratio
    min_ratio = 1.0 / MAX_STEP
    ratio = max(min_ratio, min(1.0, ratio))
    tranche = int(target * ratio)
    if ratio >= 1.0 - 1e-12:
        tranche = target
    else:
        # 일반 1/MAX_STEP 미만으로 줄이지 않음
        tranche = max(tranche, tranche_amount(target, 0))
        tranche = min(tranche, target)
    return tranche, ratio


def _quote(host: str, code: str) -> tuple[int, int]:
    """(현재가, 상한가). 실패 시 (0, 0)."""
    info = fn_ka10001(host, code)
    if info.get("return_code") not in (0, "0", None):
        return 0, 0

    def to_int(raw) -> int:
        text = str(raw or "").replace(",", "").strip().lstrip("+-")
        return int(float(text)) if text else 0

    return to_int(info.get("cur_prc")), to_int(info.get("upl_pric"))


def _avg_value20(item: TotalItem) -> float:
    """20일 평균 거래대금(백만원, 장중 잠정치 제외)."""
    values = [d.value for d in item.data.investor if not d.provisional][:20]
    return sum(values) / len(values) if values else 0.0


def _candidate_avg_value(item: TotalItem) -> float:
    """매수 유동성 캡에 쓸 20일 평균 거래대금(백만원).

    수급 행 평균이 비거나 차트 유동성 평균보다 크게 작으면 차트 값을 쓴다.
    과소 거래대금은 단타 1% 캡을 만원 단위로 줄여 소액 매수를 만든다.
    """
    investor = _avg_value20(item)
    chart = 0.0
    liq = getattr(getattr(item, "chart", None), "liquidity", None)
    try:
        chart = float(getattr(liq, "avg_value_mil", 0) or 0)
    except (TypeError, ValueError):
        chart = 0.0
    if investor <= 0:
        return chart if chart > 0 else 0.0
    if chart > 0 and investor < chart * 0.2:
        return chart
    return investor


def _safe_metric_float(raw, default: float = 0.0) -> float:
    """차트 지표 float 변환 — pandas.NA / NaN 이 와도 Auto Buy 전체가 죽지 않게."""
    from utils.formatters import to_float

    return float(to_float(raw, default) or default)


def rank_candidates(items: list[TotalItem], markets: dict[str, MarketStatus] | None = None) -> list[BuyCandidate]:
    """총점 → 수급 점수 → 20일 평균 거래대금 내림차순으로 1순위부터 번호를 매긴다.

    recmtotal 규칙으로 observe/buy_block 강등된 종목(TAPE_NO_DATA·ZONE_NO_LIVE 등)은
    skip에 사유를 남겨 즉시 매수하지 않는다.
    """
    cands: list[BuyCandidate] = []
    for i in items:
        c = BuyCandidate(
            0, i.chart.code, i.chart.name, i.total, i.sd.total, _candidate_avg_value(i), int(i.chart.plan.get("stop") or 0),
            (markets or {}).get(i.chart.market), i.chart.sector_fit, i.chart.scale_in, i.news,
            panic=i.chart.panic_buy, uncapped=i.uncapped_total,
            plan=dict(i.chart.plan), target=int(i.chart.plan.get("target") or 0),
            atr_pct=_safe_metric_float(i.chart.metrics.get("atr_pct")),
            chart_score=i.chart.raw_total, stock_total=i.stock_total, market_adjust=i.chart.market_adjust,
            scores=score_columns(i.score_breakdown()),
            cond_seqs=list(getattr(i, "cond_seqs", None) or []),
            primary_cond_seq=str(getattr(i, "primary_cond_seq", "") or ""),
            strategy_key=str(getattr(i, "strategy_key", "") or "default"),
        )
        try:
            from trading.condition_strategy import resolve_strategy_profile

            profile = resolve_strategy_profile(c.cond_seqs)
            if not c.primary_cond_seq:
                c.primary_cond_seq = profile.primary_cond_seq
            if c.strategy_key in ("", "default") and profile.strategy_key:
                c.strategy_key = profile.strategy_key
            c.max_hold_bdays = profile.max_hold_bdays
            if c.cond_strategy_key in ("", "default") and profile.strategy_key:
                c.cond_strategy_key = profile.strategy_key
        except Exception:
            pass
        act = getattr(i, "log_action", "") or ""
        note = getattr(i, "log_note", "") or ""
        if act in ("observe", "buy_block"):
            c.skip = f"규칙 강등 — {note or act}"
        cands.append(c)
    cands.sort(key=lambda c: (c.score, c.sd_score, c.avg_value), reverse=True)
    for rank, c in enumerate(cands, 1):
        c.rank = rank
    return cands


def _panic_skip(kr_name: str, review: bool) -> str:
    if review:
        return f"시황 악화({kr_name} Panic) → 일반 매수 중단 · 패닉 추매 검토로 대체"
    return f"시황 악화({kr_name} Panic)로 매수 차단"


def passes_min_score(item: TotalItem, min_score: int, panic_mode: str) -> bool:
    """총점 ≥ min_score. Panic 시장 종목은 (block 모드가 아니면) Panic 50점 상한 전 총점으로 본다."""
    if item.total >= min_score:
        return True
    return panic_mode != "block" and item.chart.market_panic and item.uncapped_total >= min_score


def review_panic_holdings(host: str, result: AutoBuyResult, progress: Callable[[str], None] | None = None) -> None:
    """보유 종목 패닉 추매만 판정 (잔고는 portfolio_manager 캐시 경유)."""
    try:
        portfolio = get_portfolio(host)
    except Exception as exc:
        print(f"[auto buy] 패닉 추매 검토용 잔고 조회 실패: {exc}", flush=True)
        return
    result.portfolio = portfolio
    result.panic_items = review_holdings(host, portfolio, result.markets, progress)


def collect_panic(result: AutoBuyResult) -> None:
    """Panic 시장 후보의 패닉 추매 판정을 모은다 (판정이 없으면 판정 불가 → 금지)."""
    for c in result.ranked:
        m = c.market
        if m is None or not m.panic:
            continue
        buy = c.panic or PanicBuy("panic_block", "패닉 추매 판정 없음 → 판정 불가")
        result.panic_items.append(PanicItem(c.code, c.name, m, buy, c.uncapped or c.score))


def prepare_panic_pending(result: AutoBuyResult, limit_ticks: int, source: str) -> None:
    """approve 모드만 승인 대기 주문을 만든다 (review·block 은 어떤 경우에도 None)."""
    from utils.market_hours import is_trading_session

    if result.panic_mode != "approve" or not is_trading_session():
        return
    orders = orders_from(result.panic_items)
    remaining = result.budget - result.spent
    if orders and remaining > 0:
        result.panic_pending = PanicPending(orders, remaining, limit_ticks, source)


def apply_filters(cands: list[BuyCandidate], portfolio: Portfolio) -> None:
    """현재가 조회 없이 판단 가능한 매수 불가 사유를 skip 에 기록. 보유 종목은 추매 판정을 통과해야 한다."""
    pending = auto_stop.registered_codes() - set(portfolio.positions)
    states = fractional.snapshot()
    review_panic = get_auto_buy_settings()["panic_mode"] != "block"
    for c in cands:
        m = c.market
        pos = portfolio.position(c.code)
        held = pos is not None and int(getattr(pos, "qty", 0) or 0) > 0
        scale = c.scale_in
        st = states.get(c.code)
        pos_krw = position_notional_krw(pos) if held else 0
        c.holding_krw = pos_krw
        pending_buy = bool(st and st.has_pending(SIDE_BUY))
        # 전량 매도 뒤 남은 분할 단계·당일 매수 기록은 신규 1차로 본다.
        closed_out = (not held) and (not pending_buy) and c.code not in pending
        if closed_out:
            c.step = 0
            c.target_budget = 0
            c.maxed = False
            c.buy_step_cap = buy_cap_for_holding(0)
        else:
            c.buy_step_cap = buy_cap_for_holding(pos_krw)
            if st:
                c.step = st.buy_step
                c.target_budget = st.target_budget
                c.maxed = is_buy_maxed(st.buy_step, position_krw=pos_krw)
            else:
                c.maxed = False
        cap = c.buy_step_cap
        c.skip = (
            (
                f"분할 매수 한도 초과({c.step}/{cap} 완료"
                + (
                    f" · 평가 {pos_krw:,}원>{SMALL_HOLDING_KRW // 10_000}만원"
                    if c.step >= MAX_STEP and pos_krw > SMALL_HOLDING_KRW
                    else ""
                )
                + ")"
                if c.maxed
                else ""
            )
            or (
                "분할 주문 체결 대기 중 (체결 확인 후 다음 회차 진행)"
                if st and (pending_buy or (held and st.pending))
                else ""
            )
            or (
                split_buy_skip_reason(c.code, st, held=True, score=c.score)
                if held
                else ""
            )
            or (_panic_skip(m.kr_name, review_panic) if m is not None and m.panic else "")
            or trade_block_reason(c.code)
            or buy_block_reason(c.code)
            or ("이미 매수 주문 접수됨 (체결 대기 중)" if c.code in pending else "")
            or ("보유 종목이나 추매 판정 불가 (잔고 조회 실패)" if held and (scale is None or not scale.held) else "")
            or (scale.reason if held and scale is not None and not scale.can_buy else "")
            or ("손절가 산출 불가 (매매 계획 없음)" if c.stop <= 0 else "")
        )
        if held and pos is not None:
            c.held_qty, c.held_avg = pos.qty, pos.avg_price



def scale_in_stop(c: BuyCandidate) -> tuple[int, int]:
    """추매 후 (예상 평단, 손절가). 손절가 = max(지지선 손절가, 새 평단 × (1 − 7%)), 현재가 이상이면 지지선 손절가."""
    total_qty = c.held_qty + c.qty
    new_avg = (c.held_qty * c.held_avg + c.qty * c.unit) // total_qty
    floor_stop = align_krx_price(new_avg * (100 - SCALE_STOP_PCT) // 100)
    stop = max(c.stop, floor_stop)
    return new_avg, stop if stop < c.price else c.stop


def _send_buy(host: str, c: BuyCandidate, strategy: str = STRATEGY_TAG) -> None:
    from trading.trade_log import register_order
    from utils.trade_strategy import strategy_scope

    follow = False
    qty_before = 0
    oso_before: frozenset[str] = frozenset()
    try:
        from utils.settings import get_auto_buy_settings, get_buy_time_settings

        cfg = get_auto_buy_settings()
        sec, mode = get_buy_time_settings()
        follow = (
            bool(cfg.get("limit_followup", True))
            and mode != "off"
            and sec > 0
            and int(c.order_price or 0) > 0
        )
        if follow:
            from trading.buy_followup import snapshot_before_buy

            qty_before, oso_before = snapshot_before_buy(host, c.code)
    except Exception as exc:
        print(f"[auto buy] follow-up 준비 생략: {exc}", flush=True)
        follow = False

    kind = f"추매 (기존 {c.held_qty:,}주)" if c.adding else ("분할 추가 진입" if c.step else "신규 진입")
    register_order(
        c.code, "buy", strategy=strategy, qty=c.qty, stk_nm=c.name,
        reason=f"종합 {c.score}점 · {kind} · 손절 {c.stop:,}원 ({_score_formula(c)})",
        scores=c.scores,
    )
    try:
        with strategy_scope(strategy):
            result = guarded_buy(host, c.code, c.qty, c.order_price or None, source=strategy, name=c.name)
    except Exception as exc:
        from trading.trade_log import forget_expected_order

        forget_expected_order(c.code, "buy", c.qty)
        c.error = f"주문 오류: {exc}"
        return
    if result.get("return_code") not in (0, "0", None):
        from trading.trade_log import forget_expected_order

        forget_expected_order(c.code, "buy", c.qty)
        c.error = f"주문 실패: {result.get('return_msg', '알 수 없는 오류')}"
        return
    c.ord_no = str(result.get("ord_no") or "-")
    record_entry(c.code, new_entry=not c.adding and int(c.step or 0) <= 0)
    try:
        from datetime import date as _date

        from trading.condition_strategy import resolve_strategy_profile, save_position_strategy_meta

        profile = resolve_strategy_profile(list(c.cond_seqs or []))
        save_position_strategy_meta(
            c.code,
            {
                "primary_cond_seq": profile.primary_cond_seq or c.primary_cond_seq,
                "primary_cond_name": profile.primary_cond_name,
                "matched_cond_seqs": list(profile.matched_cond_seqs or c.cond_seqs or []),
                "strategy_key": profile.strategy_key or c.strategy_key or "default",
                "bought_date": _date.today().isoformat(),
                "max_hold_bdays": profile.max_hold_bdays,
                "max_hold_cdays": profile.max_hold_cdays,
                "overnight_force_exit": False,
            },
            new_entry=not c.adding,
        )
    except Exception as exc:
        print(f"[auto buy] 전략 메타 저장 생략: {exc}", flush=True)
    if follow and c.ord_no not in ("", "-"):
        try:
            from trading.buy_followup import BuyFollowupJob, schedule_buy_followup

            schedule_buy_followup(
                BuyFollowupJob(
                    host=host,
                    stk_cd=c.code,
                    stk_nm=c.name or c.code,
                    ord_no=c.ord_no,
                    ord_qty=c.qty,
                    ord_uv=c.order_price or None,
                    qty_before=qty_before,
                    oso_keys_before=oso_before,
                    strategy=strategy,
                    orig_order_price=int(c.order_price or 0),
                    signal_ts=time.time(),
                    target_price=int(c.target or 0),
                    stop_price=int(c.stop or 0),
                    entry_score=float(c.score or 0),
                    plan_ref_price=int(c.price or c.order_price or 0),
                )
            )
        except Exception as exc:
            print(f"[auto buy] follow-up 등록 실패: {exc}", flush=True)
    fractional.register_buy(
        c.code, c.name, c.ord_no, c.qty, to_step=c.next_step, target_budget=c.target_budget, held_before=c.held_qty
    )
    exit_kw = {"plan_target": c.target, "atr_pct": c.atr_pct or None, "source": strategy}
    if not c.adding:
        entry = auto_stop.register_stop(c.code, c.name, c.qty, c.stop, c.unit, c.ord_no, **exit_kw)
        c.stop, c.tp1, c.tp2 = entry.stop_price, entry.tp1, entry.tp2
        return
    c.new_avg, c.new_stop = scale_in_stop(c)
    watched = c.code in auto_stop.registered_codes()
    stop_qty = c.qty if watched else c.held_qty + c.qty  # 감시 중이면 기존 수량에 합산, 아니면 보유 전체를 새로 감시
    entry = auto_stop.register_stop(
        c.code, c.name, stop_qty, c.new_stop, c.new_avg, c.ord_no, merge_scale_in=watched, **exit_kw
    )
    c.new_stop, c.tp1, c.tp2 = entry.stop_price, entry.tp1, entry.tp2


async def cascade_orders(
    host: str,
    cands: list[BuyCandidate],
    budget: int,
    limit_ticks: int,
    portfolio: Portfolio,
    strategy: str = STRATEGY_TAG,
    *,
    deposit: int | None = None,
) -> None:
    """순위대로 분할 회차 집행액만큼 매수, 접수되면 잔액 차감 후 다음 순위로.
    종목 배정액 = min(타겟 예산의 1/MAX_STEP, 잔액 × 시황·섹터 비율, Max Weight 까지 남은 금액)
    — 최대예수금 모드도 기본은 타겟의 1/MAX_STEP 만 집행하고, 다음 회차는 다음 거래일.
    — 1주도 못 사면 다음 순위로 넘긴다. 복합감액 스킵 예산은 rem 에 남겨 고확신 후보로 재배분."""
    from trading.portfolio_risk import risk_manager

    buy_cfg = get_auto_buy_settings()
    rem = budget
    dep = int(deposit) if deposit is not None else int(getattr(portfolio, "deposit", 0) or 0)
    max_dep = is_max_deposit_mode(budget, dep, buy_cfg)
    max_hold = get_max_holdings()
    free = None
    if max_hold > 0:
        free = max(0, max_hold - len(set(portfolio.positions) | auto_stop.registered_codes()))
    risk = risk_manager()
    markets = get_market_status(host)
    reclamp = bool(buy_cfg.get("target_budget_reclamp", True))
    place_above = int(buy_cfg.get("auto_place_above", 65))
    try:
        min_order = max(0, int(buy_cfg.get("min_order_amount_krw", 100000)))
    except (TypeError, ValueError):
        min_order = 100000
    reallocate = bool(buy_cfg.get("cascade_reallocate_unused", True))
    try:
        min_combined = float(buy_cfg.get("min_combined_scale", DEFAULT_MIN_COMBINED_SCALE))
    except (TypeError, ValueError):
        min_combined = DEFAULT_MIN_COMBINED_SCALE
    daily_left, _daily_pct = _daily_buy_remaining(portfolio)
    placed: list[tuple[str, int]] = []  # 이번 실행에서 접수했지만 잔고에 아직 없는 주문 (섹터·주식 비중 누적용)
    sent = 0
    try:
        from trading.condition_strategy import (
            load_condition_names_file,
            load_condition_strategy_cfg,
            resolve_amount_cap_krw,
            resolve_first_tranche_ratio,
            resolve_min_order_override_krw,
        )
        from utils.settings import get_condition_strategy_settings

        cond_cfg = load_condition_strategy_cfg(get_condition_strategy_settings())
        names_map = load_condition_names_file()
    except Exception:
        cond_cfg = {}
        names_map = {}
        resolve_amount_cap_krw = None  # type: ignore[assignment]
        resolve_first_tranche_ratio = None  # type: ignore[assignment]
        resolve_min_order_override_krw = None  # type: ignore[assignment]
    if resolve_amount_cap_krw is not None:
        for cand in cands:
            try:
                cap_krw, strategy_key, _tag = resolve_amount_cap_krw(
                    list(getattr(cand, "cond_seqs", None) or []),
                    names_map=names_map,
                    cfg=cond_cfg,
                )
            except Exception:
                cap_krw, strategy_key = None, "default"
            cand.cond_strategy_key = strategy_key or "default"
            cand.cond_max_amount_krw = cap_krw
    for c in cands:
        if c.skip:
            continue
        if not c.adding and free is not None and sum(x.ordered and not x.adding for x in cands) >= free:
            c.skip = f"보유 종목 상한({max_hold}종) 도달"
            continue
        price, upper = await asyncio.to_thread(_quote, host, c.code)
        if price <= 0:
            c.skip = "현재가 조회 실패"
            continue
        c.price = price
        if price <= c.stop:
            c.skip = f"현재가 {price:,}원 ≤ 손절가 {c.stop:,}원"
            continue
        c.order_price = min(price_plus_ticks(price, limit_ticks), upper or 10**12) if limit_ticks > 0 else 0
        share = rem * c.budget_pct // 100
        room = portfolio.room(c.code)
        c.requested_alloc = int(share)
        c.cap_reason = ""
        c.daily_cap_trimmed = False
        c.sizing_steps = []
        pos = portfolio.position(c.code)
        bought = int(getattr(pos, "purchase", 0) or 0) if pos is not None else 0
        _size_step(
            c,
            "요청액",
            int(share),
            f"남은 예산 {rem:,}원 × 시황·섹터 비율 {c.budget_pct}%",
        )
        room_detail = (
            f"전체 자산 {int(getattr(portfolio, 'total_assets', 0) or 0):,}원 × 20%"
            f" = {int(getattr(portfolio, 'weight_cap', 0) or 0):,}원"
            f"에서 이 종목 매입 {bought:,}원을 뺀 금액"
        )
        if room < share:
            room_detail += ". 요청액이 이 여력보다 커서 이후 상한으로 씀"
        else:
            room_detail += ". 요청액이 여력 안이라 이 단계에서는 줄이지 않음"
        _size_step(c, "계좌 20% 여력", min(int(share), int(room)), room_detail)
        if room < share:
            _note_cap(c, share, room, "ROOM_20PCT")
        # 고확신·무감액 후보: rem 잔여를 share 에 재배분 (리스크·여력 상한 내)
        unique_pre = list(dict.fromkeys(c.soften_reasons or []))
        if (
            reallocate
            and not unique_pre
            and int(c.score) >= place_above
            and rem > share
        ):
            boost_share = rem  # rem 전액까지 허용 — 이후 risk/room/1R 이 상한
            if boost_share > share:
                note = f"고확신재배분 {share:,}→{boost_share:,}원"
                c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
                share = boost_share
                _size_step(c, "고확신 재배분", int(share), f"남은 예산 {rem:,}원까지 요청액을 올림")
        # Step 1.5: 조건식 누적 상한 · 유동성 캡 · 전략군 총노출 (strict_min, 기존 ROOM 과 함께 min)
        share_before_cond = int(share)
        share, room, cond_skip = _bind_condition_amount_caps(
            c,
            share,
            room,
            portfolio=portfolio,
            placed=placed,
            cands=cands,
            min_order=min_order,
            cond_cfg=cond_cfg,
        )
        if int(share) < share_before_cond:
            _size_step(
                c,
                "전략·유동성 상한",
                int(share),
                "조건식 전략 누적 한도·거래대금 한도·전략군 한도 중 더 작은 금액",
            )
        if cond_skip:
            c.skip = cond_skip
            c.qty = 0
            _size_step(c, "주문 전 중단", int(share), cond_skip)
            continue
        fresh_cap = min(share, room)
        if c.step == 0 or c.target_budget <= 0:
            c.target_budget = fresh_cap
            if max_dep and c.step == 0:
                # 최대예수금 모드가 전략별 1차 비율보다 우선 — 기본은 타겟의 1/3
                tranche, md_ratio = max_deposit_first_tranche(c.target_budget, buy_cfg)
                c.max_deposit_full = md_ratio >= 1.0 - 1e-12
                if c.max_deposit_full:
                    c.buy_to_step = MAX_STEP
                note = (
                    f"최대예수금1차 {'전액' if c.max_deposit_full else f'{md_ratio:.0%}'}"
                    f" {tranche:,}원"
                )
                c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
            else:
                strat_ratio = (
                    resolve_first_tranche_ratio(c.cond_strategy_key, cond_cfg)
                    if resolve_first_tranche_ratio is not None
                    else None
                )
                if strat_ratio is not None:
                    tranche = (
                        int(c.target_budget)
                        if strat_ratio >= 1.0 - 1e-12
                        else int(c.target_budget * strat_ratio)
                    )
                    if strat_ratio >= 1.0 - 1e-12:
                        c.buy_to_step = MAX_STEP
                    note = f"전략1차 {c.cond_strategy_key} {strat_ratio:.0%} {tranche:,}원"
                    c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
                    default_tranche = tranche_amount(c.target_budget, 0)
                    if tranche < default_tranche:
                        _note_cap(c, default_tranche, tranche, "TRANCHE_1_3")
                    elif tranche < share:
                        _note_cap(c, share, tranche, "TRANCHE_1_3")
                else:
                    tranche = tranche_amount(c.target_budget, 0)
                    if tranche < share:
                        _note_cap(c, share, tranche, "TRANCHE_1_3")
        elif c.step >= MAX_STEP:
            # 소액 보유 연장 회차(4~7): 기본 3분할 1회분 금액으로 추가 매수
            unit = (
                tranche_amount(c.target_budget, MAX_STEP - 1)
                if c.target_budget > 0
                else max(0, fresh_cap // MAX_STEP)
            )
            tranche = min(unit, fresh_cap) if unit > 0 else fresh_cap
            note = (
                f"소액연장 {c.step + 1}/{c.buy_step_cap or EXTENDED_BUY_MAX_STEP}회 "
                f"(평가 {c.holding_krw:,}원≤{SMALL_HOLDING_KRW // 10_000}만원)"
            )
            c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
        elif reclamp:
            new_target, tranche, prev = clamp_followup_target(c.target_budget, c.step, fresh_cap)
            if new_target < prev:
                c.target_budget_prev = prev
                c.target_budget = new_target
                fractional.set_target_budget(c.code, new_target, down_only=True)
                note = f"타겟 재클램프 {prev:,}→{new_target:,}원"
                c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
            else:
                c.target_budget = new_target
            if tranche <= 0 and new_target < prev:
                c.skip = (
                    f"타겟 재클램프 후 추가 여력 없음 "
                    f"(타겟 {new_target:,}원 · 기집행 약 {prev * c.step // MAX_STEP:,}원)"
                )
                continue
            # 전략 1차 비율이 1/3 과 다르면 이후 회차는 실보유 대비 잔여 타겟을 넘지 않게 맞춘다
            if (
                resolve_first_tranche_ratio is not None
                and resolve_first_tranche_ratio(c.cond_strategy_key, cond_cfg) is not None
            ):
                held_now = int(c.holding_krw or 0) or _holding_value_krw(portfolio, c.code)
                remain_tgt = max(0, int(c.target_budget) - held_now)
                if tranche > remain_tgt:
                    tranche = remain_tgt
        else:
            tranche = tranche_amount(c.target_budget, c.step)
        alloc = min(tranche, share, room)
        if c.cond_room_krw is not None:
            alloc = min(alloc, int(c.cond_room_krw))
        if c.cond_adv_cap_krw is not None:
            alloc = min(alloc, int(c.cond_adv_cap_krw))
        tranche_detail = (
            f"타겟 {int(c.target_budget):,}원 중 이번 {c.next_step}차 금액 {int(tranche):,}원. "
            f"요청액 {int(share):,}원·20% 여력 {int(room):,}원·회차 금액 중 가장 작은 값"
        )
        _size_step(c, "이번 회차 배정", int(alloc), tranche_detail)
        c.capped = room < min(tranche, share)
        decision = risk.evaluate_buy(portfolio, c.code, alloc, markets=markets, pending=placed, name=c.name)
        if decision.rejected:
            c.skip = decision.message
            _size_step(c, "포트폴리오 리스크", 0, decision.message)
            continue
        risk_note = decision.message if decision.allowed < alloc else ""
        if "SECTOR_COUNT_BYPASS_LOW_PCT" in (decision.message or ""):
            bypass = "SECTOR_COUNT_BYPASS_LOW_PCT"
            c.note = f"{c.note} · {bypass}".strip(" ·") if c.note else bypass
        _note_cap(c, alloc, decision.allowed, "PORTFOLIO_RISK")
        if decision.allowed < alloc:
            _size_step(
                c,
                "포트폴리오 리스크",
                int(decision.allowed),
                risk_note or "섹터·주식 비중 여력에 맞춰 배정액을 줄임",
            )
        alloc = decision.allowed
        # 1R 리스크 상한 포지션 사이징 (gemini·warmup 전)
        from trading.exit_policy import calc_risk_capped_alloc, resolve_entry_stop_pct

        stop_pct_val = resolve_entry_stop_pct(
            price=price,
            stop=int(c.stop or 0),
            atr_pct_val=_safe_metric_float(c.atr_pct) or None,
        )
        c.risk_stop_pct = stop_pct_val
        c.risk_alloc_before = alloc
        capped_alloc, risk_note_1r = calc_risk_capped_alloc(alloc, budget, stop_pct_val)
        c.risk_alloc_after = capped_alloc
        if risk_note_1r and capped_alloc < alloc:
            c.note = f"{c.note} · {risk_note_1r}".strip(" ·") if c.note else risk_note_1r
            _note_cap(c, alloc, capped_alloc, "1R_CAP")
            _size_step(
                c,
                "1회 손절 한도",
                int(capped_alloc),
                risk_note_1r or f"손절폭 {abs(float(stop_pct_val or 0)):g}% 기준으로 한 번에 잃을 금액을 제한",
            )
            alloc = capped_alloc
        # gemini_scale 은 scale_factors 에 이미 기록된 경우 combined_scale 로만 적용 (이중 감액 방지)
        pre_recorded = set(c.scale_factors or {})
        gemini_already = bool(pre_recorded & {"GEMINI_BORDER", "STALE_SIGNAL", "SECTOR_CROWD"})
        if c.gemini_scale < 1.0 and not gemini_already:
            scaled = max(0, int(alloc * c.gemini_scale))
            if scaled < alloc:
                note = f"AI CAUTION 배정 {alloc:,}→{scaled:,}원"
                c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
                _size_step(c, "AI 주의 감액", int(scaled), f"배율 {c.gemini_scale:g}")
                alloc = scaled
        warmup = get_warmup_scale()
        if warmup < 1.0:
            scaled = max(0, int(alloc * warmup))
            if scaled < alloc:
                note = f"연패워밍업×{warmup:g} {alloc:,}→{scaled:,}원"
                c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
                _note_cap(c, alloc, scaled, "WARMUP_SCALE")
                _size_step(c, "연패 워밍업", int(scaled), f"연속 손실 뒤 배율 {warmup:g}")
                alloc = scaled
        from utils.trade_costs import max_affordable_qty

        # 가드 검사용 임시 수량 (복합감액 배율 적용 전)
        guard_qty = max_affordable_qty(alloc, c.unit)
        if guard_qty < 1:
            c.qty = 0
            if room < c.unit:
                c.weight_locked = True
                c.skip = f"이미 계좌 최대 한도 {MAX_WEIGHT_PCT}% 도달로 인한 비중 초과 방지 (여력 {room:,}원)"
            elif risk_note:
                c.skip = f"{risk_note} → 축소 배정 {alloc:,}원 < 1주 {c.unit:,}원"
            else:
                c.skip = (
                    f"잔액 부족: 1주 {c.unit:,}원 > 배정 {alloc:,}원 "
                    f"({c.next_step}차 = 타겟 예산 {c.target_budget:,}원의 1/{MAX_STEP})"
                )
            continue
        c.qty = guard_qty
        c.guard = await asyncio.to_thread(
            check_entry, host, c.code, price, c.qty,
            source=SOURCE_AUTO, name=c.name, strategy=c.strategy, plan=c.plan or None, upper=upper, portfolio=portfolio,
            new_entry=not c.adding,
        )
        if c.guard.verdict == "block":
            c.skip = f"진입 필터 차단 — {c.guard.brief}"
            if c.guard.rr_report is not None:
                from trading.entry_guard import format_rr_detail

                c.note = format_rr_detail(c.guard.rr_report)
            c.qty = 0
            continue
        # A8: 유동성·RR 등 soft_passes → ENTRY_SOFT 1회 감액 (항목마다 곱하지 않음)
        if c.guard.soft_passes:
            from utils.settings import get_entry_guard

            from trading.entry_guard import recover_bull_soft_scale

            eg_now = get_entry_guard()
            soft_cfg = {**buy_cfg, **eg_now}
            labels = "·".join(x.label for x in c.guard.soft_passes)
            details = [_soft_detail_tag(sp) for sp in c.guard.soft_passes]
            soft_scale = _resolve_entry_soft_scale(details, cfg=soft_cfg)
            regime = str(getattr(c.market, "state", "") or "")
            soft_scale = recover_bull_soft_scale(
                soft_scale, regime=regime, score=c.score, cfg=eg_now
            )
            soft_scale = max(0.1, min(1.0, soft_scale))
            _record_entry_soft(c, soft_scale, details)
            _append_soften_detail(c, _entry_soft_grade(c.soften_details, cfg=soft_cfg))
            note = f"근접완화 {labels} 배정×{soft_scale:g}({soften_reason_label(ENTRY_SOFT_TAG)})"
            c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
            c.gemini_scale = min(c.gemini_scale, soft_scale)
        # A10: 주문 직전 preflight — 드리프트·microstructure 재검증
        from trading.entry_guard import check_preflight
        from utils.settings import get_entry_guard as _get_eg

        eg_cfg = _get_eg()
        if bool(eg_cfg.get("preflight_enabled", True)):
            fresh_px, fresh_up = await asyncio.to_thread(_quote, host, c.code)
            pf = await asyncio.to_thread(
                check_preflight,
                host,
                c.code,
                price,
                c.qty,
                name=c.name,
                upper=fresh_up or upper,
                fresh_price=fresh_px,
                fresh_upper=fresh_up or upper,
            )
            if pf.verdict == "block":
                c.skip = f"preflight 차단 — {pf.brief}"
                c.qty = 0
                continue
            if pf.soft_passes:
                labels = "·".join(x.label for x in pf.soft_passes)
                details = [_soft_detail_tag(sp) for sp in pf.soft_passes]
                if "PREFLIGHT_DRIFT" not in details:
                    details.append("PREFLIGHT_DRIFT")
                drift_pct = None
                if price > 0 and fresh_px > 0:
                    drift_pct = abs(fresh_px - price) / price * 100.0
                soft_cfg = {**buy_cfg, **eg_cfg}
                merged = _entry_soft_detail_tags(list(c.soften_details) + details)
                pf_scale = _resolve_entry_soft_scale(
                    merged,
                    drift_pct=drift_pct,
                    preflight_max_drift_pct=_cfg_float(eg_cfg, "preflight_max_drift_pct", 1.0),
                    cfg=soft_cfg,
                )
                pf_scale = max(0.1, min(1.0, pf_scale))
                # ENTRY_SOFT 에 합류 — 별도 PREFLIGHT 배율 곱 없음. 더 강한 배율만 유지
                _record_entry_soft(c, pf_scale, details)
                _append_soften_detail(
                    c,
                    _entry_soft_grade(
                        c.soften_details,
                        drift_pct=drift_pct,
                        preflight_max_drift_pct=_cfg_float(eg_cfg, "preflight_max_drift_pct", 1.0),
                        cfg=soft_cfg,
                    ),
                )
                note = f"주문직전 근접 {labels} ×{pf_scale:g}({soften_reason_label(ENTRY_SOFT_TAG)})"
                c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
            if fresh_px > 0:
                c.price = fresh_px
                c.order_price = (
                    min(price_plus_ticks(fresh_px, limit_ticks), fresh_up or upper or 10**12)
                    if limit_ticks > 0
                    else 0
                )
        # 복합감액 게이트 — 스킵 시 rem 유지
        allowed, combined_scale, soft_code = evaluate_compound_soften(c, buy_cfg)
        if not allowed:
            labels = _format_soften_labels(c)
            if soft_code == "COMPOUND_SOFTEN_LIMIT":
                c.skip = f"복합감액 초과 ({', '.join(labels)})"
            else:
                c.skip = f"누적비중 미달 ({combined_scale:.2f} < {min_combined:.2f})"
            c.qty = 0
            if bool(buy_cfg.get("skip_outcome_log_enabled", True)):
                regime = ""
                try:
                    regime = str(getattr(c.market, "state", "") or "")
                except Exception:
                    regime = ""
                record_buy_skip_event(
                    code=c.code,
                    score=float(c.score or 0),
                    ref_price=float(c.price or 0),
                    reason_code=soft_code,
                    soften_reasons=list(c.soften_reasons or []),
                    combined_scale=combined_scale,
                    regime=regime,
                )
            continue
        if soft_code == "SOFTEN_OVERRIDE_HIGH_SCORE":
            note = "SOFTEN_OVERRIDE_HIGH_SCORE"
            c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
        # combined_scale 일괄 적용 (이미 gemini_scale 을 따로 곱하지 않은 경우)
        if combined_scale < 1.0 and (gemini_already or c.scale_factors):
            scaled = max(0, int(alloc * combined_scale))
            if scaled < alloc:
                note = f"복합감액×{combined_scale:g} {alloc:,}→{scaled:,}원"
                c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
                _note_cap(c, alloc, scaled, "COMBINED_SCALE")
                labels = "·".join(
                    soften_reason_label(tag) for tag in dict.fromkeys(c.soften_reasons or [])
                ) or "감액 사유"
                _size_step(
                    c,
                    "복합감액",
                    int(scaled),
                    f"{labels} 중 가장 강한 배율 {combined_scale:g}",
                )
                alloc = scaled
        if c.step == 0 and int(c.held_qty or 0) <= 0:
            try:
                from trading.us_open_bias import headwind_size_mult

                hw = headwind_size_mult(host, c.code)
            except Exception as exc:
                print(f"[auto buy] 미국 섹터 비중 확인 생략 {c.code}: {exc}", flush=True)
                hw = 1.0
            if hw < 1.0:
                scaled = max(0, int(alloc * hw))
                if scaled < alloc:
                    note = f"미국섹터약세×{hw:g} {alloc:,}→{scaled:,}원"
                    c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
                    _note_cap(c, alloc, scaled, "US_SECTOR_HEADWIND")
                    _size_step(c, "미국 섹터 약세", int(scaled), f"시초 신규 매수 비중 {hw:g}배")
                    alloc = scaled
        strat_min = min_order
        if resolve_min_order_override_krw is not None:
            override_min = resolve_min_order_override_krw(c.cond_strategy_key, cond_cfg)
            if override_min is not None:
                strat_min = int(override_min)
        if daily_left is not None and int(daily_left) < max(strat_min, 1):
            c.skip = f"최소주문금액 미달 (일일 한도 잔여 {int(daily_left):,}원 < {strat_min:,}원)"
            c.qty = 0
            continue
        if daily_left is not None and alloc > daily_left:
            trimmed = max(0, int(daily_left))
            _note_cap(c, alloc, trimmed, "DAILY_BUY_CAP")
            c.daily_cap_trimmed = True
            note = f"일일한도잔여 {alloc:,}→{trimmed:,}원"
            c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
            _size_step(c, "일일 매수 한도", int(trimmed), f"오늘 남은 매수 한도 {int(daily_left):,}원")
            alloc = trimmed
        c.qty = max_affordable_qty(alloc, c.unit)
        notional = int(c.qty) * int(c.unit or 0)
        _size_step(
            c,
            "주문 가능 금액",
            int(notional),
            f"배정 {int(alloc):,}원으로 {int(c.qty):,}주 × {int(c.unit or 0):,}원",
        )
        # 1주 이상 살 수 있어도 배정·주문금액이 최소주문 미만이면 소액 체결을 막는다.
        if strat_min > 0 and (alloc < strat_min or (c.qty >= 1 and notional < strat_min)):
            c.skip = (
                f"최소주문금액 미달 (배정 {alloc:,}원 · 주문 {notional:,}원 < {strat_min:,}원)"
            )
            c.qty = 0
            continue
        if c.qty < 1:
            c.qty = 0
            if room < c.unit:
                c.weight_locked = True
                c.skip = f"이미 계좌 최대 한도 {MAX_WEIGHT_PCT}% 도달로 인한 비중 초과 방지 (여력 {room:,}원)"
            elif risk_note:
                c.skip = f"{risk_note} → 축소 배정 {alloc:,}원 < 1주 {c.unit:,}원"
            else:
                c.skip = (
                    f"잔액 부족: 1주 {c.unit:,}원 > 배정 {alloc:,}원 "
                    f"({c.next_step}차 = 타겟 예산 {c.target_budget:,}원의 1/{MAX_STEP})"
                )
            continue
        if share < rem and "고확신재배분" not in (c.note or ""):
            c.note = c.cut_note()
        if risk_note:
            c.note = f"{c.note} · {risk_note}" if c.note else risk_note
        try:
            from datetime import datetime as _dt

            from trading.condition_strategy import is_entry_allowed_now, resolve_strategy_profile

            profile = resolve_strategy_profile(list(c.cond_seqs or []))
            allowed, why = is_entry_allowed_now(profile, _dt.now().strftime("%H:%M"))
            if not allowed:
                c.skip = why or "조건식 진입 마감"
                c.qty = 0
                record_buy_skip_event(
                    code=c.code,
                    score=float(c.score or 0),
                    ref_price=float(c.price or 0),
                    reason_code="CONDITION_ENTRY_CUTOFF",
                )
                continue
        except Exception as exc:
            print(f"[auto buy] 조건식 진입시각 검사 생략: {exc}", flush=True)
        if sent:
            await asyncio.sleep(ORDER_INTERVAL_SEC)
        await asyncio.to_thread(_send_buy, host, c, strategy)
        sent += 1
        if c.ordered:
            rem -= c.amount
            placed.append((c.code, c.amount))
            if daily_left is not None:
                daily_left = max(0, int(daily_left) - int(c.amount or 0))


def run_auto_buy(
    host: str, budget: int, cond_seq: str, progress: Callable[[str], None] | None = None, *, news: bool = False
) -> AutoBuyResult:
    from utils.control_worker import auto_buy_paused

    if auto_buy_paused():
        raise AutoBuyError("원격 제어로 자동매수 신규 진입이 일시정지되어 실행을 취소합니다.")
    cfg = get_auto_buy_settings()
    result = AutoBuyResult(budget, cond_seq, cfg["min_score"], news=news, panic_mode=cfg["panic_mode"])

    result.markets = get_market_status(host)

    try:
        portfolio = get_portfolio(host, refresh=True)
    except Exception as exc:
        raise AutoBuyError(f"잔고 조회 실패로 종목 비중을 확인할 수 없어 실행을 취소합니다: {exc}") from exc
    result.portfolio = portfolio
    fractional.reconcile(set(portfolio.positions))
    from api.condition_catalog import parse_cond_seq_list

    seqs = parse_cond_seq_list(cond_seq)
    cond_key = ",".join(seqs)
    total = run_total(
        host,
        cond_key,
        cond_seqs=seqs,
        max_stocks=cfg["max_stocks"],
        progress=progress,
        news=news,
        log_source=None,
    )
    result.cond_seq = cond_key
    _buy_from_total(
        host, budget, cfg, result, total.ranked, total.news_blocked, portfolio, STRATEGY_TAG, progress=progress
    )
    record_buy_decisions("auto_buy", total.ranked, result.ranked, cfg["min_score"])
    return result


def apply_buy_gemini_gate(
    result: AutoBuyResult, cfg: dict, progress: Callable[[str], None] | None = None
) -> None:
    """경계 점수대(min_score~gemini_band_max) Gemini 게이트. auto_place_above 이상은 패스."""
    from trading.expert_review import SIDE_BUY, ReviewItem, review_orders

    gate = str(cfg.get("gemini_gate", "confirm") or "off").lower()
    if gate == "off":
        return
    band_max = int(cfg.get("gemini_band_max", 64))
    place_above = int(cfg.get("auto_place_above", 65))
    min_score = int(result.min_score)
    gated = [
        c
        for c in result.ranked
        if not c.skip and min_score <= int(c.score) <= band_max and int(c.score) < place_above
    ]
    if not gated:
        result.gemini_gate_summary = f"게이트 {gate}: 경계 점수 대상 없음 ({min_score}~{band_max})"
        return
    if progress:
        from utils.stage_progress import format_stage

        progress(
            format_stage(
                "[auto buy]",
                f"AI 매수 게이트 검토 중 ({len(gated)}종목 · {min_score}~{band_max}점)",
                "자동통과 점수 미만·매수하한 이상인 ‘경계 점수’ 후보만 AI가 APPROVE/CAUTION/REJECT합니다.",
                "REJECT면 이번 cascade에서 빼고, CAUTION은 배정을 줄이거나 후순위로 둡니다.",
            )
        )
    items = [
        ReviewItem(
            key=c.code,
            label=f"{c.name}({c.code})",
            side=SIDE_BUY,
            order=f"총점 {c.score} · 수급{c.sd_score} · 차트{c.chart_score} · {c.label}",
            evidence=[
                f"총점 {c.score} (매수하한 {min_score} · 자동통과 {place_above}↑)",
                f"수급 {c.sd_score} · 차트 {c.chart_score}",
                f"시황비중 {c.budget_pct}%",
            ],
        )
        for c in gated
    ]
    context = " · ".join(
        f"{m.name} {m.state}" for m in (result.markets or {}).values()
    ) or "시황 정보 없음"
    review = review_orders(items, context=context)
    result.buy_review = review
    if review.skipped:
        result.gemini_gate_summary = f"게이트 SKIP — {review.skipped} (전원 cascade)"
        return
    approved = caution = rejected = 0
    for c in gated:
        v = review.verdicts.get(c.code)
        if v is None:
            c.gemini_verdict = "MISS"
            continue
        c.gemini_verdict = v.verdict
        if gate == "advisory":
            continue
        # confirm
        if v.verdict == "APPROVE":
            approved += 1
        elif v.verdict == "CAUTION":
            caution += 1
            scale = _resolve_gemini_border_scale("CAUTION", float(c.score), float(min_score), cfg)
            c.gemini_scale = scale
            _record_soften(c, "GEMINI_BORDER", scale)
            _append_soften_detail(c, _gemini_border_grade("CAUTION", float(c.score), float(min_score), cfg))
        elif v.verdict == "REJECT":
            # 매수 하한 이상이면 심각 위험이 아니면 감액. 하한 미만만 SKIP.
            soften = bool(cfg.get("gemini_reject_soften", True)) and int(c.score) >= min_score
            if soften:
                caution += 1
                scale = _resolve_gemini_border_scale("REJECT", float(c.score), float(min_score), cfg)
                c.gemini_scale = scale
                _record_soften(c, "GEMINI_BORDER", scale)
                _append_soften_detail(
                    c, _gemini_border_grade("REJECT", float(c.score), float(min_score), cfg)
                )
                note = f"AI REJECT→×{scale:g} — {v.summary or '보류 권고'}"
                c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
            else:
                rejected += 1
                c.skip = f"AI REJECT — {v.summary or '보류 권고'}"
                c.qty = 0
    if gate == "advisory":
        result.gemini_gate_summary = (
            f"게이트 advisory · 검토 {len(gated)}종목 (표시만 · 전원 주문 진행)"
        )
    else:
        result.gemini_gate_summary = (
            f"게이트 confirm · 경계 {len(gated)}종목 → APPROVE {approved} · "
            f"CAUTION/REJECT½ {caution} · REJECT {rejected}"
        )


def _buy_from_total(
    host: str, budget: int, cfg: dict, result: AutoBuyResult, items: list[TotalItem], news_blocked: list[TotalItem],
    portfolio: Portfolio, strategy: str, progress: Callable[[str], None] | None = None,
) -> None:
    """채점 결과 → 기준 이상 순위 → 필터 → 예수금 확인 → 순차 배정 주문 (auto buy · watch buy 공용)."""
    label = "auto buy" if strategy == STRATEGY_TAG else "watch buy"
    result.news_blocked = [f"{i.chart.name}({i.chart.code}): {i.news.critical_reason}" for i in news_blocked]
    result.screened = len(items)
    result.top_scores = [(i.chart.name, i.total) for i in items[:3]]
    passed = [i for i in items if passes_min_score(i, result.min_score, result.panic_mode)]
    if not passed:
        return
    result.ranked = rank_candidates(passed, result.markets)
    try:
        from trading.us_open_bias import sort_opening_candidates

        held_codes = set(getattr(portfolio, "positions", {}) or {})
        sort_opening_candidates(result.ranked, host, held_codes=held_codes)
    except Exception as exc:
        print(f"[{label}] 미국 섹터 시초 정렬 생략: {exc}", flush=True)
    apply_filters(result.ranked, portfolio)
    if result.panic_mode != "block":
        collect_panic(result)
    if all(c.skip for c in result.ranked):
        mark_filled_today(result.ranked)
        prepare_panic_pending(result, cfg["limit_ticks"], label)
        return
    closed = market_closed_reason()
    if closed:
        raise AutoBuyError(f"분석 중 장이 마감됐습니다. {closed}")
    apply_buy_gemini_gate(result, cfg, progress=progress)
    from trading.auto_gemini import enrich_auto_buy_gemini

    enrich_auto_buy_gemini(result, portfolio, cfg, progress=progress)
    # A13→A14: 섹터과밀 · 신호 TTL (cascade 직전)
    try:
        apply_cascade_sector_crowd(result, cfg)
    except Exception as exc:
        print(f"[{label}] sector crowd: {exc}", flush=True)
    try:
        apply_buy_signal_freshness(result, cfg)
    except Exception as exc:
        print(f"[{label}] signal TTL: {exc}", flush=True)
    fitted, deposit = fit_budget_to_deposit(host, budget)
    try:
        from trading.portfolio_manager import remember_d2_deposit

        remember_d2_deposit(host, deposit)
    except Exception as exc:
        print(f"[{label}] D+2 기억 생략: {exc}", flush=True)
    if fitted < budget:
        note = f"요청 예산 {budget:,}원 → D+2 예수금 {deposit:,}원으로 하향 조정"
        result.budget_fit_note = note
        if progress:
            progress(f"[{label}] {note}")
    # 비중 한도·시황 여력은 portfolio.deposit 기준 — kt00004 과소 예수금을 kt00001 D+2 로 맞춤
    prev_dep = int(getattr(portfolio, "deposit", 0) or 0)
    if sync_portfolio_deposit(portfolio, deposit):
        sync_note = (
            f"비중계산 예수금 보정: 잔고응답 {prev_dep:,}원 → D+2 {deposit:,}원 "
            f"(종목당 한도 {portfolio.weight_cap:,}원)"
        )
        result.budget_fit_note = (
            f"{result.budget_fit_note} · {sync_note}".strip(" ·")
            if result.budget_fit_note
            else sync_note
        )
        print(f"[auto_buy] {sync_note}", flush=True)
        if progress:
            progress(f"[{label}] {sync_note}")
    result.budget = fitted
    result.deposit = deposit
    result.max_deposit_mode = is_max_deposit_mode(fitted, deposit, cfg)
    asyncio.run(
        cascade_orders(
            host,
            result.ranked,
            fitted,
            cfg["limit_ticks"],
            portfolio,
            strategy,
            deposit=result.deposit,
        )
    )
    result.risk_sizing_report = format_risk_sizing_report(result.ranked, fitted, cfg)
    result.vi_guard_report = format_vi_guard_report(result.ranked)
    result.compound_soften_summary = format_compound_soften_summary(result.ranked, cfg=cfg)
    result.sizing_cap_summary = format_sizing_cap_summary(
        result.ranked, result.budget, portfolio
    )
    result.condition_amount_cap_report = format_condition_amount_cap_report(
        result.ranked, fitted, portfolio, cfg
    )
    mark_filled_today(result.ranked)
    prepare_panic_pending(result, cfg["limit_ticks"], label)


def format_sizing_cap_summary(
    candidates: list[BuyCandidate],
    budget: int,
    portfolio=None,
) -> str:
    """자동매수 배정금액 및 상한사유 요약 (이모지 없음)."""
    from trading.report_format import SEP

    try:
        budget_i = max(0, int(budget or 0))
    except (TypeError, ValueError):
        budget_i = 0
    rows = []
    allocated = 0
    for c in candidates or []:
        try:
            if not getattr(c, "ordered", False):
                continue
            amt = int(getattr(c, "amount", 0) or 0)
        except Exception:
            continue
        allocated += max(0, amt)
        rows.append(c)
    util = (allocated / budget_i * 100.0) if budget_i > 0 else 0.0
    left, pct = _daily_buy_remaining(portfolio) if portfolio is not None else (None, None)
    lines = [
        SEP,
        "[1] 자동매수 배정금액 및 상한사유 요약",
        f"* 기준 예산: {budget_i:,}원 -> 실제 배정: {allocated:,}원 (집행률 {util:.1f}%)",
    ]
    if pct is not None and left is not None:
        lines.append(f"- 일일 한도: max_daily_buy_pct {pct:g}% (잔여 {left:,}원)")
    elif pct is not None:
        lines.append(f"- 일일 한도: max_daily_buy_pct {pct:g}% (잔여 확인 불가)")
    else:
        lines.append("- 일일 한도: 확인 불가")
    for c in rows:
        raw_reason = str(getattr(c, "cap_reason", "") or "없음")
        parts = []
        for tag in raw_reason.split(">"):
            tag = tag.strip()
            if not tag:
                continue
            if tag == "1R_CAP":
                try:
                    stop_pct = abs(float(getattr(c, "risk_stop_pct", 0) or 0))
                except (TypeError, ValueError):
                    stop_pct = 0.0
                parts.append(f"1R_CAP {stop_pct:g}%" if stop_pct > 0 else "1R_CAP")
            else:
                parts.append(tag)
        plain = []
        for tag in raw_reason.split(">"):
            tag = tag.strip()
            if not tag or tag == "없음":
                continue
            label_tag = _plain_cap_tag(tag)
            if tag == "1R_CAP":
                stop_bit = next((part for part in parts if part.startswith("1R_CAP ")), "")
                if stop_bit:
                    label_tag = stop_bit.replace("1R_CAP", "1회 손절 한도")
            plain.append(label_tag)
        reason = " → ".join(plain) if plain else "없음"
        code = str(getattr(c, "code", "") or "")
        name = str(getattr(c, "name", "") or "")
        rank = getattr(c, "rank", "")
        amt = int(getattr(c, "amount", 0) or 0)
        label = f"{name}({code})" if name else code
        lines.append(f"- {rank}위 {label}: 최종 {amt:,}원")
        steps = list(getattr(c, "sizing_steps", None) or [])
        if steps:
            path = " → ".join(
                f"{step.get('title')} {int(step.get('amount') or 0):,}원" for step in steps
            )
            lines.append(f"  금액이 정해진 순서: {path}")
        else:
            lines.append(f"  금액을 줄인 이유: {reason}")
    for c in candidates or []:
        if getattr(c, "ordered", False):
            continue
        steps = list(getattr(c, "sizing_steps", None) or [])
        if not steps:
            continue
        code = str(getattr(c, "code", "") or "")
        name = str(getattr(c, "name", "") or "")
        rank = getattr(c, "rank", "")
        label = f"{name}({code})" if name else code
        lines.append(f"- {rank}위 {label}: 이번 실행 주문 없음")
        path = " → ".join(
            f"{step.get('title')} {int(step.get('amount') or 0):,}원" for step in steps
        )
        lines.append(f"  금액이 정해진 순서: {path}")
        if getattr(c, "skip", ""):
            lines.append(f"  주문하지 않은 이유: {c.skip}")
    lines.append("> 요약: 종목마다 요청액에서 20% 여력·분할·리스크·감액을 차례로 적용한 최종 금액")
    lines.append(SEP)
    return "\n".join(lines)


def format_risk_sizing_report(
    candidates: list[BuyCandidate],
    budget: int,
    cfg: dict | None = None,
) -> str:
    """1R 리스크 균등 포지션 사이징 텔레그램 요약 (이모지 없음)."""
    from trading.report_format import SEP
    from utils.settings import get_auto_buy_settings

    buy_cfg = {**get_auto_buy_settings(), **(cfg or {})}
    if not bool(buy_cfg.get("risk_sizing_enabled", True)):
        return ""
    try:
        risk_pct = max(0.0, float(buy_cfg.get("risk_per_trade_pct", 1.0)))
    except (TypeError, ValueError):
        risk_pct = 1.0
    bud = max(0, int(budget))
    max_risk = int(bud * (risk_pct / 100.0))
    sized = [c for c in candidates if c.risk_alloc_before > 0]
    capped = [c for c in sized if 0 < c.risk_alloc_after < c.risk_alloc_before]
    if not sized and not capped:
        return ""
    if capped:
        ratios = [c.risk_alloc_after / c.risk_alloc_before * 100.0 for c in capped]
        avg_adj = sum(ratios) / len(ratios)
    else:
        avg_adj = 100.0
    try:
        stop_max = max(0.0, float(buy_cfg.get("risk_sizing_stop_max_pct", 6.0)))
    except (TypeError, ValueError):
        stop_max = 6.0
    lines = [
        SEP,
        "[1] 1R 리스크 균등 포지션 사이징 결과",
        f"* 1R 기준: 예산 대비 {risk_pct:.1f}% (종목당 최대 허용 손절액 {max_risk:,}원)",
        f"* 사이징 손절폭 상한: {stop_max:.1f}% (계획 손절이 더 깊어도 사이징에만 클램프)",
        f"* 리스크 캡핑 적용: {len(capped)}종목 (평균 배정 조정률 {avg_adj:.1f}%)",
    ]
    for c in capped[:5]:
        stop_txt = f"-{abs(c.risk_stop_pct):.1f}%" if c.risk_stop_pct else "N/A"
        lines.append(
            f"- 주요 조정: {c.name}({c.code}) 손절폭 {stop_txt} -> "
            f"배정 {c.risk_alloc_before:,}원에서 {c.risk_alloc_after:,}원으로 축소"
        )
    lines.append("> 요약: 고변동성 종목 1R 상한 제어로 계좌 일일 손실 편중 방지")
    capped_cond = [c for c in candidates if getattr(c, "cond_max_amount_krw", None)]
    if capped_cond:
        sample = capped_cond[0]
        lines.append(
            f"* 전략상한 참고: {sample.name}({sample.code}) "
            f"[{sample.cond_strategy_key}] 설정상한 {int(sample.cond_max_amount_krw):,}원"
            + (f" / 구속: {sample.cap_reason}" if sample.cap_reason else "")
        )
    lines.append(SEP)
    return "\n".join(lines)


def format_condition_amount_cap_report(
    candidates: list[BuyCandidate],
    budget: int = 0,
    portfolio=None,
    cfg: dict | None = None,
) -> str:
    """전략별 매수 금액 상한 적용 내역 (이모지 없음)."""
    from trading.condition_strategy import format_manwon, load_condition_strategy_cfg
    from trading.report_format import SEP
    from utils.settings import get_condition_strategy_settings

    try:
        cond_cfg = load_condition_strategy_cfg(get_condition_strategy_settings())
    except Exception:
        cond_cfg = load_condition_strategy_cfg({})
    if cfg and isinstance(cfg.get("condition_strategy"), dict):
        cond_cfg = load_condition_strategy_cfg({**cond_cfg, **cfg["condition_strategy"]})
    if not bool(cond_cfg.get("amount_caps_enabled", True)):
        return ""
    rows = [
        c
        for c in (candidates or [])
        if getattr(c, "cond_strategy_key", "default") not in ("", "default")
        or getattr(c, "cond_max_amount_krw", None)
        or (getattr(c, "cap_reason", "") or "").find("COND_CAP_") >= 0
        or (getattr(c, "cap_reason", "") or "").find("ADV_CAP_") >= 0
        or (getattr(c, "cap_reason", "") or "").find("GROUP_CAP_") >= 0
        or ("전략 최대 금액" in str(getattr(c, "skip", "") or ""))
    ]
    if not rows:
        return ""
    caps = cond_cfg.get("amount_caps_krw") if isinstance(cond_cfg.get("amount_caps_krw"), dict) else {}
    mode = str(cond_cfg.get("amount_cap_mode") or "strict_min")
    weight_cap = int(getattr(portfolio, "weight_cap", 0) or 0) if portfolio is not None else 0
    assets = int(getattr(portfolio, "total_assets", 0) or 0) if portfolio is not None else 0
    lines = [
        SEP,
        "[1] 전략별 매수 금액 상한 적용 내역",
        SEP,
        f"* 상한 모드: {mode} (기존 비중/1R/일일한도 안전망 유지)",
        (
            "* 전략별 기준: "
            f"단타 {format_manwon(caps.get('단타'))} / "
            f"스윙 {format_manwon(caps.get('스윙'))} / "
            f"역매공파 {format_manwon(caps.get('역매공파'))}"
        ),
        "* 종목별 배정 요약:",
    ]
    if assets > 0 and weight_cap > 0:
        lines.append(
            f"* 계좌 비중 실효: 자산 {assets:,}원 기준 비중 {MAX_WEIGHT_PCT}%={format_manwon(weight_cap)}"
        )
    for c in rows[:15]:
        key = getattr(c, "cond_strategy_key", "default") or "default"
        cap_txt = format_manwon(getattr(c, "cond_max_amount_krw", None))
        held = int(getattr(c, "holding_krw", 0) or 0)
        reason = str(getattr(c, "cap_reason", "") or "")
        effective = None
        if weight_cap > 0 and getattr(c, "cond_max_amount_krw", None):
            effective = min(int(c.cond_max_amount_krw), weight_cap)
        if c.skip and ("전략 최대 금액" in c.skip or "전략군 최대 금액" in c.skip):
            room = getattr(c, "cond_room_krw", None)
            used = held
            lines.append(
                f"  - {c.name}({c.code}) [{key}]: 스킵 "
                f"(설정상한 {cap_txt} / 보유+예정 {format_manwon(used)} / "
                f"잔여 {format_manwon(room)})"
            )
            continue
        amt = int(getattr(c, "amount", 0) or 0) if getattr(c, "ordered", False) else int(
            getattr(c, "risk_alloc_after", 0) or getattr(c, "requested_alloc", 0) or 0
        )
        bits = [f"설정상한 {cap_txt}"]
        if held > 0:
            bits.append(f"기존보유 {format_manwon(held)}")
        if effective is not None and weight_cap > 0 and int(c.cond_max_amount_krw or 0) > weight_cap:
            bits.append(f"실효상한 {format_manwon(effective)}")
        if reason:
            bits.append(f"구속: {reason}")
        lines.append(
            f"  - {c.name}({c.code}) [{key}]: 배정 {format_manwon(amt)} ({' / '.join(bits)})"
        )
    lines.append("> 요약: 전략별 누적 한도 및 유동성 캡 정상 적용 (잔여 예산 다음 순위 이월)")
    lines.append(SEP)
    _ = budget
    return "\n".join(lines)


_TODAY_BUY_DONE = "당일 분할 매수 완료"
_AM_BUY_DONE = "오전 분할 매수 완료"
_PENDING_BUY_MARKS = ("체결 대기", "주문 접수됨")


def already_bought_today(c: BuyCandidate) -> bool:
    """이번 실행에서 주문하지 않았어도, 오늘 매수가 이미 체결된 보유 종목."""
    if getattr(c, "ordered", False) or getattr(c, "error", ""):
        return False
    if getattr(c, "filled_today", False):
        return True
    skip = str(getattr(c, "skip", "") or "")
    return _TODAY_BUY_DONE in skip or _AM_BUY_DONE in skip


def pending_buy_wait(c: BuyCandidate) -> bool:
    """매수 주문은 접수됐지만 이번 리포트 시점에는 체결 확인 전."""
    if getattr(c, "ordered", False) or getattr(c, "error", "") or already_bought_today(c):
        return False
    skip = str(getattr(c, "skip", "") or "")
    return any(mark in skip for mark in _PENDING_BUY_MARKS)


def mark_filled_today(candidates: list[BuyCandidate]) -> None:
    """리포트 직전에 오늘 체결·분할 상태를 다시 읽어, 이미 산 종목을 미주문으로 남기지 않는다."""
    from utils.stock_blacklist import normalize_stk_cd

    day = datetime.now().strftime("%Y-%m-%d")
    try:
        from trading.fractional_manager import _today_buy_codes

        bought = _today_buy_codes(day)
    except Exception:
        bought = set()
    try:
        states = fractional.snapshot()
    except Exception:
        states = {}
    for c in candidates:
        if not isinstance(c, BuyCandidate) or c.ordered or c.error or c.maxed:
            continue
        code = normalize_stk_cd(c.code)
        st = states.get(code) if isinstance(states, dict) else None
        held = bool(c.held_qty > 0 or (c.scale_in is not None and c.scale_in.held))
        last_buy = str(getattr(st, "last_buy_day", "") or "")[:10] == day
        step = int(getattr(st, "buy_step", 0) or 0)
        filled = code in bought or (last_buy and (held or step > 0))
        if not filled:
            continue
        from trading.fractional_manager import split_buy_skip_reason

        done = split_buy_skip_reason(code, st, held=held or step > 0, score=c.score)
        if not done:
            continue
        c.filled_today = True
        if step > 0:
            c.step = max(int(c.step or 0), step)
        target = int(getattr(st, "target_budget", 0) or 0)
        if target > 0 and int(c.target_budget or 0) <= 0:
            c.target_budget = target
        if _TODAY_BUY_DONE not in (c.skip or "") and _AM_BUY_DONE not in (c.skip or ""):
            c.skip = done


def skip_bucket(skip: str) -> str:
    """미주문 사유 → 집계 버킷."""
    s = skip or ""
    if (
        "복합감액" in s
        or "누적비중" in s
        or "최소주문금액" in s
        or "COMPOUND" in s
        or "MIN_COMBINED" in s
    ):
        return "복합감액·최소금액"
    if s.startswith("진입 필터") or s.startswith("preflight"):
        return "진입필터"
    if s.startswith("AI REJECT") or s.startswith("AI CAUTION"):
        return "AI게이트"
    if "타이밍 WAIT" in s or s.startswith("AI 타이밍"):
        return "AI타이밍"
    if "바스켓" in s:
        return "AI바스켓"
    if "추매 HALT" in s or "분할 HALT" in s:
        return "AI회차"
    if "섹터과밀" in s or "CROWD" in s:
        return "섹터과밀"
    if "STALE" in s or "재채점" in s:
        return "신호TTL"
    if "TAPE_NO_DATA" in s or "ZONE_NO_LIVE" in s or s.startswith("규칙 강등"):
        return "장중시세·유동성"
    if "Panic" in s or "패닉" in s:
        return "패닉"
    if "VI" in s or "ka10054" in s or "안전장치" in s:
        return "안전장치·VI"
    if "당일 분할" in s or "분할 매수" in s or "분할 주문" in s:
        return "분할매수"
    if "잔액" in s or "배정" in s or "비중" in s or "한도" in s or "전략 최대" in s or "전략군 최대" in s:
        return "예산·비중"
    if "현재가" in s or "조회" in s:
        return "시세"
    return "기타"


def _detail_value(details: list[str], prefix: str) -> str:
    for item in details or []:
        text = str(item or "")
        if text.startswith(prefix):
            return text.split(":", 1)[-1] if ":" in text else text
    return ""


def _grade_token(details: list[str], prefixes: tuple[str, ...]) -> str:
    for item in details or []:
        head = str(item or "").split(":", 1)[0]
        if head.startswith(prefixes):
            return head
    return ""


def format_tiered_soften_report(candidates: list[BuyCandidate], cfg: dict | None = None) -> str:
    """복합 감액 등급 적용 내역. 이모지 없음."""
    from trading.report_format import SEP

    cfg = cfg or {}
    rows = [c for c in candidates if c.scale_factors]
    if not rows:
        return ""
    lines = [SEP, "[1] 복합 감액 등급 적용 내역", SEP]
    for c in rows:
        combined = _strongest_soften_scale(c.scale_factors or {})
        pct = int(round(combined * 100))
        lines.append(f"* {c.name}({c.code}): 최종 배율 {pct}% ({combined:g})")
        details = list(c.soften_details or [])
        for tag, scale in (c.scale_factors or {}).items():
            if tag == "GEMINI_BORDER":
                grade = soften_grade_label(_grade_token(details, ("GEMINI_",)) or "GEMINI_BORDER")
                lines.append(f"  - {soften_reason_label(tag)}: {scale:g} ({grade}, 점수 {int(c.score)}점)")
            elif tag == "ENTRY_SOFT" or _is_entry_soft_family(tag):
                grade = soften_grade_label(_grade_token(details, ("ENTRY_SOFT_",)) or "ENTRY_SOFT")
                extras = [soften_reason_label(d) for d in _entry_soft_detail_tags(details)]
                extra = f", {extras[0]}" if extras else ""
                lines.append(f"  - {soften_reason_label('ENTRY_SOFT')}: {float(scale):g} ({grade}{extra})")
            elif tag == "SECTOR_CROWD":
                grade = soften_grade_label(_grade_token(details, ("CROWD_",)) or "SECTOR_CROWD")
                rank = _detail_value(details, "CROWD_RANK:")
                rank_bit = f", 섹터 {rank}위" if rank else ""
                lines.append(f"  - {soften_reason_label(tag)}: {float(scale):g} ({grade}{rank_bit})")
            elif tag == "STALE_SIGNAL":
                grade = soften_grade_label(_grade_token(details, ("STALE_",)) or "STALE_SIGNAL")
                age_raw = _detail_value(details, "STALE_AGE_SEC:")
                age_bit = ""
                try:
                    if age_raw:
                        age_bit = f", 경과 {max(1, int(round(int(age_raw) / 60)))}분"
                except (TypeError, ValueError):
                    age_bit = ""
                lines.append(f"  - {soften_reason_label(tag)}: {float(scale):g} ({grade}{age_bit})")
            else:
                lines.append(f"  - {soften_reason_label(tag)}: {float(scale):g}")
    enabled = _tiered_soften_enabled(cfg) if cfg else True
    state = "활성" if enabled else "비활성"
    lines.append(f"> 요약: 비곱셈 최소 배율 원칙 적용 (0.75/0.50/0.25 세분화 {state})")
    lines.append(SEP)
    return "\n".join(lines)


def format_compound_soften_summary(candidates: list[BuyCandidate], cfg: dict | None = None) -> str:
    """복합감액·고확신 재배분 텔레그램 요약 (이모지 없음)."""
    from trading.report_format import SEP

    tiered = format_tiered_soften_report(candidates, cfg=cfg)
    soft_n = sum(1 for c in candidates if c.soften_reasons and not c.ordered)
    compound_skips = [
        c for c in candidates
        if c.skip and skip_bucket(c.skip) == "복합감액·최소금액"
    ]
    boosted = [c for c in candidates if "고확신재배분" in (c.note or "")]
    if not soft_n and not compound_skips and not boosted:
        return tiered
    by_pair: dict[str, int] = {}
    for c in compound_skips:
        if "복합감액" in (c.skip or ""):
            key = "+".join(
                soften_reason_label(tag) for tag in list(dict.fromkeys(c.soften_reasons or []))[:2]
            ) or "복합"
            by_pair[key] = by_pair.get(key, 0) + 1
    pair_bits = ", ".join(f"{k} {n}" for k, n in list(by_pair.items())[:4])
    boost_amt = 0
    for c in boosted:
        # note 예: 고확신재배분 100,000→520,000원
        import re

        m = re.search(r"고확신재배분\s*([\d,]+)→([\d,]+)", c.note or "")
        if m:
            boost_amt += max(0, int(m.group(2).replace(",", "")) - int(m.group(1).replace(",", "")))
    lines = [
        SEP,
        "[1] 자동매수 복합감액 상한 및 재배분 결과",
        f"* 감액 후보: {soft_n}종목 (주문진행 {sum(1 for c in candidates if c.soften_reasons and c.ordered)}"
        f" / 복합감액스킵 {sum(1 for c in compound_skips if '복합감액' in (c.skip or ''))}"
        f" / 누적비중스킵 {sum(1 for c in compound_skips if '누적비중' in (c.skip or ''))})",
    ]
    if boosted:
        lines.append(
            f"- 재배분대상: {len(boosted)}종목 (무감액 고확신 {len(boosted)}"
            f" / 단일감액 {sum(1 for c in candidates if len(dict.fromkeys(c.soften_reasons or [])) == 1)}"
            f", 예산재배분 +{boost_amt:,}원)"
        )
    if pair_bits:
        lines.append(f"- 복합감액 조합: {len(by_pair)}종목 ({pair_bits})")
    lines.append("> 요약: 다중 감액 저품질 후보 선제 스킵 및 고확신 후보 예산 우선 배정")
    lines.append(SEP)
    body = "\n".join(lines)
    if tiered:
        return tiered + "\n" + body
    return body


def format_anti_overfilter_summary(candidates: list[BuyCandidate]) -> str:
    """과잉필터 완화 요약 — 이모지 없음."""
    from trading.report_format import SEP

    override_n = sum(1 for c in candidates if "SOFTEN_OVERRIDE_HIGH_SCORE" in (c.note or ""))
    kept_n = sum(
        1
        for c in candidates
        if c.soften_reasons and not c.skip and "SOFTEN_OVERRIDE_HIGH_SCORE" not in (c.note or "")
    )
    skip_n = sum(1 for c in candidates if c.skip and skip_bucket(c.skip) == "복합감액·최소금액")
    crowd_n = sum(1 for c in candidates if "SECTOR_CROWD" in (c.soften_reasons or []))
    bypass_n = sum(1 for c in candidates if "SECTOR_COUNT_BYPASS_LOW_PCT" in (c.note or "") or "SECTOR_COUNT_BYPASS_LOW_PCT" in (c.skip or ""))
    audit_n = 0
    try:
        if _SKIP_AUDIT.is_file():
            audit_n = sum(1 for _ in _SKIP_AUDIT.open(encoding="utf-8"))
    except OSError:
        audit_n = 0
    if not candidates:
        return ""
    lines = [
        SEP,
        "[1] 자동매수 과잉필터 완화 및 기회비용 요약",
        f"* 복합감액 판정: 통과 {override_n + kept_n}건 (고확신예외 {override_n}, 배율유지 {kept_n}) / 스킵 {skip_n}건",
        f"- 이중벌점 제외: 섹터 과밀 {crowd_n}건 (사유 개수에는 넣지 않고 배율만 반영)",
        f"- 섹터 종목수: 저비중 우회 {bypass_n}건 (COUNT_BYPASS)",
        f"- 사후검증 기록: buy_skip_audit.jsonl 누적 {audit_n}건 (스킵 사유별 추적)",
        "> 요약: 과보수 중첩 차단 완화 완료 (하드 리스크·VI·1R 한도 유지)",
        SEP,
    ]
    return "\n".join(lines)


def format_vi_guard_report(candidates: list[BuyCandidate]) -> str:
    """장중 VI 변동성 안전장치 텔레그램 요약 (이모지 없음)."""
    from trading.report_format import SEP

    repeat: list[str] = []
    fail_closed: list[str] = []
    for c in candidates:
        msg = f"{c.error or ''} {c.skip or ''} {c.note or ''}"
        if "당일 VI" in msg and "누적" in msg:
            detail = "당일 VI 누적 상한 도달"
            if "VI 발동:" in msg:
                detail = msg.split("VI 발동:", 1)[-1].strip()
            elif "당일 VI" in msg:
                idx = msg.find("당일 VI")
                detail = msg[idx:].split("/")[0].strip()
            repeat.append(f"* 반복 VI 차단: {c.name}({c.code}) - {detail}")
        elif "ka10054" in msg and ("급등" in msg or "안전 차단" in msg):
            pct_bit = ""
            import re

            m = re.search(r"급등\(([+-]?\d+(?:\.\d+)?%)", msg)
            if m:
                pct_bit = m.group(1)
            else:
                m2 = re.search(r"([+-]\d+(?:\.\d+)%)", msg)
                pct_bit = m2.group(1) if m2 else ""
            surge = f" + 급등 {pct_bit}" if pct_bit else " + 급등"
            fail_closed.append(f"* API 장애 안전차단: {c.name}({c.code}) - ka10054 미응답{surge}")
    if not repeat and not fail_closed:
        return ""
    lines = [SEP, "[1] 장중 VI 변동성 안전장치 결과", *repeat, *fail_closed]
    lines.append("> 요약: 반복 VI 휩소 진입 및 급등 구간 API 장애 추격 차단 완료")
    lines.append(SEP)
    return "\n".join(lines)


def _sector_name(c: BuyCandidate) -> str:
    sec = getattr(c.sector, "sector", None) if c.sector is not None else None
    name = getattr(sec, "name", None) if sec is not None else None
    return str(name).strip() if name else "미분류"


def apply_cascade_sector_crowd(result: AutoBuyResult, cfg: dict | None = None) -> int:
    """A13: 신규 매수 후보 섹터당 crowd_keep_n만 유지. returns demoted count."""
    cfg = cfg or get_auto_buy_settings()
    if not bool(cfg.get("sector_crowd_gate", True)):
        return 0
    keep_n = max(1, int(cfg.get("crowd_keep_n", 3)))
    soften = bool(cfg.get("crowd_soften", True))
    groups: dict[str, list[BuyCandidate]] = {}
    for c in result.ranked:
        if c.skip or c.held_qty > 0:
            continue
        groups.setdefault(_sector_name(c), []).append(c)
    n = 0
    for sector, items in groups.items():
        if len(items) <= keep_n:
            continue
        ordered = sorted(items, key=lambda x: (x.score, x.sd_score, x.avg_value), reverse=True)
        for rank, c in enumerate(ordered, 1):
            if rank <= keep_n:
                continue
            tag = f"섹터과밀 CROWD({sector}·{rank}/{len(ordered)}·keep{keep_n})"
            if soften:
                rank_over = rank - keep_n
                scale = _resolve_sector_crowd_scale(rank_over, cfg)
                c.gemini_scale = min(c.gemini_scale, scale)
                _record_soften(c, "SECTOR_CROWD", scale)
                _append_soften_detail(c, _sector_crowd_grade(rank_over, cfg))
                _append_soften_detail(c, f"CROWD_RANK:{rank}")
                note = f"{tag}→×{scale:g}"
                c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
            else:
                c.skip = tag
                c.qty = 0
            n += 1
    if n:
        kind = "½" if soften else "demote"
        result.crowd_summary = f"섹터과밀 {kind} {n} (keep{keep_n})"
    return n


def apply_buy_signal_freshness(result: AutoBuyResult, cfg: dict | None = None, *, now: datetime | None = None) -> None:
    """A14: 채점 배치 연령 초과 시 신규 SKIP · 추매 soft scale."""
    cfg = cfg or get_auto_buy_settings()
    max_age = int(cfg.get("buy_signal_max_age_sec", 900))
    now = now or datetime.now()
    age = max(0.0, (now - result.run_at).total_seconds())
    result.signal_age_sec = int(age)
    if max_age <= 0 or age <= max_age:
        return
    result.signal_stale = True
    if not bool(cfg.get("buy_stale_demote", True)):
        return
    scale = _resolve_stale_signal_scale(age, float(max_age), cfg)
    stale_soften = bool(cfg.get("buy_stale_soften", True))
    grade = _stale_signal_grade(age, float(max_age), cfg)
    for c in result.ranked:
        if c.skip:
            continue
        if stale_soften and not c.adding and c.held_qty <= 0:
            c.gemini_scale = min(c.gemini_scale, scale)
            _record_soften(c, "STALE_SIGNAL", scale)
            _append_soften_detail(c, grade)
            _append_soften_detail(c, f"STALE_AGE_SEC:{int(age)}")
            note = f"STALE→×{scale:g} ({age:.0f}s)"
            c.note = f"{c.note} · {note}".strip(" ·") if c.note else note
            continue
        if c.held_qty <= 0:
            c.skip = f"STALE(재채점권고·{int(age)}s>{max_age}s)"
            c.qty = 0
        else:
            c.gemini_scale = min(c.gemini_scale, scale)
            _record_soften(c, "STALE_SIGNAL", scale)
            _append_soften_detail(c, grade)
            _append_soften_detail(c, f"STALE_AGE_SEC:{int(age)}")
            note = f"STALE추매×{scale:g}({int(age)}s)"
            c.note = f"{c.note} · {note}".strip(" ·") if c.note else note


def summarize_skips(candidates: list[BuyCandidate]) -> str:
    """주문 없는 후보 버킷 집계 — '진입필터 3 · AI게이트 3 · 안전장치·VI 1'."""
    from collections import Counter

    counts: Counter[str] = Counter()
    for c in candidates:
        if c.ordered or already_bought_today(c) or pending_buy_wait(c):
            continue
        if c.skip:
            counts[skip_bucket(c.skip)] += 1
            continue
        # 주문 단계 안전장치(VI) 차단은 error 로만 남으므로 버킷에 포함
        if c.error and skip_bucket(c.error) == "안전장치·VI":
            counts["안전장치·VI"] += 1
    if not counts:
        return ""
    order = (
        "진입필터",
        "AI게이트",
        "AI타이밍",
        "AI바스켓",
        "AI회차",
        "섹터과밀",
        "신호TTL",
        "패닉",
        "안전장치·VI",
        "예산·비중",
        "시세",
        "기타",
    )
    parts = [f"{k} {counts[k]}" for k in order if counts.get(k)]
    parts += [f"{k} {n}" for k, n in counts.items() if k not in order]
    return " · ".join(parts)


def skip_tip(result: AutoBuyResult) -> str:
    """전원 미주문일 때 운영 힌트 한 줄."""
    buckets = summarize_skips(result.ranked)
    if not buckets:
        return ""
    tips: list[str] = []
    if "AI게이트" in buckets and result.min_score < 60:
        tips.append(f"min_score={result.min_score} → 경계 후보↑ · `auto score 60` 권장")
    if "AI타이밍" in buckets:
        tips.append("고득점 WAIT는 ½배정(완화) · 끄려면 buy_timing=advisory|off")
    if "진입필터" in buckets:
        tips.append("유동성은 매수 SKIP 없음 · RR 0.8 미만·스프레드는 하드 유지")
    if "AI바스켓" in buckets:
        tips.append("섹터 집중 skip · basket_gate=advisory 면 표시만")
    return " · ".join(tips[:3])


def _cond_source_text(c: BuyCandidate) -> str:
    """종목별 조건검색식 출처 표시 (예: 조건식 돌파 · 조건식 0번)."""
    seqs = list(getattr(c, "cond_seqs", None) or [])
    if not seqs:
        return ""
    base = " · ".join(condition_label(s) for s in seqs)
    key = str(getattr(c, "strategy_key", "") or getattr(c, "cond_strategy_key", "") or "")
    primary = str(getattr(c, "primary_cond_seq", "") or (seqs[0] if seqs else ""))
    hold = getattr(c, "max_hold_bdays", None)
    if key and key != "default":
        hold_txt = "당일·익일" if key == "단타" else (f"최대 {hold}영업일" if hold else "")
        dup = ",".join(seqs)
        extra = f"[{key}] 대표 {primary}번 / 중복 {dup}"
        if hold_txt:
            extra += f" / {hold_txt}"
        return f"{extra} · {base}" if base else extra
    return base


def _bought_step(c: BuyCandidate) -> int:
    return max(1, int(c.step or 1))


def _next_split_note(c: BuyCandidate) -> str:
    if "오후 1회" in str(c.skip or ""):
        return "다음 회차는 오늘 오후"
    return "다음 회차는 다음 거래일"


def _rank_tag(c: BuyCandidate) -> str:
    if c.error:
        return "[주문 실패]"
    if c.ordered:
        return f"[점수 순위 {c.rank}위 · 이번 실행 주문]"
    if already_bought_today(c):
        return f"[금일 {_bought_step(c)}차 매수 · 추가 미주문]"
    if pending_buy_wait(c):
        return "[주문 접수 · 체결 대기]"
    if c.maxed:
        return "[분할 한도 완료 · 추가 매수 없음]"
    return "[미주문]"


def _report_action(c: BuyCandidate) -> str:
    """리포트 제목의 이번 동작. 이미 산 회차는 다음 차수 매수처럼 쓰지 않는다."""
    if already_bought_today(c):
        return f"금일 {_bought_step(c)}차 매수 완료, 이번 실행 추가 주문 없음"
    if pending_buy_wait(c):
        return "매수 주문은 접수됐고 체결 확인 전"
    if c.maxed:
        return "분할 매수 한도 완료, 추가 매수 없음"
    if c.error:
        return "주문 실패"
    if c.skip:
        return f"{c.label} · 이번 실행 주문 없음"
    return c.label


def _score_formula(c: BuyCandidate) -> str:
    parts = [f"본점{c.stock_total or c.score}", f"수급{c.sd_score}", f"차트{c.chart_score}"]
    if c.market_adjust:
        parts.append(f"시황raw{c.market_adjust:+d}")
    if c.sector and c.sector.adjust:
        parts.append(f"섹터raw{c.sector.adjust:+d}")
    if c.news:
        parts.append(f"뉴스{c.news.news_score:+d}")
    if c.scale_in and c.scale_in.adjust:
        parts.append(f"추매{c.scale_in.adjust:+d}")
    return " · ".join(parts) + f" -> 총점 {c.score}"


def _holding_lines(c: BuyCandidate) -> list[str]:
    scale = c.scale_in
    if scale is None or not scale.held:
        return []
    pts = f"{scale.adjust:+d}" if scale.adjust else "보정 없음"
    lines = [f" - 추매 판정: {pts} — {scale.label}", f" - 실잔고: {scale.holding_text}"]
    if scale.reason:
        lines.append(f" - {scale.reason}")
    return lines


def _candidate_steps(c: BuyCandidate) -> list[dict]:
    steps = getattr(c, "sizing_steps", None)
    if not steps:
        steps = getattr(c, "size_steps", None)
    return list(steps or [])


def _step_amount(step: dict) -> int:
    try:
        return max(0, int(step.get("amount") or 0))
    except (TypeError, ValueError):
        return 0


def format_size_story_lines(c: BuyCandidate) -> list[str]:
    """최종 매수금액이 정해진 흐름과 가장 큰 제한을 쉬운 한글로 돌려준다."""
    try:
        steps = _candidate_steps(c)
        lines = ["* 금액 계산 흐름"]
        if steps:
            bits = []
            for step in steps:
                title = str(step.get("title") or "단계")
                bits.append(f"{title} {_step_amount(step):,}원")
            lines.append("* " + " -> ".join(bits))
        else:
            amount = int(getattr(c, "requested_alloc", 0) or getattr(c, "alloc", 0) or getattr(c, "amount", 0) or 0)
            if amount <= 0:
                qty = int(getattr(c, "qty", 0) or 0)
                price = int(getattr(c, "price", 0) or getattr(c, "unit", 0) or 0)
                amount = max(0, qty * price)
            reason = _cap_reason_to_ko(str(getattr(c, "cap_reason", "") or ""))
            lines.append(f"* 기본 배정 {amount:,}원" + (f" -> {reason}" if reason else ""))
        qty = int(getattr(c, "qty", 0) or 0)
        unit = int(getattr(c, "unit", 0) or getattr(c, "order_price", 0) or getattr(c, "price", 0) or 0)
        final_amt = int(getattr(c, "amount", 0) or 0)
        if final_amt <= 0 and qty > 0 and unit > 0:
            final_amt = qty * unit
        if qty > 0 and unit > 0:
            lines.append(f"* 최종 주문: {final_amt:,}원 ({qty:,}주 x {unit:,}원)")
        elif qty <= 0:
            skip = str(getattr(c, "skip", "") or "")
            if "최소주문" in skip or "최소 주문" in skip:
                lines.append("* 제외 사유: 최소 주문 금액 미달로 제외")
            elif "누적비중" in skip or "복합감액" in skip:
                lines.append("* 제외 사유: 복합 감액 하한 미달로 제외")
            elif skip:
                lines.append(f"* 제외 사유: {skip}")
        biggest = None
        prev = None
        for step in steps:
            amt = _step_amount(step)
            if prev is not None and amt < prev:
                drop = prev - amt
                if biggest is None or drop > biggest[0]:
                    biggest = (drop, str(step.get("title") or "제한"))
            prev = amt
        if biggest:
            lines.append(f"  - 가장 큰 제한: {biggest[1]} (-{biggest[0]:,}원 감소)")
        room = getattr(c, "cond_room_krw", None)
        cap = getattr(c, "cond_max_amount_krw", None)
        reason = str(getattr(c, "cap_reason", "") or "")
        if room is not None and cap is not None:
            try:
                room_i = int(room)
            except (TypeError, ValueError):
                room_i = 0
            if "COND_CAP_" in reason:
                lines.append(f"  - 전략 한도 여유: {room_i:,}원 (전략 상한이 금액을 줄임)")
            else:
                lines.append(f"  - 전략 한도 여유: {room_i:,}원 (전략 상한 때문이 아님)")
        return lines
    except Exception:
        return ["* 금액 계산 흐름", "* 금액 산정 설명을 만들지 못했습니다"]


def format_soften_detail_lines(c: BuyCandidate, cfg: dict | None = None) -> list[str]:
    """복합 감액의 개별 배율과 최종 min() 산출을 쉬운 한글로 돌려준다."""
    try:
        if cfg is None:
            try:
                from utils.settings import get_auto_buy_settings

                cfg = get_auto_buy_settings()
            except Exception:
                cfg = {}
        cfg = cfg or {}
        factors = getattr(c, "scale_factors", None) or getattr(c, "soften_factors", None) or {}
        if not isinstance(factors, dict):
            factors = {}
        combined = _strongest_soften_scale(factors) if factors else 1.0
        if not factors or combined >= 1.0:
            return ["* 복합감액: 해당 없음 (감액 없이 100% 배정)"]
        tiered = _tiered_soften_enabled(cfg)
        mode = "세분화(0.75/0.50/0.25) 활성" if tiered else "기본(0.50) 모드"
        lines = [f"* 복합 감액 산출 근거 ({mode})"]
        orthogonal = _orthogonal_soften_flags(cfg)
        excluded = _soften_count_exclude_tags(cfg)
        scales: list[float] = []
        details = list(getattr(c, "soften_details", None) or [])
        for tag, raw in factors.items():
            try:
                scale = float(raw)
            except (TypeError, ValueError):
                continue
            scales.append(scale)
            label = soften_reason_label(str(tag))
            extra = ""
            if str(tag) == ENTRY_SOFT_TAG or _is_entry_soft_family(str(tag)):
                shown = [soften_reason_label(item) for item in _entry_soft_detail_tags(details)]
                if shown:
                    extra = f" ({', '.join(shown)} · 여러 개 걸려도 1건으로 묶어 계산)"
                else:
                    extra = " (여러 개 걸려도 1건으로 묶어 계산)"
            flags = []
            if str(tag) in orthogonal:
                flags.append("[직교 분리: 횟수 제외]")
            elif str(tag) in excluded:
                flags.append("[횟수 제외]")
            grade = ""
            if str(tag) == "GEMINI_BORDER":
                grade = soften_grade_label(_grade_token(details, ("GEMINI_",)) or "")
            elif str(tag) == "STALE_SIGNAL":
                age = _detail_value(details, "STALE_AGE_SEC:")
                grade = soften_grade_label(_grade_token(details, ("STALE_",)) or "")
                if age:
                    grade = f"{grade} · 신호 경과 {age}초" if grade else f"신호 경과 {age}초"
            elif str(tag) == "SECTOR_CROWD":
                grade = soften_grade_label(_grade_token(details, ("CROWD_",)) or "")
            flag_bit = (" " + " ".join(flags)) if flags else ""
            grade_bit = f" · {grade}" if grade else ""
            lines.append(f"* {label}: {scale:g}배{extra}{flag_bit}{grade_bit}")
        if scales:
            expr = ", ".join(f"{s:g}" for s in scales)
            pct = int(round(combined * 100))
            lines.append(
                f"> 최종 배율: 배율을 서로 곱하지 않고 가장 강한(작은) 배율 1개만 적용 -> min({expr}) = {combined:g}배 ({pct}%만 배정)"
            )
        allowed, _combined, code = evaluate_compound_soften(c, cfg)
        try:
            min_combined = float(cfg.get("min_combined_scale", DEFAULT_MIN_COMBINED_SCALE))
        except (TypeError, ValueError):
            min_combined = DEFAULT_MIN_COMBINED_SCALE
        _, counted = _bucket_soften_reasons(
            list(getattr(c, "soften_reasons", None) or []),
            orthogonal | excluded,
        )
        if code == "SOFTEN_OVERRIDE_HIGH_SCORE":
            lines.append(f"* 판정: 고확신(72점+) 예외 통과 · 적용 플래그 {len(counted)}개")
        elif not allowed and code == "MIN_COMBINED_SCALE":
            lines.append(f"* 판정: 하한({min_combined:.2f}배) 미달로 제외")
        elif not allowed:
            lines.append(f"* 판정: 적용 플래그 {len(counted)}개로 제외")
        else:
            lines.append(f"* 판정: 적용 플래그 {len(counted)}개 / 하한({min_combined:.2f}배) 이상 통과")
        return lines
    except Exception:
        return ["* 복합감액: 산출 근거를 만들지 못했습니다"]


def _buy_explain_lines(c: BuyCandidate, cfg: dict | None = None) -> list[str]:
    lines = format_size_story_lines(c)
    lines.extend(format_soften_detail_lines(c, cfg))
    return lines


def _cond_cap_report_line(c: BuyCandidate) -> str:
    """전략 설정상한 vs 실효 구속 1줄. 해당 없으면 빈 문자열."""
    from trading.condition_strategy import format_manwon

    cap = getattr(c, "cond_max_amount_krw", None)
    key = str(getattr(c, "cond_strategy_key", "") or "default")
    if cap is None and key in ("", "default"):
        return ""
    reason = str(getattr(c, "cap_reason", "") or "")
    room = getattr(c, "cond_room_krw", None)
    bits = [f"설정상한 {format_manwon(cap)}"]
    if room is not None:
        bits.append(f"잔여한도 {format_manwon(room)}")
    if reason:
        bits.append(f"구속: {_cap_reason_to_ko(reason) or reason}")
        if "ROOM_20PCT" in reason and cap is not None:
            bits.append("계좌 비중 한도가 전략 설정상한보다 먼저 구속될 수 있음")
    return f"* 전략상한[{key}]: {' / '.join(bits)}"


def _rank_lines(c: BuyCandidate) -> list[str]:
    from trading.report_format import SEP

    sd_bit = f" · 수급 {c.sd_score}" if c.sd_score else ""
    chart_bit = f" · 차트 {c.chart_score}" if c.chart_score else ""
    head = f"{_rank_tag(c)} {c.name} ({c.code}) — 총점 {c.score}점{sd_bit}{chart_bit} / {_report_action(c)}"
    src = _cond_source_text(c)
    src_line = [f"* 조건검색: {src}"] if src else []
    amount_reason = format_buy_amount_reason(c)
    if c.ordered:
        kind = "지정가" if c.order_price else "시장가"
        cap = f" (최대 비중 {MAX_WEIGHT_PCT}% 한도)" if c.capped else ""
        n = c.next_step
        why = f"추매 승인 · 기존 {c.held_qty:,}주" if c.adding else ("분할 추가 진입" if c.step else "신규")
        tgt = f"타겟 {c.target_budget:,}원"
        if c.target_budget_prev > c.target_budget > 0:
            tgt = f"타겟 {c.target_budget:,}원(재클램프 {c.target_budget_prev:,}→{c.target_budget:,})"
        if c.max_deposit_full and n >= MAX_STEP:
            exec_line = f"* 집행: {c.amount:,}원 ({tgt} 전액 · 최대예수금 1차){cap}"
            status_line = (
                f"* 상태: {badge(n).replace('완료', '주문')} ({why}) — "
                f"최대예수금 1차 전액 · 체결 확인 후 {n}/{MAX_STEP}"
            )
        else:
            exec_line = f"* 집행: {c.amount:,}원 ({tgt}의 {n}차 1/{MAX_STEP}){cap}"
            status_line = f"* 상태: {badge(n).replace('완료', '주문')} ({why}) — 체결 확인 후 {n}/{MAX_STEP}"
        lines = [
            SEP,
            head,
            *src_line,
            status_line,
            exec_line,
            *amount_reason,
            f"* 주문: {c.qty:,}주 x {c.unit:,}원 ({kind} · #{c.ord_no})",
        ]
        base = c.new_avg if c.adding else c.unit
        if c.tp1 and base:
            lines.append(
                f"* 익절: 1차 {c.tp1:,}원 ({(c.tp1 / base - 1) * 100:+.1f}%)"
                f" / 2차 {c.tp2:,}원 ({(c.tp2 / base - 1) * 100:+.1f}%)"
            )
        if c.adding:
            lines.append(
                f"* 평단 조정: {c.new_avg:,}원 <- {c.held_avg:,}원 · 손절 {c.new_stop:,}원 "
                f"({(c.new_stop - c.new_avg) * 100 / c.new_avg:+.1f}%)"
            )
        else:
            lines.append(f"* 손절가: {c.stop:,}원 ({(c.stop / c.unit - 1) * 100:+.1f}%)")
        lines += _holding_lines(c)
        lines.append(f"* 점수: {_score_formula(c)}")
        if c.guard is not None and c.guard.lines(only_issues=True):
            lines.append(
                f"* 진입 필터: 통과 · 확인 불가 "
                f"{' / '.join(x.label for x in c.guard.checks if x.ok is None)}"
            )
        if c.sector:
            lines.append(f"* 섹터: {c.sector.line}")
        if c.news:
            lines.append(f"* 뉴스: {news_line(c.news)}")
        cap_line = _cond_cap_report_line(c)
        if cap_line:
            lines.append(cap_line)
        lines.extend(_buy_explain_lines(c))
        if c.note:
            lines.append(f"* 비고: {c.note}")
        return lines
    if already_bought_today(c):
        step = _bought_step(c)
        lines = [
            SEP,
            head,
            *src_line,
            f"* 상태: {badge(step)} · 타겟 예산 {c.target_budget:,}원",
            *_holding_lines(c),
            f"* 점수: {_score_formula(c)}",
            (
                f"* 금일 결과: {step}차 매수 완료 · 이번 실행 추가 주문 없음 · "
                f"{_next_split_note(c)}"
            ),
        ]
        cap_line = _cond_cap_report_line(c)
        if cap_line:
            lines.append(cap_line)
        lines.extend(_buy_explain_lines(c))
        return lines
    if pending_buy_wait(c):
        lines = [
            SEP,
            head,
            *src_line,
            *( [f"* 상태: {badge(c.step)} · 타겟 예산 {c.target_budget:,}원"] if c.step else [] ),
            *_holding_lines(c),
            f"* 점수: {_score_formula(c)}",
            f"* 주문 상태: 접수됨 · 아직 체결 확인 전 — {c.skip}",
        ]
        cap_line = _cond_cap_report_line(c)
        if cap_line:
            lines.append(cap_line)
        lines.extend(_buy_explain_lines(c))
        return lines
    if c.maxed:
        cap = max(1, int(c.buy_step_cap or MAX_STEP))
        reason = f"{cap}차 분할 매수 완료 — 추가 매수 차단"
        if c.step >= MAX_STEP and c.holding_krw > SMALL_HOLDING_KRW:
            reason = (
                f"기본 {MAX_STEP}차 완료 · 평가 {c.holding_krw:,}원 > "
                f"{SMALL_HOLDING_KRW // 10_000}만원 — 추가 매수 차단"
            )
        return [
            SEP,
            head,
            *src_line,
            f"* 상태: {badge(c.step or cap, max_step=cap)} (MAX 비중 도달)",
            f"* 이번 실행: 추가 매수 없음 — {reason}",
            *_holding_lines(c),
            f"* 점수: {_score_formula(c)}",
        ]
    progress = [f"* 상태: {badge(c.step)} · 타겟 예산 {c.target_budget:,}원"] if c.step else []
    if c.error:
        return [
            SEP,
            head,
            *src_line,
            *progress,
            *_holding_lines(c),
            f"* 점수: {_score_formula(c)}",
            f"* 이번 실행: 주문 실패 — {c.error}",
        ]
    if c.weight_locked and c.adding:
        head = head.replace(c.label, "추매 차단 (비중 한도)")
    lines = [
        SEP,
        head,
        *src_line,
        *progress,
        *_holding_lines(c),
        f"* 점수: {_score_formula(c)}",
        f"* 미주문: 이번 실행 주문 없음 — {c.skip or '사유 없음'}",
        *format_buy_amount_reason(c),
    ]
    cap_line = _cond_cap_report_line(c)
    if cap_line:
        lines.append(cap_line)
    lines.extend(_buy_explain_lines(c))
    if c.note and "손익비" in c.note:
        lines.append(c.note)
    return lines


def panic_report_lines(result: AutoBuyResult, title: str) -> list[str]:
    from trading.report_format import SEP

    panic_markets = [m for m in result.markets.values() if m.panic]
    if result.panic_mode == "block" or not panic_markets:
        return []
    lines = ["", SEP, f"[패닉 추매 검토 — {title}]", SEP]
    lines += review_lines(result.panic_items, result.panic_mode, panic_markets, title=title)
    if result.panic_mode == "approve" and result.panic_items and result.panic_pending is None:
        if any(i.buy.can_buy for i in result.panic_items):
            lines.append("* 승인 대기 없음 (장 시간 외이거나 남은 예산 없음)")
    return lines


def format_report(result: AutoBuyResult) -> str:
    from trading.report_format import SEP, section_title
    from trading.total_score import weights_text
    from utils.account import get_trading_mode_label

    ordered = [c for c in result.ranked if c.ordered]
    failed = [c for c in result.ranked if c.error]
    bought_today = [c for c in result.ranked if already_bought_today(c)]
    pending_buys = [c for c in result.ranked if pending_buy_wait(c)]
    if ordered:
        title = f"자동 매수 실행 완료 (Auto Buy {MAX_STEP}분할)"
    elif failed:
        title = "자동 매수 주문 실패 (Auto Buy)"
    elif bought_today:
        title = "자동 매수 없음 · 오늘 산 종목은 추가 주문 없음 (Auto Buy)"
    elif pending_buys:
        title = "자동 매수 주문 접수 · 체결 확인 전 (Auto Buy)"
    else:
        title = "자동 매수 없음 (Auto Buy)"
    spent = result.spent
    lines = [
        *market_panel_lines(result.markets, "buy"),
        "",
        *section_title(1, title),
        f"* 계좌: {get_trading_mode_label()} · {condition_label(result.cond_seq)} · {result.run_at:%m/%d %H:%M}",
        f"* 설정 예산: {result.budget:,}원",
        f"* 최종 집행: {spent:,}원 (잔액: {result.budget - spent:,}원)",
    ]
    if result.budget_fit_note:
        lines.append(f"* {result.budget_fit_note}")
    if result.max_deposit_mode:
        lines.append("* 예산 모드: 최대 예수금 (3분할 · 같은 종목 하루 1회 · 총점 70점 초과는 오전·오후 각 1회)")
    if result.signal_age_sec or result.signal_stale:
        age_bit = f"신호연령 {result.signal_age_sec}s"
        if result.signal_stale:
            age_bit += " · STALE"
        lines.append(f"* {age_bit}")
    if result.crowd_summary:
        lines.append(f"* {result.crowd_summary}")
    if result.portfolio is not None:
        p = result.portfolio
        lines.append(
            f"* 비중 한도: 자산 {p.total_assets:,}원 x {MAX_WEIGHT_PCT}% = 종목당 최대 {p.weight_cap:,}원"
        )
    # 집행액이 예산 대비 현저히 작을 때 체인 안내 (비중→분할/전액→1R)
    if result.budget > 0 and spent > 0 and spent < result.budget * 0.1:
        weight_cap = int(getattr(result.portfolio, "weight_cap", 0) or 0) if result.portfolio else 0
        if result.max_deposit_mode:
            split_bit = f"최대예수금 {MAX_STEP}분할 1차≈1/{MAX_STEP}"
        else:
            split_bit = f"{MAX_STEP}분할 1차≈1/{MAX_STEP}"
        chain = f"* 집행 축소 경로: 종목당 비중≤{MAX_WEIGHT_PCT}%"
        if weight_cap > 0:
            chain += f"(≈{weight_cap:,}원)"
        chain += f" → {split_bit} → 1R·시황·진입필터"
        lines.append(chain)
    if result.blocked_all:
        lines.append(f"> 전면 차단: {result.blocked_all}")
        return "\n".join(lines + panic_report_lines(result, "보유 종목"))
    target = f"* 매수 대상: {len(result.ranked)}종목 ({result.min_score}점↑) · 주문 접수 {len(ordered)}"
    if failed:
        target += f" / 실패 {len(failed)}"
    if bought_today:
        target += f" · 금일 매수 후 추가 미주문 {len(bought_today)}"
    if pending_buys:
        target += f" · 주문 접수 후 체결 대기 {len(pending_buys)}"
    lines.append(target)
    skip_summary = summarize_skips(result.ranked)
    if skip_summary:
        lines.append(f"* 미주문 요약: {skip_summary}")
    if bought_today and not ordered:
        lines.append("> 오늘 이미 산 종목은 이번 실행에서 추가 주문하지 않았습니다. 다음 회차는 종목별 금일 결과에 있습니다.")
    if result.gemini_gate_summary:
        lines.append(f"* AI 매수 게이트: {result.gemini_gate_summary}")
    if result.tranche_gate_summary:
        lines.append(f"* AI 분할회차: {result.tranche_gate_summary}")
    if result.timing_gate_summary:
        lines.append(f"* AI 고득점타이밍: {result.timing_gate_summary}")
    if result.scale_in_gate_summary:
        lines.append(f"* AI 추매게이트: {result.scale_in_gate_summary}")
    if result.basket_gate_summary:
        lines.append(f"* AI 바스켓게이트: {result.basket_gate_summary}")
    for bl in (result.basket_gate_lines or [])[:4]:
        if bl and bl not in (result.basket_gate_summary or ""):
            lines.append(f"  - {bl}")
    if result.risk_sizing_report:
        lines += ["", result.risk_sizing_report]
    if result.vi_guard_report:
        lines += ["", result.vi_guard_report]
    if result.compound_soften_summary:
        lines += ["", result.compound_soften_summary]
    if result.sizing_cap_summary:
        lines += ["", result.sizing_cap_summary]
    cap_report = result.condition_amount_cap_report or format_condition_amount_cap_report(
        result.ranked, result.budget, result.portfolio
    )
    if cap_report:
        lines += ["", cap_report]
    anti = format_anti_overfilter_summary(result.ranked)
    if anti:
        lines += ["", anti]
    if not ordered and result.ranked:
        tip = skip_tip(result)
        if tip:
            lines.append(f"> {tip}")
    lines.append(
        f"* 평가 비중: {weights_text()}"
        + (" + AI 뉴스" if result.news else "")
    )
    if result.max_deposit_mode:
        lines.append(
            f"* 분할 매수: 최대예수금 모드 — 타겟 예산의 1/{MAX_STEP}씩 · "
            f"같은 종목은 하루 1회 · 총점 70점 초과는 오전·오후 각 1회 · 다음 회차는 다음 거래일"
        )
    else:
        lines.append(
            f"* 분할 매수: 타겟 예산의 1/{MAX_STEP}씩 · 체결 확인 후 단계 진행 · "
            f"{MAX_STEP}/{MAX_STEP} 완료 후 평가≤{SMALL_HOLDING_KRW // 10_000}만원이면 "
            f"최대 {EXTENDED_BUY_MAX_STEP}회까지 추가 · 그 외 차단"
        )
    if result.news_blocked:
        lines.append(f"* 악재 제외 {len(result.news_blocked)}종목: {' / '.join(result.news_blocked)}")
    if not result.ranked:
        top = ", ".join(f"{n} {s}점" for n, s in result.top_scores) or "채점 종목 없음"
        lines.append(f"> {result.min_score}점 이상 없음 (채점 {result.screened}종목, 상위: {top})")
        return "\n".join(lines + panic_report_lines(result, "추천 종목"))

    lines += ["", SEP, "[주문·후보 상세]", SEP]
    for c in result.ranked[:REPORT_MAX_RANKS]:
        lines += _rank_lines(c)
    if len(result.ranked) > REPORT_MAX_RANKS:
        lines.append(f"> 외 {len(result.ranked) - REPORT_MAX_RANKS}종목 생략")
    lines += panic_report_lines(result, "추천 종목")

    if any("장종료" in c.error or "장마감" in c.error for c in failed):
        start, end = get_market_hours()
        lines += [
            "",
            SEP,
            "[시스템 안내]",
            SEP,
            f"* 거래소 장 종료로 주문 거부. mkhr({start}~{end}) 통과여도 "
            "모의투자는 정규장(09:00~15:30)만 접수됩니다.",
        ]
    if ordered:
        lines += [
            "",
            SEP,
            "[시스템 판정]",
            SEP,
            "* 순위: 총점 -> 수급 -> 20일 평균 거래대금",
            f"* 자동 청산: {auto_stop.POLL_INTERVAL_SEC}초 주기 · "
            f"하한선(-{float(get_exit_policy().get('hard_floor_pct', 8)):g}%) 즉시 · "
            "손절 60초 확인 · 1/2차 익절 후 트레일링",
        ]
    return "\n".join(lines)
