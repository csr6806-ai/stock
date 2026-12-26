"""auto sell — 듀얼 트랙(익절·위험) 매도 진단 → 사용자 승인(y) → 시장가 매도.

  1단계 run_diagnosis : KOSPI·KOSDAQ 시황(market_analyzer)을 먼저 한 번 조회하고,
                        보유 종목(또는 지정 종목)마다 잔고 행을 시세(ka10001)와 대조(불일치 시 건너뜀)한 뒤
                        익절·위험 트랙 점수 산출 (소속 시장 Bear·Panic 이면 위험 가산, 종목 사이 0.3초).
                        news 옵션이면 진단 전에 보유 종목 AI 뉴스·공시를 한 번에 분석해 악재 점수를 위험 트랙에 가산.
                        점수별 누적 매도 목표: 70점↑·절대 손절 3/3(전량) · 60~69점(또는 섹터 동반 하락 상한) 2/3 · 50~59점 1/3
                        손실 구간(수익률 −3%↓ + 위험 50점↑)은 2/3, 시간 손절(5영업일↑·+1% 미만·MA20 아래)은 비중 축소
                        정기 진단: telegram/exit_scheduler.py 가 auto_sell.schedule(09:15·10:30·13:30·14:50)에 자동 실행
                        3분할 매도(fractional_manager): 1차 매도 직전 보유 수량(기준)의 목표 비율까지 중 아직 안 판 만큼만 매도
                        (이미 목표만큼 팔았으면 추가 매도 없음 · 3/3 은 잔량 전부) · 분할 매도 체결 대기 종목은 제외
                        매도 대상이 있고 장 시간이면 pending_sell_orders 에 저장
                        (confirm_timeout_sec, 기본 5분 안에 승인 없으면 자동 취소)
  2단계 execute_pending : 대기 큐를 한 번만 꺼내 장 시간·보유 수량 재확인 → 시장가 매도(주문 간 0.3초).
                        주문 전 자동 손절 감시 큐에서 빼 이중 매도를 막고 실패 시 되돌린다.
                        주문 후 ka10076 체결 내역으로 체결가·수량 확인.
                        접수 주문은 fractional_manager 에 체결 대기로 등록 → 체결 확인 후 sell_step 반영,
                        전량(3/3) 체결이면 분할 상태 초기화.
대기 큐는 메모리에만 두므로 만료·취소·프로그램 재시작 시 사라진다.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from api.ka10076 import fn_ka10076
from api.kt10001 import fn_kt10001
from trading import auto_stop
from trading.ai_news_analyzer import NewsScore, analyze_news
from trading.auto_buy import market_closed_reason
from trading.expert_review import SIDE_SELL as REVIEW_SELL
from trading.expert_review import ReviewItem, ReviewResult, review_orders
from trading.fractional_manager import MAX_STEP, SIDE_SELL, SellPlan, manager as fractional, sell_plan
from trading.market_analyzer import MarketStatus, get_market_status, stock_market
from trading.portfolio_manager import get_portfolio, try_portfolio
from trading.portfolio_risk import RebalancePlan, risk_manager
from trading.recm_sell_scoring import WATCH, SellOpportunity, apply_event_exit, evaluate_sell_opportunity
from utils.formatters import abs_int
from utils.holding_integrity import verify_holding
from utils.settings import get_auto_sell_settings
from utils.stock_blacklist import trade_block_reason

ANALYZE_INTERVAL_SEC = 0.3  # 키움 조회 TR 초당 5회 제한
ORDER_INTERVAL_SEC = 0.3
FILL_CHECK_SEC = 2.0
FILL_CHECK_TRIES = 3
STRATEGY_TAG = "auto_sell"


class AutoSellError(Exception):
    """실행을 취소해야 하는 사유 (사용자 안내 문구)."""


@dataclass
class Holding:
    code: str
    name: str
    qty: int
    price: int
    avg_price: int

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})" if self.name else self.code


@dataclass
class PendingSell:
    code: str
    name: str
    qty: int
    avg_price: int
    price: int
    score: int
    sell_type: str
    thirds: int = 3  # 점수 판정 매도 회차 수 (3 = 전량)
    held_qty: int = 0
    step_from: int = 0  # 체결 확인된 분할 매도 단계
    step_to: int = MAX_STEP  # 이번 주문 체결 시 단계
    base_qty: int = 0  # 분할 매도 기준 수량
    kind: str = ""  # "rebalance" = 시황 연동 현금 비중 리밸런싱 (분할 단계와 무관한 금액 기준 매도)
    orig_qty: int = 0  # Gemini 조정 전 수량 (0 = 미조정)
    gemini_note: str = ""  # CAUTION/REJECT 반영 메모
    y_excluded: bool = False  # strict REJECT — y 전체승인에서 제외, 번호 선택만
    rank_note: str = ""  # AG6 긴급도 순위 근거
    urgency_tier: int = 4  # A4 결정론적 티어 (0=최우선)
    escalate: bool = False  # deferred 갭 하락 긴급 상향 → 정렬 최상위
    queued_at: str = ""  # ISO — 유예·진단 시각 (신선도 age_sec)
    plan_ref_price: float = 0.0  # 유예 스냅샷 계획가 (0이면 price)

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})"

    @property
    def full(self) -> bool:
        return self.step_to >= MAX_STEP or self.qty >= self.held_qty

    @property
    def mode(self) -> str:
        if self.kind == KIND_REBALANCE:
            return "리밸런싱 전량" if self.qty >= self.held_qty else "리밸런싱 일부"
        if self.full:
            return f"전량({MAX_STEP}/{MAX_STEP})" if not self.step_from else f"잔량 전부(누적 {self.step_from}/{MAX_STEP}→{MAX_STEP}/{MAX_STEP})"
        if self.step_from:
            return f"{self.step_to}차(누적 {self.step_from}/{MAX_STEP}→{self.step_to}/{MAX_STEP})"
        return f"1차(누적 {self.step_to}/{MAX_STEP})"

    @property
    def icon(self) -> str:
        if self.kind == KIND_REBALANCE:
            return "[REBAL]"
        return SELL_ICONS[3 if self.full else min(self.thirds, 2)]


SELL_ICONS = {3: "[FULL]", 2: "[2/3]", 1: "[1/3]"}
KIND_REBALANCE = "rebalance"


def plan_for(h: Holding, opp: SellOpportunity) -> SellPlan:
    """점수 판정 누적 목표(sell_thirds/MAX_STEP)까지 저장된 분할 매도 진행률을 뺀 이번 매도 계획."""
    return sell_plan(h.qty, fractional.get(h.code), opp.sell_thirds)


def urgency_tier(p: PendingSell) -> int:
    """매도 긴급 티어. 0=최우선 … 4=후순위.

    escalate(갭 하락 유예 상향) · 0 절대/악재/최후 손절 · 1 최종 익절 · 2 전량·위험 손절 · 3 리밸런스 · 4 비중 축소 등
    """
    if getattr(p, "escalate", False):
        return 0
    st = p.sell_type or ""
    if any(k in st for k in ("절대 손절", "개별 악재", "최후 손절")):
        return 0
    if "최종 익절" in st:
        return 1
    if p.kind == KIND_REBALANCE:
        return 3
    if p.full or p.thirds >= 3 or "위험 손절" in st or "전량" in st or "강력" in st:
        return 2
    return 4


def _pnl_pct(p: PendingSell) -> float:
    if not p.avg_price:
        return 0.0
    return (p.price / p.avg_price - 1.0) * 100


def sort_pending_urgency(pending: list[PendingSell]) -> list[PendingSell]:
    """결정론적 긴급 정렬 (stable). escalate 최상위 · 같은 티어 안에서는 수익률 낮은 순."""
    indexed = list(enumerate(pending))
    for _, p in indexed:
        p.urgency_tier = urgency_tier(p)
    indexed.sort(
        key=lambda t: (
            0 if getattr(t[1], "escalate", False) else 1,
            t[1].urgency_tier,
            _pnl_pct(t[1]),
            t[0],
        )
    )
    return [p for _, p in indexed]


@dataclass
class SellBudgetSlice:
    """잔여 예산 분할 슬라이싱 1건."""

    code: str
    name: str
    orig_qty: int
    kept_qty: int
    deferred_qty: int

    @property
    def label(self) -> str:
        return f"{self.name}({self.code})" if self.name else self.code


@dataclass
class SellBudgetGateResult:
    kept: list[PendingSell]
    deferred: list[PendingSell]
    used_pct: float
    cap_pct: float
    exempt_n: int = 0
    slices: list[SellBudgetSlice] = field(default_factory=list)


def apply_sell_pending_budget(
    pending: list[PendingSell],
    holdings: list[Holding] | None = None,
    *,
    equity: float | None = None,
    cap_pct: float | None = None,
) -> tuple[list[PendingSell], list[PendingSell], float, float]:
    """A15: 긴급 티어 예외 · 후순위 잔여 예산 분할. returns (kept, deferred, used_pct, cap)."""
    detail = apply_sell_pending_budget_detail(pending, holdings, equity=equity, cap_pct=cap_pct)
    return detail.kept, detail.deferred, detail.used_pct, detail.cap_pct


def apply_sell_pending_budget_detail(
    pending: list[PendingSell],
    holdings: list[Holding] | None = None,
    *,
    equity: float | None = None,
    cap_pct: float | None = None,
) -> SellBudgetGateResult:
    """매도 예산 게이트 상세(예외·분할 슬라이스 메타 포함)."""
    from dataclasses import replace

    cfg = get_auto_sell_settings()
    if not bool(cfg.get("sell_budget_gate", True)):
        return SellBudgetGateResult(list(pending), [], 0.0, 0.0)
    if cap_pct is None:
        try:
            raw_cap = float(cfg.get("sell_budget_pct", 35))
        except (TypeError, ValueError):
            raw_cap = 35.0
        # 0~1 소수면 % 로 환산 (프롬프트 0.35 ↔ 설정 35)
        cap_pct = raw_cap * 100.0 if 0 < raw_cap < 1.0 else raw_cap
    cap = max(0.0, float(cap_pct))
    try:
        exempt_max = int(cfg.get("sell_budget_exempt_max_tier", 0))
    except (TypeError, ValueError):
        exempt_max = 0
    emergency_bypass = bool(cfg.get("sell_budget_emergency_bypass", True))
    partial_slice = bool(cfg.get("sell_budget_partial_slice", True))
    try:
        min_slice = max(1, int(cfg.get("sell_budget_min_slice_qty", 1)))
    except (TypeError, ValueError):
        min_slice = 1

    if equity is None:
        equity = 0.0
        for h in holdings or []:
            px = int(getattr(h, "price", 0) or 0)
            qty = int(getattr(h, "qty", 0) or 0)
            if px > 0 and qty > 0:
                equity += px * qty
        if equity <= 0:
            for p in pending:
                if p.price > 0 and p.held_qty > 0:
                    equity += p.price * p.held_qty
    if equity <= 0 or cap <= 0:
        print(
            f"[auto_sell] sell_budget fail-safe bypass equity={equity} cap={cap}",
            flush=True,
        )
        return SellBudgetGateResult(list(pending), [], 0.0, cap)

    # 긴급도 미설정분 보정 · 정렬 보장
    ordered = sort_pending_urgency(list(pending))
    kept: list[PendingSell] = []
    deferred: list[PendingSell] = []
    slices: list[SellBudgetSlice] = []
    used = 0.0
    exempt_n = 0

    for p in ordered:
        notional = max(0, int(p.qty)) * max(0, int(p.price))
        cost_pct = notional / equity * 100.0 if equity > 0 else 0.0
        tier = urgency_tier(p)
        p.urgency_tier = tier
        is_p0 = tier <= 0 or bool(getattr(p, "escalate", False))

        # P0 긴급: sell_budget_emergency_bypass 또는 exempt_max_tier 로 우회 · used 반영
        if (emergency_bypass and is_p0) or (tier <= exempt_max):
            kept.append(p)
            used += cost_pct
            exempt_n += 1
            continue

        if used + cost_pct <= cap + 1e-9:
            kept.append(p)
            used += cost_pct
            continue

        remain_pct = max(0.0, cap - used)
        if partial_slice and remain_pct > 1e-9 and int(p.price) > 0:
            slice_qty = int(equity * remain_pct / 100.0 // int(p.price))
            if min_slice <= slice_qty < int(p.qty):
                kept_p = replace(p, qty=slice_qty, orig_qty=p.orig_qty or p.qty)
                def_p = replace(p, qty=int(p.qty) - slice_qty)
                kept.append(kept_p)
                deferred.append(def_p)
                used += slice_qty * int(p.price) / equity * 100.0
                slices.append(
                    SellBudgetSlice(p.code, p.name, int(p.qty), slice_qty, int(p.qty) - slice_qty)
                )
                try:
                    from trading.deferred_sell import record_defer_outcome

                    record_defer_outcome(
                        status="budget_deferred",
                        code=def_p.code,
                        name=def_p.name or "",
                        plan_ref_price=int(getattr(def_p, "plan_ref_price", 0) or def_p.price or 0),
                        current_price=int(def_p.price or 0),
                        priority="P2_REBALANCE" if def_p.kind == KIND_REBALANCE else "P1_NORMAL",
                        reason=def_p.sell_type or "",
                        detail=f"부분 분할 이연 {def_p.qty}주 · 매도 상한 {cap:g}%",
                        budget_blocked_krw=float(def_p.qty) * float(def_p.price or 0),
                        qty=int(def_p.qty),
                    )
                except Exception:
                    pass
                print(
                    f"[auto_sell] budget slice {p.code} {p.qty}->{slice_qty}주 "
                    f"used={used:.1f}/{cap:g}%",
                    flush=True,
                )
                continue

        deferred.append(p)
        try:
            from trading.deferred_sell import record_defer_outcome

            record_defer_outcome(
                status="budget_deferred",
                code=p.code,
                name=p.name or "",
                plan_ref_price=int(getattr(p, "plan_ref_price", 0) or p.price or 0),
                current_price=int(p.price or 0),
                priority="P2_REBALANCE" if p.kind == KIND_REBALANCE else "P1_NORMAL",
                reason=p.sell_type or "",
                detail=(
                    f"매도 상한 {cap:g}% 중 {used:.1f}% 사용, "
                    f"이 종목 필요 {cost_pct:.1f}% → 한도 초과 보류 "
                    f"(약 {float(notional):,.0f}원) "
                    f"[used={used:.1f}/{cap:g}% need={cost_pct:.1f}%]"
                ),
                budget_blocked_krw=float(notional),
            )
        except Exception:
            pass
        print(
            f"[auto_sell] budget defer {p.code} need={cost_pct:.1f}% used={used:.1f}/{cap:g}%",
            flush=True,
        )
    return SellBudgetGateResult(kept, deferred, used, cap, exempt_n, slices)


def format_sell_budget_gate_report(detail: SellBudgetGateResult) -> str:
    """매도 예산 게이트 텔레그램 요약 (이모지 없음)."""
    lines = [
        "====================",
        "[1] 매도 예산 게이트 및 긴급 손절 우선집행",
        f"* 총 평가자산 대비 매도 예정: {detail.used_pct:.1f}% (상한 {detail.cap_pct:.1f}%)",
        f"* 긴급 손절 예외 통과: {detail.exempt_n}건 (절대/최후 손절 우선 집행)",
    ]
    if detail.slices:
        for s in detail.slices[:8]:
            lines.append(
                f"- 잔여 예산 분할 매도: {s.label} {s.orig_qty}주 -> {s.kept_qty}주 실행 / {s.deferred_qty}주 이연"
            )
    else:
        lines.append("- 잔여 예산 분할 매도: 없음")
    if detail.deferred:
        codes = ", ".join(f"{p.name or p.code}" for p in detail.deferred[:6])
        more = f" 외 {len(detail.deferred) - 6}건" if len(detail.deferred) > 6 else ""
        lines.append(f"* 전량 이연: {len(detail.deferred)}건 ({codes}{more})")
    lines += [
        "> 요약: 긴급 손절 차단 방지 및 잔여 매도 예산 분할 적용 완료",
        "====================",
    ]
    return "\n".join(lines)


def apply_review_to_pending(
    pending: list[PendingSell], review: ReviewResult | None, mode: str
) -> tuple[list[PendingSell], list[PendingSell]]:
    """Gemini 검토 반영. returns (유지 pending, soft로 제외된 목록).

    display: 변경 없음 · soft: CAUTION 수량 1/2 · REJECT 제외 · strict: REJECT 는 y_excluded.
    review SKIP/없음 → 변경 없음(fail-open).
    """
    mode = (mode or "soft").strip().lower()
    if mode not in ("display", "soft", "strict") or review is None or review.skipped:
        return list(pending), []
    kept: list[PendingSell] = []
    excluded: list[PendingSell] = []
    for p in pending:
        v = review.verdicts.get(p.code)
        if v is None:
            kept.append(p)
            continue
        verdict = (v.verdict or "").upper()
        if verdict == "CAUTION" and mode in ("soft", "strict"):
            if p.orig_qty <= 0:
                p.orig_qty = p.qty
            new_qty = max(1, p.qty // 2)
            if new_qty < p.qty:
                p.gemini_note = f"AI CAUTION 수량 {p.orig_qty}→{new_qty}"
                p.qty = new_qty
                if p.qty >= p.held_qty:
                    p.step_to = MAX_STEP
            kept.append(p)
        elif verdict == "REJECT":
            p.gemini_note = f"AI REJECT ({v.summary or '보류'})"
            if mode == "soft":
                excluded.append(p)
            else:
                p.y_excluded = True
                kept.append(p)
        else:
            if verdict == "APPROVE":
                p.gemini_note = p.gemini_note or "AI APPROVE"
            kept.append(p)
    return kept, excluded


@dataclass
class DiagnosisResult:
    items: list[tuple[Holding, SellOpportunity]] = field(default_factory=list)
    pending: list[PendingSell] = field(default_factory=list)
    blocked: dict[str, str] = field(default_factory=dict)  # 매도 대상이지만 매매 차단된 종목
    satisfied: set[str] = field(default_factory=set)  # 누적 목표 비중까지 이미 매도된 종목 (추가 매도 없음)
    closed: str | None = None
    deferred_id: str | None = None  # 장외 진단 시 유예 저장 id (deferred_sell)
    markets: dict[str, MarketStatus] = field(default_factory=dict)
    timeout_sec: int = 300
    news: bool = False
    event_check: bool = False  # 재료 소멸(Sell on News) 점검 포함 여부
    review: ReviewResult | None = None  # 승인 대기 주문의 AI 전문가 그룹 검토
    gemini_excluded: list[PendingSell] = field(default_factory=list)  # soft REJECT 로 pending 제외
    rebalance: RebalancePlan | None = None  # 시황 연동 주식 비중 초과 시 리밸런싱 계획
    run_at: datetime = field(default_factory=datetime.now)
    budget_used_pct: float = 0.0  # A15
    budget_cap_pct: float = 0.0  # A15
    budget_deferred: list[PendingSell] = field(default_factory=list)  # A15
    budget_exempt_n: int = 0  # 긴급 티어 예산 예외 통과 건수
    budget_slices: list[SellBudgetSlice] = field(default_factory=list)
    budget_gate_report: str = ""  # format_sell_budget_gate_report 본문


@dataclass
class SellExecution:
    order: PendingSell
    qty: int = 0
    held_qty: int = 0
    ord_no: str = ""
    error: str = ""
    stop_registered: bool = False
    stop_kept_qty: int = 0  # 일부 매도 후 손절 감시를 이어가는 잔여 수량

    @property
    def remaining(self) -> int:
        return max(self.held_qty - self.qty, 0)
    fill_qty: int = 0
    fill_amount: int = 0
    pnl_recorded: bool = False

    @property
    def ok(self) -> bool:
        return bool(self.ord_no) and not self.error

    @property
    def fill_price(self) -> float:
        return self.fill_amount / self.fill_qty if self.fill_qty else 0.0


# ---------------------------------------------------------------------------
# pending_sell_orders (승인 대기 큐)
# ---------------------------------------------------------------------------

_pending_lock = threading.Lock()
_pending: list[PendingSell] = []
_pending_expires = 0.0
_pending_token = 0
_pending_timer: threading.Timer | None = None
_last_expired_at = 0.0


def _cancel_timer() -> None:
    global _pending_timer
    if _pending_timer is not None:
        _pending_timer.cancel()
        _pending_timer = None


def set_pending(
    orders: list[PendingSell], timeout_sec: int, on_expire: Callable[[list[PendingSell]], None] | None = None
) -> None:
    """대기 큐 교체. timeout_sec 안에 take_pending 되지 않으면 비우고 on_expire 호출."""
    global _pending, _pending_expires, _pending_token, _pending_timer
    with _pending_lock:
        _cancel_timer()
        _pending = list(orders)
        _pending_expires = time.time() + timeout_sec
        _pending_token += 1
        timer = threading.Timer(timeout_sec, _expire, args=(_pending_token, on_expire))
        timer.daemon = True
        _pending_timer = timer
        timer.start()


def _expire(token: int, on_expire: Callable[[list[PendingSell]], None] | None) -> None:
    global _pending, _last_expired_at
    with _pending_lock:
        if token != _pending_token or not _pending:
            return
        orders, _pending = _pending, []
        _last_expired_at = time.time()
    if on_expire:
        on_expire(orders)


def has_pending() -> bool:
    with _pending_lock:
        return bool(_pending) and time.time() < _pending_expires


def recently_expired(within_sec: float = 600) -> bool:
    with _pending_lock:
        return not _pending and _last_expired_at > 0 and time.time() - _last_expired_at < within_sec


def take_pending() -> list[PendingSell] | None:
    """승인 시 한 번만 꺼낸다. 비었거나 만료됐으면 None."""
    global _pending
    with _pending_lock:
        if not _pending or time.time() >= _pending_expires:
            return None
        orders, _pending = _pending, []
        _cancel_timer()
        return orders


def clear_pending() -> list[PendingSell]:
    global _pending
    with _pending_lock:
        orders, _pending = _pending, []
        _cancel_timer()
        return orders


# ---------------------------------------------------------------------------
# 1단계: 진단
# ---------------------------------------------------------------------------


def fetch_holdings(host: str) -> list[Holding]:
    """최신 잔고 (portfolio_manager 캐시도 함께 갱신 — 진단 중 비중 계산은 같은 스냅샷을 쓴다)."""
    try:
        portfolio = get_portfolio(host, refresh=True)
    except Exception as exc:
        raise AutoSellError(f"보유 종목 조회 실패: {exc}") from exc
    return [Holding(p.code, p.name, p.qty, p.price, p.avg_price) for p in portfolio.positions.values()]


def _verified_opportunity(
    host: str, h: Holding, markets: dict[str, MarketStatus], news: NewsScore | None = None
) -> SellOpportunity:
    """잔고 행을 시세와 대조한 뒤 평가. 불일치면 평가 없이 Data Integrity Error 로 진단 보류."""
    mismatch = verify_holding(host, h.code, h.name, h.price)
    if mismatch:
        print(f"[auto_sell] Data Integrity Error {h.label}: {mismatch}", flush=True)
        return SellOpportunity(h.code, h.name, h.price, h.avg_price, error=mismatch, data_error=True)
    market = markets.get(stock_market(host, h.code))
    portfolio = try_portfolio(host)
    weight = portfolio.weight_bp(h.code) if portfolio else None
    return evaluate_sell_opportunity(
        host, h.code, name=h.name, avg_price=h.avg_price, price=h.price, market=market, weight_bp=weight, news=news
    )


async def _diagnose(
    host: str,
    holdings: list[Holding],
    progress: Callable[[str], None] | None,
    markets: dict[str, MarketStatus] | None = None,
    news: dict[str, NewsScore] | None = None,
) -> list[tuple[Holding, SellOpportunity]]:
    out = []
    for idx, h in enumerate(holdings):
        if idx:
            await asyncio.sleep(ANALYZE_INTERVAL_SEC)
        opp = await asyncio.to_thread(_verified_opportunity, host, h, markets or {}, (news or {}).get(h.code))
        out.append((h, opp))
        if progress and idx + 1 < len(holdings) and (idx + 1) % 5 == 0:
            progress(f"[auto sell] {idx + 1}/{len(holdings)} 종목 진단 완료")
    return out


def run_diagnosis(
    host: str,
    code: str | None = None,
    progress: Callable[[str], None] | None = None,
    on_expire: Callable[[list[PendingSell]], None] | None = None,
    *,
    news: bool = False,
    codes: set[str] | None = None,
    event_check: bool = False,
) -> DiagnosisResult:
    """codes: 진단 대상을 이 종목 집합 중 보유 종목으로 한정 (watch sell — 관심종목).
    event_check: 보유 종목 재료 일정을 점검해 재료 소멸이면 최소 1/3 비중 축소 (news 옵션이면 항상 포함).
    news=False 면 AI 분석 결과는 재료 소멸 판정에만 쓰고 악재 점수를 위험 트랙에 더하지 않는다."""
    event_check = event_check or news
    result = DiagnosisResult(
        timeout_sec=get_auto_sell_settings()["confirm_timeout_sec"], news=news, event_check=event_check
    )
    holdings = fetch_holdings(host)
    fractional.reconcile({h.code for h in holdings})
    if code:
        holdings = [h for h in holdings if h.code == code]
        if not holdings:
            raise AutoSellError(f"보유하지 않은 종목입니다: {code}")
    if codes is not None:
        holdings = [h for h in holdings if h.code in codes]
        if not holdings:
            raise AutoSellError("보유 중인 관심종목이 없습니다. (watch list 로 관심종목 확인)")
    if not holdings:
        raise AutoSellError("보유 중인 종목이 없습니다.")

    clear_pending()
    result.markets = get_market_status(host)
    news_scores: dict[str, NewsScore] = {}
    if event_check:
        if progress:
            what = "AI 뉴스·공시·재료 일정" if news else "재료 일정(Sell on News)"
            progress(f"[auto sell] {what} 분석 중 ({len(holdings)}종목, 최대 약 2분)")
        news_scores = analyze_news([(h.code, h.name) for h in holdings])
    result.items = asyncio.run(_diagnose(host, holdings, progress, result.markets, news_scores if news else None))
    if event_check:
        for h, opp in result.items:
            apply_event_exit(opp, news_scores.get(h.code))
    for h, opp in result.items:
        if opp.verdict not in ("매도 강력 권장", "비중 축소"):
            continue
        state = fractional.get(h.code)
        blocked = trade_block_reason(h.code) or (
            "분할 매도 주문 체결 대기 중 (auto frac 으로 확인)" if state and state.has_pending(SIDE_SELL) else ""
        )
        if blocked:
            result.blocked[h.code] = blocked
            continue
        thirds = opp.sell_thirds
        plan = sell_plan(h.qty, state, thirds)
        if plan.satisfied:
            result.satisfied.add(h.code)
            continue
        reduce_tag = "재료 소멸 비중 축소" if opp.event_exit and opp.top_score < WATCH else "비중 축소"
        pending_sell = PendingSell(
            h.code, opp.name, plan.qty, h.avg_price, opp.price, opp.top_score,
            opp.sell_type if thirds >= 3 else f"{reduce_tag} {plan.step_to}/{MAX_STEP}", thirds, h.qty,
            plan.step_from, plan.step_to, plan.base_qty,
        )
        pending_sell.plan_ref_price = float(h.price or opp.price or 0)
        result.pending.append(pending_sell)
    if code is None and codes is None:  # 계좌 전체 진단일 때만 현금 비중 리밸런싱
        _add_rebalance(host, result, holdings)
    from trading.signal_log import record_sell_decisions

    source = "watch_sell" if codes is not None else "auto_sell"
    record_sell_decisions(source, result)
    result.closed = market_closed_reason()
    if result.pending and not result.closed:
        if progress:
            progress(f"[auto sell] AI 전문가 그룹 검토 중 ({len(result.pending)}건)")
        result.review = review_orders(_review_items(result), context=_market_context(result.markets))
        mode = str(get_auto_sell_settings().get("gemini_action", "soft") or "soft").lower()
        result.pending, result.gemini_excluded = apply_review_to_pending(
            result.pending, result.review, mode
        )
        if result.pending:
            try:
                from trading.auto_gemini import rank_sell_pending

                result.pending = rank_sell_pending(result.pending, progress=progress)
            except Exception as exc:
                print(f"[auto_sell] sell-rank SKIP: {exc}", flush=True)
            if get_auto_sell_settings().get("urgency_sort", True):
                result.pending = sort_pending_urgency(result.pending)
            # A15: 긴급 티어 예외 · 후순위 잔여 예산 분할
            try:
                gate = apply_sell_pending_budget_detail(result.pending, holdings)
                result.pending = gate.kept
                result.budget_deferred = gate.deferred
                result.budget_used_pct = gate.used_pct
                result.budget_cap_pct = gate.cap_pct
                result.budget_exempt_n = gate.exempt_n
                result.budget_slices = list(gate.slices)
                if gate.cap_pct > 0 and (gate.exempt_n or gate.slices or gate.deferred or gate.kept):
                    result.budget_gate_report = format_sell_budget_gate_report(gate)
            except Exception as exc:
                print(f"[auto_sell] sell budget: {exc}", flush=True)
            if result.pending:
                set_pending(result.pending, result.timeout_sec, on_expire)  # 검토가 끝난 뒤 승인 시간을 잰다
    elif result.pending and result.closed:
        from trading.deferred_sell import save_deferred

        result.deferred_id = save_deferred(
            source=source,
            pending=result.pending,
            closed_reason=result.closed or "",
            codes=sorted(codes) if codes is not None else None,
        )
        if result.deferred_id and progress:
            progress(
                f"장외 진단 완료 · 장 개시 후 승인 대기 등록함 (defer id={result.deferred_id})"
            )
    return result


def _add_rebalance(host: str, result: DiagnosisResult, holdings: list[Holding]) -> None:
    """시황 연동 최대 주식 비중을 넘으면 수익률 하위 종목부터 순차 매도를 승인 목록 뒤에 추가.
    이미 점수 판정으로 매도 대기 중인 종목·금액은 초과액에서 빼고, 그 종목은 건너뛴다."""
    try:
        portfolio = get_portfolio(host)
    except Exception as exc:
        print(f"[auto_sell] 리밸런싱 계획 생략 (잔고 조회 실패): {exc}", flush=True)
        return
    selling = {p.code: p.qty * p.price for p in result.pending}
    score_by = {h.code: opp.top_score for h, opp in result.items}
    plan = risk_manager().plan_rebalance(
        portfolio, result.markets, already_selling=selling, score_by_code=score_by
    )
    result.rebalance = plan
    held = {h.code: h for h in holdings}
    for s in plan.sells:
        h = held.get(s.code)
        if h is None or s.code in result.blocked or trade_block_reason(s.code):
            continue
        state = fractional.get(s.code)
        if state and state.has_pending(SIDE_SELL):
            continue
        step = state.sell_step if state else 0
        reb = PendingSell(
            s.code, s.name, s.qty, h.avg_price, s.price, 0, s.reason, 1, h.qty,
            step, MAX_STEP if s.qty >= h.qty else step, (state.sell_base_qty if state else 0) or h.qty,
            kind=KIND_REBALANCE,
        )
        reb.plan_ref_price = float(h.price or s.price or 0)
        result.pending.append(reb)


def _market_context(markets: dict[str, MarketStatus]) -> str:
    return " · ".join(f"{m.kr_name} {m.state}({m.score:+d}, 당일 {m.change_pct:+.2f}%)" for m in markets.values())


def _review_items(result: DiagnosisResult) -> list[ReviewItem]:
    """승인 대기 매도 주문 → 전문가 그룹 검토 입력 (진단 점수·신호 근거)."""
    opps = {h.code: (h, opp) for h, opp in result.items}
    items = []
    for p in result.pending:
        if p.code not in opps:
            continue
        h, opp = opps[p.code]
        ret = f"{opp.return_pct:+.1f}%" if opp.return_pct is not None else "평단 없음"
        evidence = []
        if p.kind == KIND_REBALANCE and result.rebalance is not None:
            evidence.append(f"시황 연동 현금 비중 리밸런싱: {result.rebalance.headline} — 수익률 하위 종목부터 순차 매도")
        evidence += [
            f"판정 {opp.verdict} · 위험 트랙 {opp.risk_score}점 / 익절 트랙 {opp.profit_score}점 (매도 기준 70점)",
            f"수익률 {ret} · 현재가 {opp.price:,}원 · 평단 {h.avg_price:,}원 · 보유 {h.qty:,}주",
        ]
        signals = sorted((s for s in opp.signals if s.shown), key=lambda s: -s.points)
        evidence += [f"[{s.tag}] {s.text}" + (f" (+{s.points})" if s.points else "") for s in signals[:6]]
        if opp.sector_line:
            evidence.append(f"섹터: {opp.sector_line}")
        if opp.supply_line:
            evidence.append(f"수급 추이: {opp.supply_line}")
        if opp.event_exit:
            evidence.append(f"재료 소멸: {opp.event_exit}")
        items.append(ReviewItem(p.code, p.label, REVIEW_SELL, f"{p.mode} {p.qty:,}주 시장가 매도 — {p.sell_type}", evidence))
    return items


def pending_snapshot() -> list[PendingSell]:
    """승인 대기 목록 사본 (번호 선택 검증용). 비었거나 만료됐으면 빈 목록."""
    with _pending_lock:
        if not _pending or time.time() >= _pending_expires:
            return []
        return list(_pending)


# ---------------------------------------------------------------------------
# 2단계: 승인 후 매도
# ---------------------------------------------------------------------------


def _send_sell(host: str, ex: SellExecution) -> None:
    from trading.trade_log import register_order
    from utils.sell_cooldown import record_sell
    from utils.trade_strategy import strategy_scope

    code = ex.order.code
    entry = auto_stop.remove_stop(code)
    ex.stop_registered = entry is not None
    try:
        with strategy_scope(STRATEGY_TAG):
            result = fn_kt10001(host, code, ex.qty, fill_priority=True)
        rc = result.get("return_code") if isinstance(result, dict) else None
        if rc is None or str(rc).strip() == "":
            ex.error = "매도 실패: return_code 누락(비정상 응답)"
        elif str(rc).strip() != "0":
            ex.error = f"매도 실패: {result.get('return_msg', '알 수 없는 오류')}"
        else:
            ex.ord_no = str(result.get("ord_no") or "-")
    except Exception as exc:
        ex.error = f"매도 주문 오류: {exc}"
    if ex.error:
        if entry:
            auto_stop.restore_stop(entry)
        return
    if entry and ex.remaining:
        entry.qty = min(entry.qty, ex.remaining)
        auto_stop.restore_stop(entry)
        ex.stop_kept_qty = entry.qty
    o = ex.order
    register_order(
        code, "sell", strategy=STRATEGY_TAG, qty=ex.qty, stk_nm=o.name,
        reason=f"매도 진단 {o.sell_type} · 위험 {o.score}점 · 승인 후 시장가",
    )
    try:
        from trading.sell_followup import SellFollowupJob, schedule_sell_followup

        schedule_sell_followup(
            SellFollowupJob(
                host=host,
                stk_cd=code,
                stk_nm=o.name,
                ord_no=str(ex.ord_no or ""),
                ord_qty=ex.qty,
                strategy=STRATEGY_TAG,
            )
        )
    except Exception as exc:
        print(f"[auto_sell] sell_followup 등록 실패: {exc}", flush=True)
    fractional.register_sell(
        code, o.name, ex.ord_no, ex.qty,
        to_step=MAX_STEP if not ex.remaining else o.step_to,
        held_before=ex.held_qty, base_qty=o.base_qty, full=not ex.remaining,
    )
    record_sell(code)


async def _send_all(
    host: str, execs: list[SellExecution], on_fail: Callable[[SellExecution], None] | None
) -> None:
    sent = 0
    for ex in execs:
        if ex.error:
            continue
        if sent:
            await asyncio.sleep(ORDER_INTERVAL_SEC)
        await asyncio.to_thread(_send_sell, host, ex)
        sent += 1
        if ex.error and on_fail:
            on_fail(ex)


def _update_fills(host: str, execs: list[SellExecution]) -> None:
    for ex in execs:
        if not ex.ok or ex.fill_qty >= ex.qty:
            continue
        try:
            rows = fn_ka10076(host, stk_cd=ex.order.code, sell_tp="1").get("cntr") or []
        except Exception as exc:
            print(f"[auto_sell] {ex.order.code} 체결 조회 실패: {exc}", flush=True)
            continue
        target = ex.ord_no.lstrip("0")
        mine = [r for r in rows if str(r.get("ord_no", "")).lstrip("0") == target]
        ex.fill_qty = sum(abs_int(r.get("cntr_qty")) for r in mine)
        ex.fill_amount = sum(abs_int(r.get("cntr_qty")) * abs_int(r.get("cntr_pric")) for r in mine)
        if ex.fill_price > 0:
            _record_sell_pnl(ex)


def _record_sell_pnl(ex: SellExecution) -> None:
    """실체결가 우선으로 손익·연패를 1회 기록. 체결가 없으면 진단가로 폴백."""
    if ex.pnl_recorded or not ex.ok:
        return
    from trading.safety_guard import record_trade_result
    from utils.sell_cooldown import record_loss_sell

    o = ex.order
    if not o.avg_price:
        ex.pnl_recorded = True
        return
    px = ex.fill_price if ex.fill_price > 0 else float(o.price or 0)
    if px <= 0:
        return
    loss = px < o.avg_price
    if loss:
        record_loss_sell(o.code)
    record_trade_result(o.code, loss=loss)
    ex.pnl_recorded = True


def _is_profit_pending(p: PendingSell) -> bool:
    st = p.sell_type or ""
    if "손절" in st or "악재" in st:
        return False
    return "익절" in st


def freshness_invalidate(
    order: PendingSell,
    live_price: int,
    *,
    invalidate_pct: float,
) -> str:
    """A11: 진단가 대비 무효 사유(빈 문자열=유효). 손절계=반등, 익절계=되돌림."""
    snap = int(getattr(order, "plan_ref_price", 0) or order.price or 0)
    live = int(live_price or 0)
    if invalidate_pct <= 0 or snap <= 0 or live <= 0:
        return ""
    if _is_profit_pending(order):
        drop = (snap - live) / snap * 100.0
        if drop >= invalidate_pct:
            return f"익절 되돌림 {drop:.1f}%≥{invalidate_pct:g}% (진단 {snap:,}→{live:,})"
        return ""
    recovery = (live - snap) / snap * 100.0
    if recovery >= invalidate_pct:
        return f"위험/손절 반등 {recovery:.1f}%≥{invalidate_pct:g}% (진단 {snap:,}→{live:,})"
    return ""


def filter_pending_freshness(host: str, orders: list[PendingSell]) -> tuple[list[PendingSell], list[str]]:
    """실행 직전 live 시세 · 비대칭 신선도 재진단으로 무효/긴급 반영."""
    from trading.deferred_sell import (
        evaluate_deferred_item,
        infer_defer_reason,
        record_defer_outcome,
    )
    from utils.settings import get_auto_sell_settings

    cfg = get_auto_sell_settings()
    if not bool(cfg.get("execute_freshness", True)):
        return list(orders), []
    invalidate_pct = float(cfg.get("execute_invalidate_pct", cfg.get("defer_invalidate_pct", 2.5)))
    kept: list[PendingSell] = []
    notes: list[str] = []
    for o in orders:
        live = 0
        try:
            from api.ka10001 import fn_ka10001

            info = fn_ka10001(host, o.code)
            raw = str(info.get("cur_prc") or "").replace(",", "").strip().lstrip("+-")
            live = int(float(raw)) if raw else 0
        except Exception as exc:
            print(f"[auto_sell] freshness quote fail {o.code}: {exc}", flush=True)
            kept.append(o)  # fail-open
            continue
        plan = int(getattr(o, "plan_ref_price", 0) or o.price or 0)
        queued = str(getattr(o, "queued_at", "") or "") or datetime.now().isoformat(timespec="seconds")
        defer_reason = infer_defer_reason(o)
        ev = evaluate_deferred_item(
            plan_ref_price=plan,
            current_price=live,
            queued_ts=queued,
            reason=defer_reason,
            cfg=cfg,
        )
        if ev.action == "INVALIDATE_REBOUND":
            notes.append(f"{o.label}: {ev.detail}")
            record_defer_outcome(
                status="invalidated_rebound",
                code=o.code,
                name=o.name or "",
                plan_ref_price=plan,
                current_price=live,
                priority=ev.priority,
                reason=defer_reason,
                detail=ev.detail,
            )
            print(f"[auto_sell] freshness skip {o.code}: {ev.detail}", flush=True)
            continue
        if ev.action == "HOLD_CANCEL":
            notes.append(f"{o.label}: {ev.detail}")
            record_defer_outcome(
                status="hold_cancel",
                code=o.code,
                name=o.name or "",
                plan_ref_price=plan,
                current_price=live,
                priority=ev.priority,
                reason=defer_reason,
                detail=ev.detail,
            )
            continue
        if ev.action == "ESCALATE_SELL":
            o.escalate = True
            o.urgency_tier = 0
        # 레거시 대칭 무효화 보조 (익절 되돌림 등)
        legacy = freshness_invalidate(o, live, invalidate_pct=invalidate_pct)
        if legacy and ev.action not in ("ESCALATE_SELL", "EXECUTE_SELL"):
            notes.append(f"{o.label}: {legacy}")
            print(f"[auto_sell] freshness skip {o.code}: {legacy}", flush=True)
            continue
        if live > 0:
            o.price = live
        kept.append(o)
    return kept, notes


def execute_pending(
    host: str, orders: list[PendingSell], on_fail: Callable[[SellExecution], None] | None = None
) -> list[SellExecution]:
    """take_pending 으로 꺼낸 주문 실행. 장 시간 외면 AutoSellError (주문 없음).

    A11: execute_freshness 로 진단 대비 반등/되돌림 무효화.
    """
    closed = market_closed_reason()
    if closed:
        raise AutoSellError(f"{closed} 대기 매도를 취소했습니다.")
    orders, fresh_notes = filter_pending_freshness(host, orders)
    if any(bool(getattr(o, "escalate", False)) for o in orders):
        orders = sort_pending_urgency(orders)
    if fresh_notes:
        try:
            from telegram.tel_send import send_message

            send_message("매도 실행 freshness 스킵\n" + "\n".join(f"* {n}" for n in fresh_notes[:12]))
        except Exception as exc:
            print(f"[auto_sell] freshness TG: {exc}", flush=True)
    if not orders:
        return []
    held = {h.code: h for h in fetch_holdings(host)}
    execs = []
    for o in orders:
        ex = SellExecution(o)
        h = held.get(o.code)
        if h is None:
            ex.error = "보유 내역 없음 (이미 매도됐거나 체결 전) — 주문 안 함"
            if on_fail:
                on_fail(ex)
        else:
            ex.held_qty = h.qty
            ex.qty = min(o.qty, h.qty)
        execs.append(ex)
    asyncio.run(_send_all(host, execs, on_fail))
    for _ in range(FILL_CHECK_TRIES):
        if not any(ex.ok and ex.fill_qty < ex.qty for ex in execs):
            break
        time.sleep(FILL_CHECK_SEC)
        _update_fills(host, execs)
    for ex in execs:
        if ex.ok and not ex.pnl_recorded:
            _record_sell_pnl(ex)
    return execs
