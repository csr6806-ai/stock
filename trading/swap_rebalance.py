"""추천 매도 스코어·섹터 초과 비중 기반 교체 매매 후보.

rebalance_enabled 활성 시:
  매도 후보 = recm_sell 매도 임계(TRIGGER) 초과 또는 섹터 비중 초과 ≥ rebalance_min_excess_pct
  매수 후보 = 보유 점수 대비 effective_min_diff(기본 점수차 + 왕복비용 허들) 이상 높은 신규 종목
  동일/초과 섹터로의 역전 교체는 rebalance_block_same_sector_swap 으로 차단
주문은 하지 않고 제안만 반환한다.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from trading.recm_sell_scoring import TRIGGER
from utils.settings import get_portfolio_risk

_COST_FALLBACK_PCT = 0.25


@dataclass
class HeldRow:
    code: str
    name: str = ""
    sell_score: int = 0
    held_score: int = 0  # 보유 종목의 매수/종합 점수 (비교 기준)
    sector_excess_pct: float = 0.0  # 섹터 soft/hard 대비 초과 % (없으면 0)
    sector: str = ""
    return_pct: float | None = None


@dataclass
class BuyRow:
    code: str
    name: str = ""
    buy_score: int = 0
    sector: str = ""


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
    cost_hurdle_pts: float = 0.0
    effective_min_diff: float = 0.0

    @property
    def lines(self) -> list[str]:
        return [p.line for p in self.pairs]


def _roundtrip_cost_pct() -> float:
    try:
        from utils.trade_costs import roundtrip_cost_pct

        rt = float(roundtrip_cost_pct(include_slippage=True))
        if rt > 0:
            return rt
    except Exception:
        pass
    return _COST_FALLBACK_PCT


def cost_adjusted_min_diff(cfg: dict | None = None) -> tuple[float, float, float]:
    """(base_diff, cost_hurdle_pts, effective_min_diff)."""
    cfg = cfg or get_portfolio_risk()
    try:
        base = max(0.0, float(cfg.get("rebalance_min_score_diff", 10)))
    except (TypeError, ValueError):
        base = 10.0
    try:
        mult = float(cfg.get("rebalance_cost_score_mult", 10.0))
    except (TypeError, ValueError):
        mult = 10.0
    cost_hurdle = round(_roundtrip_cost_pct() * mult, 1)
    return base, cost_hurdle, base + cost_hurdle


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
        sector_pct[str(sector or "")] = pct
        for code in g.codes:
            code_sector[code] = str(sector or "")
    rows: list[HeldRow] = []
    for p in (getattr(portfolio, "positions", {}) or {}).values():
        sector = code_sector.get(p.code, "")
        excess = max(0.0, sector_pct.get(sector, 0.0) - hard) if sector else 0.0
        ret_pct = None
        bp = getattr(p, "return_bp", None)
        if bp is not None:
            try:
                ret_pct = float(bp) / 100.0
            except (TypeError, ValueError):
                ret_pct = None
        rows.append(
            HeldRow(
                code=p.code,
                name=getattr(p, "name", "") or p.code,
                sell_score=int(sell_scores.get(p.code, 0)),
                held_score=int(held_scores.get(p.code, 0)),
                sector_excess_pct=excess,
                sector=sector,
                return_pct=ret_pct,
            )
        )
    return rows


def _is_protected(held: HeldRow, *, thr: int, min_excess: float, protect_score: int) -> bool:
    """우량 보유 보호 — TRIGGER·섹터초과 트리밍은 보호하지 않음."""
    if int(held.sell_score) >= thr:
        return False
    if float(held.sector_excess_pct) >= min_excess > 0:
        return False
    return int(held.held_score) >= protect_score


def _buy_blocked_for_held(
    held: HeldRow,
    buy: BuyRow,
    *,
    blocked_sectors: set[str],
    block_same: bool,
) -> bool:
    if not block_same:
        return False
    buy_sec = (buy.sector or "").strip()
    held_sec = (held.sector or "").strip()
    if not buy_sec:
        return False  # fail-open: 섹터 메타 없으면 차단하지 않음
    if buy_sec in blocked_sectors:
        return True
    if held.sector_excess_pct > 0 and held_sec and buy_sec == held_sec:
        return True
    return False


def propose_rebalance_swaps(
    holdings: list[HeldRow],
    buys: list[BuyRow],
    *,
    cfg: dict | None = None,
    sell_threshold: int | None = None,
) -> SwapPlan:
    """교체 매매 후보 산출 (1매도:1매수, 비용 보정 점수차 · 동일/초과 섹터 차단)."""
    cfg = cfg or get_portfolio_risk()
    base_diff, cost_hurdle, effective_min_diff = cost_adjusted_min_diff(cfg)
    plan = SwapPlan(
        enabled=bool(cfg.get("rebalance_enabled", True)),
        cost_hurdle_pts=cost_hurdle,
        effective_min_diff=effective_min_diff,
    )
    if not plan.enabled:
        plan.skipped = "rebalance_enabled=false"
        return plan

    thr = int(TRIGGER if sell_threshold is None else sell_threshold)
    try:
        min_excess = float(cfg.get("rebalance_min_excess_pct", 2.0))
    except (TypeError, ValueError):
        min_excess = 2.0
    try:
        protect_score = int(cfg.get("rebalance_protect_score", 60))
    except (TypeError, ValueError):
        protect_score = 60
    block_same = bool(cfg.get("rebalance_block_same_sector_swap", True))

    held_codes = {h.code for h in holdings}
    sell_pool = [
        h
        for h in holdings
        if is_sell_candidate(
            sell_score=h.sell_score,
            sector_excess_pct=h.sector_excess_pct,
            sell_threshold=thr,
            min_excess_pct=min_excess,
            cfg=cfg,
        )
        and not _is_protected(h, thr=thr, min_excess=min_excess, protect_score=protect_score)
    ]
    buy_pool = sorted(
        [b for b in buys if b.code not in held_codes],
        key=lambda b: b.buy_score,
        reverse=True,
    )
    if not sell_pool or not buy_pool:
        plan.skipped = "매도 또는 매수 후보 없음"
        return plan

    blocked_sectors = {
        h.sector
        for h in holdings
        if (h.sector or "").strip() and float(h.sector_excess_pct) >= min_excess > 0
    }

    used_buys: set[str] = set()
    sector_skip = 0
    score_skip = 0
    sell_pool_sorted = sorted(
        sell_pool,
        key=lambda h: (-int(h.sell_score), -float(h.sector_excess_pct), int(h.held_score)),
    )
    for held in sell_pool_sorted:
        best: BuyRow | None = None
        saw_eligible_score = False
        for b in buy_pool:
            if b.code in used_buys:
                continue
            if _buy_blocked_for_held(
                held, b, blocked_sectors=blocked_sectors, block_same=block_same
            ):
                sector_skip += 1
                continue
            if b.buy_score >= held.held_score + effective_min_diff:
                best = b
                saw_eligible_score = True
                break
        if best is None:
            if not saw_eligible_score:
                score_skip += 1
            continue
        used_buys.add(best.code)
        why = (
            f"매도점수 {held.sell_score}≥{thr}"
            if held.sell_score >= thr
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
                reason=(
                    f"{why} · 점수차 {best.buy_score - held.held_score}"
                    f" (≥{effective_min_diff:.1f}=기본{base_diff:g}+비용{cost_hurdle:.1f})"
                ),
            )
        )
    if not plan.pairs:
        bits = [f"점수차 {effective_min_diff:.1f}점 미달"]
        if sector_skip:
            bits.append("동일/초과 섹터 교체 차단")
        plan.skipped = " · ".join(bits) + " — 보유 유지"
        if sector_skip and score_skip:
            plan.skipped = (
                f"동일/초과 섹터 교체 차단 및 점수차 {effective_min_diff:.1f}점 미달"
            )
    return plan


def format_swap_plan_report(plan: SwapPlan, *, summary: str = "") -> str:
    """텔레그램 리밸런싱 점검 요약 (이모지 없음)."""
    from trading.report_format import SEP

    cfg = get_portfolio_risk()
    try:
        base = float(cfg.get("rebalance_min_score_diff", 10))
    except (TypeError, ValueError):
        base = 10.0
    cost = float(plan.cost_hurdle_pts or 0.0)
    eff = float(plan.effective_min_diff or (base + cost))
    lines = [
        SEP,
        "[1] 포트폴리오 리밸런싱 점검",
        f"* 교체 기준: 최소 점수차 {eff:.1f}점 (기본 {base:g} + 비용보정 {cost:.1f})",
    ]
    if plan.pairs:
        for p in plan.pairs[:8]:
            lines.append(
                f"* 매도 제안: {p.sell_name}({p.sell_code}) -> 매수 후보: {p.buy_name}({p.buy_code})"
            )
            if p.reason:
                lines.append(f"  - 사유: {p.reason}")
        status = summary or f"교체 후보 {len(plan.pairs)}건 산출"
    else:
        lines.append(f"* 매도 제안: 없음 ({plan.skipped or '후보 없음'})")
        status = summary or "교체 없이 보유 유지"
    lines.append(f"> 요약: {status}")
    lines.append(SEP)
    return "\n".join(lines)
