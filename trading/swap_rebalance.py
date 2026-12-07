"""추천 매도 스코어·섹터 초과 비중 기반 교체 매매 후보.

rebalance_enabled 활성 시:
  매도 후보 = recm_sell 매도 임계(TRIGGER) 초과 또는 섹터 비중 초과 ≥ rebalance_min_excess_pct
  매수 후보 = 보유 점수 대비 rebalance_min_score_diff 이상 높은 신규 recm_total 종목
주문은 하지 않고 제안만 반환한다.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from trading.recm_sell_scoring import TRIGGER
from utils.settings import get_portfolio_risk


@dataclass
class HeldRow:
    code: str
    name: str = ""
    sell_score: int = 0
    held_score: int = 0  # 보유 종목의 매수/종합 점수 (비교 기준)
    sector_excess_pct: float = 0.0  # 섹터 soft/hard 대비 초과 % (없으면 0)


@dataclass
class BuyRow:
    code: str
    name: str = ""
    buy_score: int = 0


@dataclass
class SwapPair:
    sell_code: str
    sell_name: str
    sell_score: int
    buy_code: str
    buy_name: str
    buy_score: int
    reason: str = ""

    @property
    def line(self) -> str:
        sn = self.sell_name or self.sell_code
        bn = self.buy_name or self.buy_code
        return f"{sn}(매도점수 {self.sell_score}) -> {bn}(매수점수 {self.buy_score})"


@dataclass
class SwapPlan:
    enabled: bool = True
    pairs: list[SwapPair] = field(default_factory=list)
    skipped: str = ""

    @property
    def lines(self) -> list[str]:
        return [p.line for p in self.pairs]


def is_sell_candidate(
    *,
    sell_score: int,
    sector_excess_pct: float = 0.0,
    sell_threshold: int | None = None,
    min_excess_pct: float | None = None,
    cfg: dict | None = None,
) -> bool:
    cfg = cfg or get_portfolio_risk()
    thr = int(TRIGGER if sell_threshold is None else sell_threshold)
    excess_cut = float(
        cfg.get("rebalance_min_excess_pct", 2.0) if min_excess_pct is None else min_excess_pct
    )
    if int(sell_score) >= thr:
        return True
    return float(sector_excess_pct) >= excess_cut > 0


def holdings_from_portfolio(
    portfolio,
    *,
    host: str | None = None,
    sell_scores: dict[str, int] | None = None,
    held_scores: dict[str, int] | None = None,
    cfg: dict | None = None,
) -> list[HeldRow]:
    """Portfolio → HeldRow 목록. 섹터 비중 초과 = max(0, 섹터합% − sector_hard_pct)."""
    cfg = cfg or get_portfolio_risk()
    hard = float(cfg.get("sector_hard_pct", 30.0))
    sell_scores = sell_scores or {}
    held_scores = held_scores or {}
    assets = float(getattr(portfolio, "market_assets", 0) or getattr(portfolio, "total_assets", 0) or 0)
    sector_pct: dict[str, float] = {}
    code_sector: dict[str, str] = {}
    try:
        groups = portfolio.sector_groups()
    except Exception:
        groups = {}
    for sector, g in (groups or {}).items():
        pct = (float(g.value) / assets * 100.0) if assets > 0 else 0.0
        sector_pct[sector] = pct
        for code in g.codes:
            code_sector[code] = sector
    rows: list[HeldRow] = []
    for p in (getattr(portfolio, "positions", {}) or {}).values():
        sector = code_sector.get(p.code, "")
        excess = max(0.0, sector_pct.get(sector, 0.0) - hard) if sector else 0.0
        rows.append(
            HeldRow(
                code=p.code,
                name=getattr(p, "name", "") or p.code,
                sell_score=int(sell_scores.get(p.code, 0)),
                held_score=int(held_scores.get(p.code, 0)),
                sector_excess_pct=excess,
            )
        )
    return rows


def propose_rebalance_swaps(
    holdings: list[HeldRow],
    buys: list[BuyRow],
    *,
    cfg: dict | None = None,
    sell_threshold: int | None = None,
) -> SwapPlan:
    """교체 매매 후보 산출 (1매도:1매수, 점수차 큰 순)."""
    cfg = cfg or get_portfolio_risk()
    plan = SwapPlan(enabled=bool(cfg.get("rebalance_enabled", True)))
    if not plan.enabled:
        plan.skipped = "rebalance_enabled=false"
        return plan
    try:
        min_diff = max(0, int(cfg.get("rebalance_min_score_diff", 10)))
    except (TypeError, ValueError):
        min_diff = 10

    held_codes = {h.code for h in holdings}
    sell_pool = [
        h
        for h in holdings
        if is_sell_candidate(
            sell_score=h.sell_score,
            sector_excess_pct=h.sector_excess_pct,
            sell_threshold=sell_threshold,
            cfg=cfg,
        )
    ]
    buy_pool = sorted(
        [b for b in buys if b.code not in held_codes],
        key=lambda b: b.buy_score,
        reverse=True,
    )
    if not sell_pool or not buy_pool:
        plan.skipped = "매도 또는 매수 후보 없음"
        return plan

    used_buys: set[str] = set()
    # 매도 점수 높은 순으로 매칭
    for held in sorted(sell_pool, key=lambda h: h.sell_score, reverse=True):
        best: BuyRow | None = None
        for b in buy_pool:
            if b.code in used_buys:
                continue
            if b.buy_score >= held.held_score + min_diff:
                best = b
                break
        if best is None:
            continue
        used_buys.add(best.code)
        why = (
            f"매도점수 {held.sell_score}≥{sell_threshold or TRIGGER}"
            if held.sell_score >= int(sell_threshold or TRIGGER)
            else f"섹터초과 {held.sector_excess_pct:.1f}%"
        )
        plan.pairs.append(
            SwapPair(
                sell_code=held.code,
                sell_name=held.name or held.code,
                sell_score=held.sell_score,
                buy_code=best.code,
                buy_name=best.name or best.code,
                buy_score=best.buy_score,
                reason=f"{why} · 점수차 {best.buy_score - held.held_score} (≥{min_diff})",
            )
        )
    if not plan.pairs:
        plan.skipped = f"점수차 {min_diff}점 미달 — 보유 유지"
    return plan
