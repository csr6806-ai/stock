"""추천 매도 스코어·섹터 초과 비중 기반 교체 매매 후보.

rebalance_enabled 활성 시:
  매도 후보 = recm_sell 매도 임계(TRIGGER) 초과 또는 섹터 비중 초과 ≥ rebalance_min_excess_pct
  매수 후보 = 보유 점수 대비 effective_min_diff(기본 점수차 + 왕복비용 허들) 이상 높은 신규 종목
  동일/초과 섹터로의 역전 교체는 rebalance_block_same_sector_swap 으로 차단
주문은 하지 않고 제안만 반환한다.
"""

from __future__ import annotations

import math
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
    held_bdays: int | None = None
    strategy_key: str = "default"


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
    net_score_gain: float = 0.0
    cost_hurdle_pts: float = 0.0
    regime_key: str = "sideways"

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
    regime_key: str = "sideways"
    max_swaps: int = 0
    capped_count: int = 0
    regime_diff_adj: float = 0.0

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


def _normalize_regime_key(regime_label: str = "") -> str:
    text = str(regime_label or "").strip().upper()
    if "PANIC" in text:
        return "panic"
    if "BULL" in text:
        return "bull"
    if "BEAR" in text:
        return "bear"
    return "sideways"


def _safe_float(raw, default: float) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value):
        return default
    return value


def cost_adjusted_min_diff_detail(
    cfg: dict | None = None, *, regime_label: str = ""
) -> tuple[float, float, float, float]:
    """(base_diff, cost_hurdle_pts, effective_min_diff, regime_adj)."""
    cfg = cfg or get_portfolio_risk()
    base = max(0.0, _safe_float(cfg.get("rebalance_min_score_diff", 10), 10.0))
    mult = max(0.0, _safe_float(cfg.get("rebalance_cost_score_mult", 10.0), 10.0))
    cost_hurdle = round(_roundtrip_cost_pct() * mult, 1)
    regime_key = _normalize_regime_key(regime_label)
    adj_map = cfg.get("rebalance_regime_diff_adj") or {}
    adj = 0.0
    if isinstance(adj_map, dict):
        adj = _safe_float(adj_map.get(regime_key, 0.0), 0.0)
    effective = round(max(cost_hurdle, base + adj + cost_hurdle), 1)
    return base, cost_hurdle, effective, adj


def cost_adjusted_min_diff(cfg: dict | None = None, *, regime_label: str = "") -> tuple[float, float, float]:
    """(base_diff, cost_hurdle_pts, effective_min_diff). 기존 3-튜플 반환을 유지한다."""
    base, cost_hurdle, effective, _adj = cost_adjusted_min_diff_detail(cfg, regime_label=regime_label)
    return base, cost_hurdle, effective


def _hurdle_equation(base: float, adj: float, cost: float, effective: float) -> str:
    if abs(adj) < 1e-9:
        return f"≥{effective:.1f}=기본{base:g}+비용{cost:.1f}"
    sign = "+" if adj > 0 else ""
    return f"≥{effective:.1f}=기본{base:g}+국면({sign}{adj:.1f})+비용{cost:.1f}"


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
        strategy_key = "default"
        held_bdays = None
        try:
            from datetime import date

            from trading.condition_strategy import count_business_days, load_position_strategy_meta

            meta = load_position_strategy_meta().get(str(p.code))
            if isinstance(meta, dict):
                strategy_key = str(meta.get("strategy_key") or "default")
                bought = meta.get("bought_date")
                if bought:
                    held_bdays = count_business_days(bought, date.today())
        except Exception:
            strategy_key = "default"
            held_bdays = None
        rows.append(
            HeldRow(
                code=p.code,
                name=getattr(p, "name", "") or p.code,
                sell_score=int(sell_scores.get(p.code, 0)),
                held_score=int(held_scores.get(p.code, 0)),
                sector_excess_pct=excess,
                sector=sector,
                return_pct=ret_pct,
                held_bdays=held_bdays,
                strategy_key=strategy_key,
            )
        )
    return rows


