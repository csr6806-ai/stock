"""포트폴리오 리스크 관리 — 섹터 과몰입(상관관계) 방지 + 시황 연동 최대 주식 비중 (Pre-trade Risk Check · 리밸런싱).

개별 종목 점수와 무관하게 계좌 전체 노출을 통제하는 상위 계층. 기준값은 settings portfolio_risk.

[데이터 소스]
  섹터  portfolio_manager.stock_sector — 키움 ka10099(종목정보 리스트) upName(업종명), 로컬 캐시라 추가 TR 없음.
        업종 미확인 종목(ETF·우선주 등)은 섹터 한도에서 제외.
  보유  portfolio_manager.get_portfolio (kt00004) — 비중은 모두 '평가금액 ÷ (평가금액 + D+2 예수금)'.
  시황  market_analyzer.get_market_status — KOSPI·KOSDAQ Market Score(−30~+30)·Panic 여부.

[섹터 한도] (주문 후 기준 · 이미 보유한 종목 추매는 종목 수를 늘리지 않음)
  Hard  동일 섹터 종목 수 > sector_max_count(3) 또는 섹터 비중 > sector_hard_pct(30%) → 매수 기각
  Soft  섹터 비중 > sector_soft_pct(20%) 또는 신규로 3번째 종목 진입 → 배정액 1/2
        섹터 비중 > sector_soft2_pct(25%) 또는 위 두 조건이 함께 → 배정액 1/3
        (축소한 금액으로 Hard 를 다시 검사)

[주식 비중 한도 — Dynamic Cash Sizing]
  시황 점수 = 보유 종목(+이번 주문) 평가금액으로 가중한 KOSPI·KOSDAQ Market Score
             (가중 대상이 없으면 두 시장 단순 평균)
  ≥ bull_min_score(20) → equity_bull_pct(100%) · > bear_max_score(−15) → 70% · 이하 또는 가중 대상 시장 Panic → 30%
  매수: 주문 후 주식 평가액 ≤ 총자산 × 한도. 여력이 주문보다 작으면 여력만큼 축소, 여력이 없으면 기각.

[리밸런싱 — plan_rebalance] 실행 흐름
  1) 시황 점수 → 한도 % → 목표 주식액 = 총자산 × 한도
  2) 초과액 = 주식 평가액 − 목표 − (이미 매도 대기 중인 금액). 총자산의 rebalance_min_excess_pct(2%) 이상이면 주식비중 트리밍
  3) 주식비중 초과가 미달이고 rebalance_sector_excess_enabled 이면 섹터별 sector_hard_pct 초과 트리밍
  4) 점수≥rebalance_protect_score 이고 수익률>rebalance_protect_return_pct 인 우량 보유는 제외
  5) 나머지: 점수 낮은 순 → 수익률 낮은 순 → 평가금 큰 순. 이미 매도 대기 종목 건너뜀
  6) 종목마다 매도 수량 = min(보유, ⌈남은 초과액 ÷ 현재가⌉) → 차감 (주문 없음)

[로그] logs/portfolio_risk.log (기각·축소 WARNING · 통과 INFO) + 콘솔.
       텔레그램에는 auto buy 리포트·수동 buy 응답·auto sell 승인 목록에 '[Risk]'·'[Market]' 사유가 표시된다.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from trading.portfolio_manager import Portfolio, Position, stock_market_code, stock_sector

ACTION_ALLOW = "ALLOW"
ACTION_SCALE = "SCALE"
ACTION_REJECT = "REJECT"
_LOG_FILE = Path(__file__).resolve().parent.parent / "logs" / "portfolio_risk.log"


def _build_logger() -> logging.Logger:
    logger = logging.getLogger("ai_stock.portfolio_risk")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(_LOG_FILE, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    except OSError as exc:
        print(f"[portfolio_risk] 로그 파일 열기 실패 (콘솔만 기록): {exc}", flush=True)
    return logger


_log = _build_logger()


def _emit(level: int, message: str) -> None:
    _log.log(level, message)
    print(f"[portfolio_risk] {message}", flush=True)


# ---------------------------------------------------------------------------
# 결과 타입
# ---------------------------------------------------------------------------


@dataclass
class ExposureLimit:
    score: float  # 가중 Market Score
    regime: str  # Bull / Neutral / Bear
    limit_pct: float
    panic: bool = False
    detail: str = ""

    @property
    def label(self) -> str:
        panic = " · Panic 포함" if self.panic else ""
        return f"{self.regime} (가중 시황 {self.score:+.1f}{panic}) → 주식 최대 {self.limit_pct:g}%"


@dataclass
class RiskDecision:
    action: str
    requested: int
    allowed: int
    sector: str = ""
    reasons: list[str] = field(default_factory=list)
    limit: ExposureLimit | None = None

    @property
    def message(self) -> str:
        return " / ".join(self.reasons)

    @property
    def rejected(self) -> bool:
        return self.action == ACTION_REJECT


@dataclass
class RebalanceSell:
    code: str
    name: str
    qty: int
    price: int
    return_bp: int | None
    reason: str

    @property
    def amount(self) -> int:
        return self.qty * self.price


@dataclass
class RebalancePlan:
    limit: ExposureLimit
    assets: int
    equity: int
    target: int  # 목표 주식액
    excess: int  # 이미 매도 대기분을 뺀 초과액
    sells: list[RebalanceSell] = field(default_factory=list)

    @property
    def needed(self) -> bool:
        return bool(self.sells)

    @property
    def headline(self) -> str:
        pct = self.equity / self.assets * 100 if self.assets else 0.0
        return (
            f"[Market] {self.limit.label} · 현재 주식 비중 {pct:.1f}% "
            f"(주식 {self.equity:,}원 / 목표 {self.target:,}원, 초과 {self.excess:,}원)"
        )


# ---------------------------------------------------------------------------
# 관리자
# ---------------------------------------------------------------------------


class PortfolioRiskManager:
    """섹터·주식 비중 판정 (순수 계산 — 보유·시황 데이터는 호출 측이 넘긴다)."""

    def __init__(
        self,
        cfg: dict | None = None,
        *,
        sector_of: Callable[[str], str] | None = None,
        market_of: Callable[[str], str] | None = None,
    ) -> None:
        if cfg is None:
            from utils.settings import get_portfolio_risk

            cfg = get_portfolio_risk()
        self.cfg = cfg
        self.sector_of = sector_of or stock_sector
        self.market_of = market_of or stock_market_code

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", True))

    # -- 시황 연동 주식 비중 ------------------------------------------------

    def exposure_limit(
        self, portfolio: Portfolio, markets: dict[str, Any], extra: list[tuple[str, int]] | None = None
    ) -> ExposureLimit:
        """보유(+추가 주문) 평가금액으로 가중한 시황 점수 → 최대 주식 비중."""
        cfg = self.cfg
        weights: dict[str, float] = {}
        for p in portfolio.positions.values():
            weights[self.market_of(p.code)] = weights.get(self.market_of(p.code), 0.0) + p.evaluation
        for code, amount in extra or []:
            weights[self.market_of(code)] = weights.get(self.market_of(code), 0.0) + amount
        usable = {m: w for m, w in weights.items() if m in markets and w > 0}
        if not usable:
            usable = {m: 1.0 for m in markets}
        if not usable:
            return ExposureLimit(0.0, "Unknown", float(cfg["equity_neutral_pct"]), detail="시황 조회 실패 → 중립 한도")
        total = sum(usable.values())
        score = sum(markets[m].score * w for m, w in usable.items()) / total
        panic = any(markets[m].panic for m in usable)
        detail = " · ".join(f"{markets[m].kr_name} {markets[m].score:+d}×{w / total:.0%}" for m, w in usable.items())
        if panic or score <= float(cfg["bear_max_score"]):
            return ExposureLimit(score, "Bear", float(cfg["equity_bear_pct"]), panic, detail)
        if score >= float(cfg["bull_min_score"]):
            return ExposureLimit(score, "Bull", float(cfg["equity_bull_pct"]), panic, detail)
        return ExposureLimit(score, "Neutral", float(cfg["equity_neutral_pct"]), panic, detail)

    # -- 매수 사전 검사 -----------------------------------------------------

    def evaluate_buy(
        self,
        portfolio: Portfolio,
        code: str,
        amount: int,
        *,
        markets: dict[str, Any],
        pending: list[tuple[str, int]] | None = None,
        name: str = "",
        soft: bool = True,
    ) -> RiskDecision:
        """신규·추가 매수 1건. pending = 같은 실행에서 이미 접수했지만 잔고에 아직 없는 (종목, 금액).
        soft=False: Hard 기각·주식 비중 여력만 본다 (이미 배정 단계에서 축소된 주문의 최종 관문용 — 이중 축소 방지)."""
        pending = list(pending or [])
        decision = RiskDecision(ACTION_ALLOW, amount, amount)
        if not self.enabled or amount <= 0:
            return decision
        cfg = self.cfg
        assets = portfolio.market_assets
        if assets <= 0:
            decision.reasons.append("총자산 미확인 — 포트폴리오 검사 생략")
            return decision
        label = name or code

        # 1) 섹터 집중도
        sector = self.sector_of(code)
        decision.sector = sector
        scale = 1.0
        if sector:
            members = {p.code: p.evaluation for p in portfolio.positions.values() if self.sector_of(p.code) == sector}
            for c, a in pending:
                if self.sector_of(c) == sector:
                    members[c] = members.get(c, 0) + a
            held = code in members
            count_after = len(members) + (0 if held else 1)
            value_after = sum(members.values()) + amount
            weight_after = value_after / assets * 100
            max_n = int(cfg["sector_max_count"])
            hard, soft_pct, soft2 = float(cfg["sector_hard_pct"]), float(cfg["sector_soft_pct"]), float(cfg["sector_soft2_pct"])
            state = f"{sector} {count_after}종목·주문 후 비중 {weight_after:.1f}%"
            if count_after > max_n or weight_after > hard:
                why = f"{count_after}종목 > {max_n}" if count_after > max_n else f"비중 {weight_after:.1f}% > {hard:g}%"
                decision.action, decision.allowed = ACTION_REJECT, 0
                decision.reasons.append(f"[Risk] {sector} 섹터 과노출({why})로 매수 기각")
                self._log(decision, label)
                return decision
            count_warn = not held and count_after == max_n
            weight_warn = weight_after > soft_pct
            if not soft:
                pass
            elif weight_after > soft2 or (count_warn and weight_warn):
                scale = 1 / 3
            elif count_warn or weight_warn:
                scale = 1 / 2
            if scale < 1:
                decision.reasons.append(
                    f"[Risk] {state} (경고 {soft_pct:g}%·{max_n}번째 종목) → 배정액 1/{round(1 / scale)} 축소"
                )
        allowed = int(amount * scale)

        # 2) 시황 연동 주식 비중
        limit = self.exposure_limit(portfolio, markets, pending + [(code, allowed)])
        decision.limit = limit
        cap = assets * limit.limit_pct / 100
        room = int(cap - portfolio.equity_value - sum(a for _, a in pending))
        if room <= 0:
            decision.action, decision.allowed = ACTION_REJECT, 0
            decision.reasons.append(f"[Market] {limit.label} 도달 — 신규 매수 기각 (현금 비중 확보)")
            self._log(decision, label)
            return decision
        if allowed > room:
            decision.reasons.append(f"[Market] {limit.label} — 남은 여력 {room:,}원으로 축소")
            allowed = room
        decision.allowed = allowed
        decision.action = ACTION_SCALE if allowed < amount else ACTION_ALLOW
        self._log(decision, label)
        return decision

    def _log(self, d: RiskDecision, label: str) -> None:
        head = f"{d.action} {label} 요청 {d.requested:,}원 → 허용 {d.allowed:,}원"
        tail = f" | {d.message}" if d.reasons else ""
        _emit(logging.WARNING if d.action != ACTION_ALLOW else logging.INFO, head + tail)

    # -- 리밸런싱 -----------------------------------------------------------

    def plan_rebalance(
        self,
        portfolio: Portfolio,
        markets: dict[str, Any],
        *,
        already_selling: dict[str, int] | None = None,
        score_by_code: dict[str, int] | None = None,
    ) -> RebalancePlan:
        """시황 한도·섹터 hard 초과분을 점수·수익률 하위 종목부터 순차 매도 제안 (주문 없음).

        score_by_code: 종목별 매도진단 점수. rebalance_protect_score↑ & 수익률 양호면 보호(스킵).
        주식비중 초과가 min_excess 미달이면 rebalance_sector_excess_enabled 시 섹터 hard 트리밍.
        """
        already_selling = already_selling or {}
        score_by_code = score_by_code or {}
        assets, equity = portfolio.market_assets, portfolio.equity_value
        limit = self.exposure_limit(portfolio, markets)
        target = int(assets * limit.limit_pct / 100)
        excess = equity - target - sum(already_selling.values())
        plan = RebalancePlan(limit, assets, equity, target, max(0, excess))
        if not self.enabled or not self.cfg.get("rebalance_enabled", True) or assets <= 0:
            return plan
        min_excess_pct = float(self.cfg.get("rebalance_min_excess_pct", 2.0))
        min_excess_won = assets * min_excess_pct / 100.0
        if excess >= min_excess_won:
            self._append_equity_rebalance_sells(
                plan, portfolio, already_selling, score_by_code, remaining=excess
            )
        elif bool(self.cfg.get("rebalance_sector_excess_enabled", True)):
            self._append_sector_rebalance_sells(
                plan, portfolio, already_selling, score_by_code
            )
        _emit(
            logging.WARNING,
            plan.headline + " → " + (", ".join(f"{s.name} {s.qty:,}주" for s in plan.sells) or "매도 대상 없음"),
        )
        return plan

    def _protect_ret_bp(self) -> int:
        protect_ret_pct = float(self.cfg.get("rebalance_protect_return_pct", -3.0))
        return int(protect_ret_pct * 100)

    def _is_protected_holding(self, p: Position, score: int) -> bool:
        protect_score = int(self.cfg.get("rebalance_protect_score", 60))
        ret_bp = p.return_bp
        return (
            score >= protect_score
            and ret_bp is not None
            and ret_bp > self._protect_ret_bp()
        )

    def _append_equity_rebalance_sells(
        self,
        plan: RebalancePlan,
        portfolio: Portfolio,
        already_selling: dict[str, int],
        score_by_code: dict[str, int],
        *,
        remaining: float,
    ) -> None:
        candidates = []
        for p in portfolio.positions.values():
            if p.code in already_selling or p.price <= 0 or p.qty <= 0:
                continue
            score = int(score_by_code.get(p.code, 0))
            if self._is_protected_holding(p, score):
                continue
            candidates.append(p)
        candidates.sort(key=lambda p: _liquidation_key(p, score_by_code.get(p.code, 0)))
        left = float(remaining)
        for p in candidates:
            if left <= 0:
                break
            qty = min(p.qty, math.ceil(left / p.price))
            score = int(score_by_code.get(p.code, 0))
            ret = "수익률 미확인" if p.return_bp is None else f"수익률 {p.return_bp / 100:+.2f}%"
            plan.sells.append(
                RebalanceSell(
                    p.code,
                    p.name,
                    qty,
                    p.price,
                    p.return_bp,
                    f"현금 비중 리밸런싱 ({ret} · 점수 {score} 하위 순)",
                )
            )
            left -= qty * p.price

    def _append_sector_rebalance_sells(
        self,
        plan: RebalancePlan,
        portfolio: Portfolio,
        already_selling: dict[str, int],
        score_by_code: dict[str, int],
    ) -> None:
        """개별 섹터 sector_hard_pct 초과분 트리밍 (주문 없음)."""
        assets = float(plan.assets)
        if assets <= 0:
            return
        hard = float(self.cfg.get("sector_hard_pct", 30.0))
        min_excess_pct = float(self.cfg.get("rebalance_min_excess_pct", 2.0))
        groups: dict[str, list[Position]] = {}
        for p in portfolio.positions.values():
            if p.code in already_selling or p.price <= 0 or p.qty <= 0:
                continue
            try:
                sector = str(self.sector_of(p.code) or "").strip()
            except Exception:
                sector = ""
            if not sector:
                continue
            groups.setdefault(sector, []).append(p)

        for sector, positions in groups.items():
            sector_value = float(sum(p.evaluation for p in positions))
            sector_pct = sector_value / assets * 100.0
            if sector_pct < hard + min_excess_pct:
                continue
            sector_already = float(
                sum(
                    int(already_selling.get(code, 0) or 0)
                    for code in {p.code for p in positions}
                )
            )
            sector_excess_won = sector_value - (assets * hard / 100.0) - sector_already
            if sector_excess_won < assets * min_excess_pct / 100.0:
                continue
            candidates = []
            protected_n = 0
            for p in positions:
                score = int(score_by_code.get(p.code, 0))
                if self._is_protected_holding(p, score):
                    protected_n += 1
                    continue
                candidates.append(p)
            if not candidates:
                if protected_n:
                    _emit(
                        logging.WARNING,
                        f"섹터 비중 초과({sector}:{sector_pct:.1f}%>{hard:.0f}%) "
                        f"이나 전 종목 보호 — 강제 매도 생략",
                    )
                continue
            candidates.sort(key=lambda p: _liquidation_key(p, score_by_code.get(p.code, 0)))
            remaining = sector_excess_won
            for p in candidates:
                if remaining <= 0:
                    break
                qty = min(p.qty, math.ceil(remaining / p.price))
                plan.sells.append(
                    RebalanceSell(
                        p.code,
                        p.name,
                        qty,
                        p.price,
                        p.return_bp,
                        f"섹터 비중 초과({sector}:{sector_pct:.1f}%>{hard:.0f}%)",
                    )
                )
                remaining -= qty * p.price


def _liquidation_key(p: Position, score: int = 0) -> tuple:
    """청산 우선순위: 점수 낮은 순 → 수익률 낮은 순 → 평가금 큰 순."""
    ret = p.return_bp if p.return_bp is not None else 10**9
    return (int(score), ret, -p.evaluation)


def risk_manager() -> PortfolioRiskManager:
    """설정을 매번 새로 읽는 기본 인스턴스 (settings 변경 즉시 반영)."""
    return PortfolioRiskManager()