def _required_hold_bdays(held: HeldRow, cfg: dict) -> int:
    default_hold = int(_safe_float(cfg.get("rebalance_min_hold_bdays", 1), 1))
    raw = cfg.get("rebalance_min_hold_bdays_by_strategy")
    if not isinstance(raw, dict):
        return max(0, default_hold)
    key = str(getattr(held, "strategy_key", "") or "default")
    if key in raw:
        return max(0, int(_safe_float(raw.get(key), default_hold)))
    return max(0, int(_safe_float(raw.get("default", default_hold), default_hold)))


def _is_protected(
    held: HeldRow,
    *,
    thr: int,
    min_excess: float,
    protect_score: int,
    min_hold_bdays: int = 0,
    cfg: dict | None = None,
) -> bool:
    """우량 보유·신규 유예 보호. TRIGGER·섹터초과는 보호 예외."""
    protected, _reason = _protect_reason(
        held,
        thr=thr,
        min_excess=min_excess,
        protect_score=protect_score,
        min_hold_bdays=min_hold_bdays,
        cfg=cfg,
    )
    return protected


def _protect_reason(
    held: HeldRow,
    *,
    thr: int,
    min_excess: float,
    protect_score: int,
    min_hold_bdays: int = 0,
    cfg: dict | None = None,
) -> tuple[bool, str]:
    cfg = cfg or {}
    override = _safe_float(cfg.get("rebalance_protect_override_margin", 15.0), 15.0)
    force_excess = _safe_float(cfg.get("rebalance_force_excess_pct", 5.0), 5.0)
    if int(held.sell_score) >= thr + override:
        return False, ""
    if float(held.sector_excess_pct) >= force_excess > 0:
        return False, ""
    if int(held.held_score) >= protect_score:
        return True, "우량 보유 보호"
    held_bdays = getattr(held, "held_bdays", None)
    if held_bdays is None:
        return False, ""
    req = _required_hold_bdays(held, cfg) if cfg else max(0, int(min_hold_bdays or 0))
    if int(held_bdays) < req:
        key = str(getattr(held, "strategy_key", "") or "default")
        return True, f"신규 보유 유예 ({key} {int(held_bdays)}영업일 / 기준 {req}영업일)"
    return False, ""


def _buy_blocked_for_held(
    held: HeldRow,
    buy: BuyRow,
    *,
    blocked_sectors: set[str],
    block_same: bool,
    min_excess: float = 0.0,
    block_unknown: bool = True,
) -> bool:
    if not block_same:
        return False
    buy_sec = (buy.sector or "").strip()
    held_sec = (held.sector or "").strip()
    excess = float(held.sector_excess_pct) >= min_excess > 0
    if not buy_sec:
        return bool(block_unknown and excess)
    if buy_sec in blocked_sectors:
        return True
    if excess and held_sec and buy_sec == held_sec:
        return True
    return False


def propose_rebalance_swaps(
    holdings: list[HeldRow],
    buys: list[BuyRow],
    *,
    cfg: dict | None = None,
    sell_threshold: int | None = None,
    regime_label: str = "",
) -> SwapPlan:
    """교체 매매 후보 산출 (1매도:1매수, 비용 보정 점수차 · 동일/초과 섹터 차단)."""
    cfg = cfg or get_portfolio_risk()
    regime_key = _normalize_regime_key(regime_label)
    base_diff, cost_hurdle, effective_min_diff, regime_adj = cost_adjusted_min_diff_detail(
        cfg, regime_label=regime_label
    )
    raw_max = cfg.get("rebalance_max_swaps_per_run", 2)
    if raw_max is None:
        max_swaps = 2
    else:
        try:
            max_swaps = int(_safe_float(raw_max, 2))
        except (TypeError, ValueError):
            max_swaps = 2
        if max_swaps <= 0:
            max_swaps = 2
    plan = SwapPlan(
        enabled=bool(cfg.get("rebalance_enabled", True)),
        cost_hurdle_pts=cost_hurdle,
        effective_min_diff=effective_min_diff,
        regime_key=regime_key,
        max_swaps=max_swaps,
        regime_diff_adj=regime_adj,
    )
    if not plan.enabled:
        plan.skipped = "rebalance_enabled=false"
        return plan
    if regime_key == "panic" and bool(cfg.get("rebalance_pause_in_panic", True)):
        plan.skipped = "PANIC 국면: 교체 매매 일시 중단"
        return plan

    thr = int(TRIGGER if sell_threshold is None else sell_threshold)
    min_excess = _safe_float(cfg.get("rebalance_min_excess_pct", 2.0), 2.0)
    try:
        protect_score = int(cfg.get("rebalance_protect_score", 60))
    except (TypeError, ValueError):
        protect_score = 60
    block_same = bool(cfg.get("rebalance_block_same_sector_swap", True))
    block_unknown = bool(cfg.get("rebalance_block_unknown_sector_on_excess", True))
    min_net = _safe_float(cfg.get("rebalance_min_net_gain_pts", 0.0), 0.0)
    optimize = bool(cfg.get("rebalance_optimize_net_gain", True))

    held_codes = {h.code for h in holdings}
    protect_notes: list[str] = []
    sell_pool = []
    for h in holdings:
        if not is_sell_candidate(
            sell_score=h.sell_score,
            sector_excess_pct=h.sector_excess_pct,
            sell_threshold=thr,
            min_excess_pct=min_excess,
            cfg=cfg,
        ):
            continue
        protected, reason = _protect_reason(
            h, thr=thr, min_excess=min_excess, protect_score=protect_score, cfg=cfg
        )
        if protected:
            if reason:
                protect_notes.append(f"{h.name or h.code}({h.code}): {reason}")
            continue
        sell_pool.append(h)
    buy_pool = sorted(
        [b for b in buys if b.code not in held_codes],
        key=lambda b: b.buy_score,
        reverse=True,
    )
    if not sell_pool or not buy_pool:
        plan.skipped = "매도 또는 매수 후보 없음"
        if protect_notes:
            plan.skipped = " · ".join(protect_notes)
        return plan

    blocked_sectors = {
        h.sector
        for h in holdings
        if (h.sector or "").strip() and float(h.sector_excess_pct) >= min_excess > 0
    }

    candidates: list[tuple[float, HeldRow, BuyRow, str]] = []
    sector_skip = 0
    score_diff_skip = 0
    net_gain_skip = 0
    for held in sell_pool:
        for b in buy_pool:
            if _buy_blocked_for_held(
                held,
                b,
                blocked_sectors=blocked_sectors,
                block_same=block_same,
                min_excess=min_excess,
                block_unknown=block_unknown,
            ):
                sector_skip += 1
                continue
            raw_diff = b.buy_score - held.held_score
            if raw_diff < effective_min_diff:
                score_diff_skip += 1
                continue
            net_gain = round(raw_diff - cost_hurdle, 2)
            if net_gain < min_net:
                net_gain_skip += 1
                continue
            why = (
                f"매도점수 {held.sell_score}≥{thr}"
                if held.sell_score >= thr
                else f"섹터초과 {held.sector_excess_pct:.1f}%"
            )
            candidates.append((net_gain, held, b, why))

    if optimize:
        candidates.sort(
            key=lambda row: (
                -row[0],
                -int(row[1].sell_score),
                -float(row[1].sector_excess_pct),
                int(row[1].held_score),
            )
        )
    else:
        sell_order = {
            h.code: i
            for i, h in enumerate(
                sorted(
                    sell_pool,
                    key=lambda h: (-int(h.sell_score), -float(h.sector_excess_pct), int(h.held_score)),
                )
            )
        }
        buy_order = {b.code: i for i, b in enumerate(buy_pool)}
        candidates.sort(key=lambda row: (sell_order.get(row[1].code, 999), buy_order.get(row[2].code, 999)))

    used_sells: set[str] = set()
    used_buys: set[str] = set()
    matched = 0
    for net_gain, held, best, why in candidates:
        if held.code in used_sells or best.code in used_buys:
            continue
        if matched >= max_swaps:
            plan.capped_count += 1
            used_sells.add(held.code)
            used_buys.add(best.code)
            continue
        used_sells.add(held.code)
        used_buys.add(best.code)
        matched += 1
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
                    f" ({_hurdle_equation(base_diff, regime_adj, cost_hurdle, effective_min_diff)})"
                    f" · 순 점수차 {net_gain:+.1f}pt"
                ),
                net_score_gain=net_gain,
                cost_hurdle_pts=cost_hurdle,
                regime_key=regime_key,
            )
        )
    skip_bits = list(protect_notes)
    if plan.capped_count:
        skip_bits.append(
            f"1회 최대 교체 건수 상한({max_swaps}건) 도달로 {plan.capped_count}건 보류"
        )
    if not plan.pairs:
        bits: list[str] = []
        if protect_notes:
            bits.append(f"보호 {len(protect_notes)}건")
            bits.extend(protect_notes)
        if sector_skip:
            bits.append(f"섹터 차단 {sector_skip}건")
        if score_diff_skip:
            bits.append(f"점수차 미달 {score_diff_skip}건")
        if net_gain_skip:
            bits.append(f"순점수차 미달 {net_gain_skip}건")
        if not bits:
            bits.append(f"점수차 {effective_min_diff:.1f}점 미달")
        plan.skipped = " · ".join(bits) + " — 보유 유지"
    elif skip_bits:
        plan.skipped = " · ".join(skip_bits)
    return plan


def format_swap_plan_report(plan: SwapPlan, *, summary: str = "") -> str:
    """텔레그램 리밸런싱 점검 요약 (이모지 없음)."""
    from trading.report_format import SEP

    cfg = get_portfolio_risk()
    base = _safe_float(cfg.get("rebalance_min_score_diff", 10), 10.0)
    cost = _safe_float(plan.cost_hurdle_pts or 0.0, 0.0)
    eff = _safe_float(plan.effective_min_diff or (base + cost), base + cost)
    adj = _safe_float(getattr(plan, "regime_diff_adj", 0.0), 0.0)
    regime = getattr(plan, "regime_key", "") or "sideways"
    cap = int(getattr(plan, "max_swaps", 0) or 0)
    equation = _hurdle_equation(base, adj, cost, eff)
    lines = [
        SEP,
        "[1] 포트폴리오 리밸런싱 점검",
        f"* 시장 국면: {regime} (비용허들 {cost:.1f}pt / 실효 최소 점수차 {eff:.1f}pt / 상한 {cap}건)",
        f"* 교체 기준: 최소 점수차 {eff:.1f}점 ({equation})",
    ]
    if plan.pairs:
        lines.append(f"* 제안 교체 ({len(plan.pairs)}건):")
        for p in plan.pairs[:8]:
            lines.append(
                f"* 매도 제안: {p.sell_name}({p.sell_code}) -> 매수 후보: {p.buy_name}({p.buy_code})"
            )
            if p.reason:
                lines.append(f"  - 사유: {p.reason}")
        if plan.skipped:
            lines.append("* 제외/보류:")
            lines.append(f"  - {plan.skipped}")
        status = summary or "순 점수차 최적화 기준 교체 제안 완료 (자동 주문 미실행)"
    else:
        lines.append(f"* 매도 제안: 없음 ({plan.skipped or '후보 없음'})")
        status = summary or "교체 없이 보유 유지"
    lines.append(f"> 요약: {status}")
    lines.append(SEP)
    return "\n".join(lines)
