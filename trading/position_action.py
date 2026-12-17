"""타사 계좌 포지션 대응 (watch real anal {계좌}) — 실시간 수익률 최우선 + 종합 점수(Total Score) 보조 → 기계적 액션.

  판단 순서 (위에서 먼저 걸리는 규칙 적용, 임계값은 settings position_action):
    1. 수익률 ≥ take_profit_pct(+20%)       → 전량 익절   (점수와 무관)
    1b. 수익률 ≥ partial_take_pct(+8%)     → 부분 익절   (WR4 · 전량 익절 전 사다리)
    2. 수익률 > hard_stop_pct(-8%)          → 수익·손실 + 점수 기반 보유/축소/강력보유
    3. 손절 골든타임 (-15% < 수익률 ≤ -8%)   → 전량 손절
    4. 손절 놓침(-15%↓) / 심층 침체(≤ -30%)  → 점수·구간별 반등 탈출 / 전량 정리 / 심층 관리
    5. HOLD/STRONG_HOLD + 정체(N일·저수익) → 정체 보유 조언 (WR6 overlay)
    6. 승자보호·비중과다·시황 tighten 오버레이 (WR7·WR10·WR11)
  종합 점수는 watch analyze 와 같은 recmtotal 채점 (수급 55 · 차트 25 · 섹터·시황·유동성·재료 각 5%, 0~100).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

FULL_STOP = "full_stop"
FULL_TAKE = "full_take"
PARTIAL_TAKE = "partial_take"
STRONG_HOLD = "strong_hold"
REDUCE = "reduce"
HOLD = "hold"
MISSED_STOP_EXIT = "missed_stop_exit"
REBOUND_EXIT = "rebound_exit"
DEEP_LOSS_HOLD = "deep_loss_hold"
STAGNANT_EXIT = "stagnant_exit"
TRAIL_PROTECT = "trail_protect"

STAGE_GOLDEN_STOP = "손절 골든타임"
STAGE_MISSED_STOP = "손절 놓침 구간"
STAGE_DEEP_LOSS = "심층 침체 구간"

ACTION_ORDER = (
    FULL_STOP,
    MISSED_STOP_EXIT,
    REBOUND_EXIT,
    DEEP_LOSS_HOLD,
    FULL_TAKE,
    TRAIL_PROTECT,
    PARTIAL_TAKE,
    STAGNANT_EXIT,
    REDUCE,
    STRONG_HOLD,
    HOLD,
)


@dataclass(frozen=True)
class ActionRules:
    hard_stop_pct: float = -8.0
    missed_stop_pct: float = -15.0
    deep_loss_pct: float = -30.0
    rebound_min_score: int = 60
    collapse_max_score: int = 45
    rebound_exit_ratio: float = 0.5
    final_floor_buffer_pct: float = 5.0
    take_profit_pct: float = 20.0
    partial_take_pct: float = 8.0
    exit_score: int = 60
    hold_score: int = 70
    partial_sell_ratio: float = 0.5
    atr_stop_enabled: bool = True
    atr_stop_mult: float = 2.0
    atr_stop_min_pct: float = 4.0
    atr_stop_max_pct: float = 9.0
    stagnant_exit: bool = True
    stagnant_days: int = 5
    stagnant_max_return_pct: float = 1.0
    stagnant_protect_min_score: int = 75
    stagnant_require_non_partial: bool = True
    stagnant_mfe_giveback_pct: float = 2.5
    regime_overlay: str = "tighten"
    bear_hard_stop_pct: float = -5.0

    @classmethod
    def from_settings(cls) -> ActionRules:
        from utils.settings import get_position_action

        cfg = get_position_action()
        base = cls()
        mode = str(cfg.get("regime_overlay", base.regime_overlay) or "off").strip().lower()
        if mode not in ("off", "tighten", "on"):
            mode = "tighten"
        try:
            protect_score = max(0, int(cfg.get("stagnant_protect_min_score", base.stagnant_protect_min_score)))
        except (TypeError, ValueError):
            protect_score = base.stagnant_protect_min_score
        try:
            atr_min = max(0.0, float(cfg.get("atr_stop_min_pct", base.atr_stop_min_pct)))
        except (TypeError, ValueError):
            atr_min = base.atr_stop_min_pct
        try:
            atr_max = max(atr_min, float(cfg.get("atr_stop_max_pct", base.atr_stop_max_pct)))
        except (TypeError, ValueError):
            atr_max = max(atr_min, base.atr_stop_max_pct)
        try:
            atr_mult = max(0.0, float(cfg.get("atr_stop_mult", base.atr_stop_mult)))
        except (TypeError, ValueError):
            atr_mult = base.atr_stop_mult
        try:
            mfe_gb = max(0.0, float(cfg.get("stagnant_mfe_giveback_pct", base.stagnant_mfe_giveback_pct)))
        except (TypeError, ValueError):
            mfe_gb = base.stagnant_mfe_giveback_pct
        return cls(
            hard_stop_pct=float(cfg.get("hard_stop_pct", base.hard_stop_pct)),
            missed_stop_pct=float(cfg.get("missed_stop_pct", base.missed_stop_pct)),
            deep_loss_pct=float(cfg.get("deep_loss_pct", base.deep_loss_pct)),
            rebound_min_score=int(cfg.get("rebound_min_score", base.rebound_min_score)),
            collapse_max_score=int(cfg.get("collapse_max_score", base.collapse_max_score)),
            rebound_exit_ratio=float(cfg.get("rebound_exit_ratio", base.rebound_exit_ratio)),
            final_floor_buffer_pct=float(cfg.get("final_floor_buffer_pct", base.final_floor_buffer_pct)),
            take_profit_pct=float(cfg.get("take_profit_pct", base.take_profit_pct)),
            partial_take_pct=float(cfg.get("partial_take_pct", base.partial_take_pct)),
            exit_score=int(cfg.get("exit_score", base.exit_score)),
            hold_score=int(cfg.get("hold_score", base.hold_score)),
            partial_sell_ratio=float(cfg.get("partial_sell_ratio", base.partial_sell_ratio)),
            atr_stop_enabled=bool(cfg.get("atr_stop_enabled", base.atr_stop_enabled)),
            atr_stop_mult=atr_mult,
            atr_stop_min_pct=atr_min,
            atr_stop_max_pct=atr_max,
            stagnant_exit=bool(cfg.get("stagnant_exit", base.stagnant_exit)),
            stagnant_days=max(1, int(cfg.get("stagnant_days", base.stagnant_days))),
            stagnant_max_return_pct=float(cfg.get("stagnant_max_return_pct", base.stagnant_max_return_pct)),
            stagnant_protect_min_score=protect_score,
            stagnant_require_non_partial=bool(
                cfg.get("stagnant_require_non_partial", base.stagnant_require_non_partial)
            ),
            stagnant_mfe_giveback_pct=mfe_gb,
            regime_overlay=mode,
            bear_hard_stop_pct=float(cfg.get("bear_hard_stop_pct", base.bear_hard_stop_pct)),
        )

    def labels(self) -> dict[str, str]:
        return {
            FULL_STOP: "전량 손절",
            FULL_TAKE: "전량 익절",
            PARTIAL_TAKE: f"부분 매도 {self.partial_sell_ratio:.0%}",
            STRONG_HOLD: "강력 보유",
            REDUCE: "비중 축소",
            HOLD: "보유 관망",
            MISSED_STOP_EXIT: "손절 놓침·전량 정리",
            REBOUND_EXIT: "반등 시 탈출",
            DEEP_LOSS_HOLD: "심층 손실 관리",
            STAGNANT_EXIT: f"정체 보유({self.stagnant_days}일)",
            TRAIL_PROTECT: "잔량 보호",
        }

    def text(self) -> str:
        return (
            f"골든타임 손절 {self.missed_stop_pct:+g}%~{self.hard_stop_pct:+g}% -> 전량 손절 · "
            f"{self.missed_stop_pct:+g}% 이하 손절 놓침 -> 점수 {self.rebound_min_score}↑ 반등 시 탈출 / "
            f"{self.collapse_max_score} 미만 전량 정리 (물타기 금지) · "
            f"부분익절 {self.partial_take_pct:+g}%↑ → 전량익절 {self.take_profit_pct:+g}%↑ · "
            f"수익&점수≥{self.hold_score} 보유 · 손실&점수<{self.exit_score} 축소 · "
            f"정체 {self.stagnant_days}일·수익≤{self.stagnant_max_return_pct:+g}%"
        )


@dataclass(frozen=True)
class PositionAction:
    kind: str
    label: str
    reason: str

    @property
    def tag(self) -> str:
        return f"[{self.label}]"


@dataclass(frozen=True)
class MissedStopGuide:
    stage: str
    rebound_target_price: int
    rebound_target_pct: float
    expected_return_at_target: float | None
    final_floor_price: int
    position_note: str
    guide_lines: tuple[str, ...]

    def summary(self) -> str:
        return " · ".join(self.guide_lines[:3])


def is_bear_market(market_state: str = "") -> bool:
    state = (market_state or "").strip()
    return state.lower() == "bear" or "Bear" in state


def _safe_atr_pct(atr_pct: float | None) -> float | None:
    try:
        if atr_pct is None:
            return None
        v = float(atr_pct)
    except (TypeError, ValueError):
        return None
    if v != v or v <= 0:  # NaN or non-positive
        return None
    return v


def effective_hard_stop_pct(
    rules: ActionRules,
    market_state: str = "",
    atr_pct: float | None = None,
) -> float:
    """실효 하드 손절선(%).

    atr_stop_enabled + atr_pct>0 이면 ATR×mult 를 min~max 로 클램프한 뒤 음수화.
    Bear+tighten 이면 bear_hard_stop_pct 보다 느슨해지지 않게 max(atr_hard, bear) 적용
    (예: max(-7,-5)=-5 · max(-4,-5)=-4 — 더 타이트한 손절 유지).
    atr 없으면 정적 hard_stop_pct 폴백 (2인자 호출 하위호환).
    """
    atr = _safe_atr_pct(atr_pct)
    if bool(getattr(rules, "atr_stop_enabled", True)) and atr is not None:
        try:
            mult = max(0.0, float(getattr(rules, "atr_stop_mult", 2.0)))
            lo = max(0.0, float(getattr(rules, "atr_stop_min_pct", 4.0)))
            hi = max(lo, float(getattr(rules, "atr_stop_max_pct", 9.0)))
        except (TypeError, ValueError):
            mult, lo, hi = 2.0, 4.0, 9.0
        mag = max(lo, min(hi, atr * mult))
        base_stop = -mag
    else:
        base_stop = float(rules.hard_stop_pct)

    mode = str(getattr(rules, "regime_overlay", "tighten") or "off").lower()
    if mode in ("tighten", "on") and is_bear_market(market_state):
        try:
            bear = float(getattr(rules, "bear_hard_stop_pct", -5.0))
        except (TypeError, ValueError):
            bear = -5.0
        return max(base_stop, bear)
    return base_stop


def loss_stage(
    return_pct: float,
    rules: ActionRules,
    *,
    hard_stop_pct: float | None = None,
) -> str:
    hard = rules.hard_stop_pct if hard_stop_pct is None else float(hard_stop_pct)
    if return_pct > hard:
        return ""
    if return_pct > rules.missed_stop_pct:
        return STAGE_GOLDEN_STOP
    if return_pct > rules.deep_loss_pct:
        return STAGE_MISSED_STOP
    return STAGE_DEEP_LOSS


def build_missed_stop_guide(
    *,
    return_pct: float,
    price: float,
    avg_price: float,
    weight_pct: float,
    total_score: int | None,
    rules: ActionRules,
    chart: dict | None = None,
    leader_avg_price: float | None = None,
    action_kind: str | None = None,
    hard_stop_pct: float | None = None,
) -> MissedStopGuide:
    """손절선 이하 보유 종목용 탈출 가격·비중 조언 (순수 함수)."""
    hard = rules.hard_stop_pct if hard_stop_pct is None else float(hard_stop_pct)
    stage = loss_stage(return_pct, rules, hard_stop_pct=hard)
    plan = (chart or {}).get("plan") or {}
    metrics = (chart or {}).get("metrics") or {}

    rebound = _pick_rebound_target(price, avg_price, plan, metrics)
    rebound_pct = (rebound / price - 1.0) * 100.0 if price > 0 else 0.0
    expected: float | None = None
    if avg_price > 0:
        expected = (rebound / avg_price - 1.0) * 100.0

    support = plan.get("support") or plan.get("stop")
    support_floor = float(support) * 0.98 if support else 0.0
    buffer_floor = price * (1.0 - rules.final_floor_buffer_pct / 100.0)
    final_floor = int(round(max(support_floor, buffer_floor)))

    if weight_pct < 5.0:
        position_note = (
            f"비중 {weight_pct:.1f}% 소액 — 심리 안정·계좌 단순화를 위해 물타기 없이 정리 검토"
        )
    elif weight_pct >= 15.0:
        position_note = (
            f"비중 {weight_pct:.1f}% 과다 — 물타기 금지, 반등 목표가 도달 시 "
            f"{rules.rebound_exit_ratio:.0%} 우선 축소"
        )
    else:
        position_note = "물타기 금지 — 반등 분할 또는 최종 방어선 이탈 시 전량 정리"

    lines: list[str] = []
    if stage == STAGE_GOLDEN_STOP:
        lines.append(
            f"손실 단계: {stage} (실효 손절선 {hard:+g}%) — "
            f"심층 손실({rules.missed_stop_pct:+g}% 이하) 전 원금 보존을 위해 즉시 전량 손절"
        )
    elif stage == STAGE_MISSED_STOP:
        lines.append(
            f"손실 단계: {stage} ({hard:+g}% 손절 못 함 · {rules.missed_stop_pct:+g}% 이하)"
            + (" — 현재가 투매 자제" if action_kind == REBOUND_EXIT else "")
        )
    else:
        lines.append(f"손실 단계: {stage} ({rules.deep_loss_pct:+g}% 이하)")
    if stage != STAGE_GOLDEN_STOP:
        lines.append(
            f"반등 탈출가: {rebound:,}원 ({rebound_pct:+.1f}% 반등 시"
            + (f" · 예상 수익률 {expected:+.1f}%)" if expected is not None else ")")
        )
        lines.append(f"최종 방어선: {final_floor:,}원 (-{rules.final_floor_buffer_pct:.0f}% 이탈 시 무조건 전량 손절)")
        if leader_avg_price and leader_avg_price > 0:
            lines.append(f"주포 추정 평단 {leader_avg_price:,.0f}원 참고 — 물타기·평단 낮추기 금지")

    return MissedStopGuide(
        stage=stage,
        rebound_target_price=rebound,
        rebound_target_pct=round(rebound_pct, 2),
        expected_return_at_target=round(expected, 2) if expected is not None else None,
        final_floor_price=final_floor,
        position_note=position_note,
        guide_lines=tuple(lines[:4]),
    )


def _pick_rebound_target(price: float, avg_price: float, plan: dict, metrics: dict) -> int:
    candidates: list[float] = []
    for key in ("target", "resistance"):
        val = plan.get(key)
        if val:
            candidates.append(float(val))
    ma20 = metrics.get("ma20")
    if ma20:
        candidates.append(float(ma20))
    if candidates:
        rebound = max(candidates)
    else:
        rebound = price * 1.07
    if avg_price > 0 and rebound > avg_price:
        rebound = avg_price
    return max(int(round(rebound)), int(round(price)) + 1)


def _loss_zone_action(
    return_pct: float, total_score: int | None, rules: ActionRules
) -> tuple[str, str]:
    """(kind, reason_suffix) for return_pct <= hard_stop_pct and past golden window."""
    ret = f"수익률 {return_pct:+.2f}%"
    score_txt = f"점수 {total_score}" if total_score is not None else "점수 산출 실패"

    if return_pct > rules.deep_loss_pct:
        if total_score is None:
            return MISSED_STOP_EXIT, f"{ret} · {score_txt} — 데이터 부재, 방치 금지 정리"
        if total_score >= rules.rebound_min_score:
            return REBOUND_EXIT, f"{ret} (손절 골든타임 경과) & {score_txt} ≥ {rules.rebound_min_score} -> 반등 목표가 분할 청산"
        if total_score >= rules.collapse_max_score:
            return REBOUND_EXIT, f"{ret} & {score_txt} ({rules.collapse_max_score}~{rules.rebound_min_score - 1}) -> 단기 반등 시 비중 축소"
        return MISSED_STOP_EXIT, f"{ret} & {score_txt} < {rules.collapse_max_score} -> 추세 붕괴·정리 권장"

    deep_threshold = rules.rebound_min_score + 5
    if total_score is not None and total_score >= deep_threshold:
        return DEEP_LOSS_HOLD, (
            f"{ret} (심층 침체) & {score_txt} ≥ {deep_threshold} -> 극단 낙폭·수급 회복, 단계적 축소"
        )
    return MISSED_STOP_EXIT, f"{ret} (심층 침체) & {score_txt if total_score is not None else '점수 없음'} -> 기회비용 회수 정리"


def determine_position_action(
    return_pct: float,
    total_score: int | None,
    rules: ActionRules | None = None,
) -> PositionAction:
    """실시간 수익률(%) + 종합 점수(0~100, 없으면 None) → 대응 액션."""
    r = rules or ActionRules()
    label = r.labels()
    ret = f"수익률 {return_pct:+.2f}%"

    if return_pct >= r.take_profit_pct:
        return PositionAction(
            FULL_TAKE,
            label[FULL_TAKE],
            f"{ret} ≥ 익절선 {r.take_profit_pct:+g}% -> 점수와 무관하게 전량 익절",
        )

    if return_pct >= r.partial_take_pct:
        return PositionAction(
            PARTIAL_TAKE,
            label[PARTIAL_TAKE],
            (
                f"{ret} ≥ 부분익절선 {r.partial_take_pct:+g}% "
                f"(전량 {r.take_profit_pct:+g}% 미만) -> {r.partial_sell_ratio:.0%} 부분 매도·잔량 익절선 감시"
            ),
        )

    if return_pct <= r.hard_stop_pct:
        if return_pct > r.missed_stop_pct:
            return PositionAction(
                FULL_STOP,
                label[FULL_STOP],
                f"{ret} ≤ 손절선 {r.hard_stop_pct:+g}% (손절 골든타임 이내) -> 심층 하락 전 전량 손절",
            )
        kind, suffix = _loss_zone_action(return_pct, total_score, r)
        return PositionAction(kind, label[kind], suffix)

    if total_score is None:
        return PositionAction(HOLD, label[HOLD], f"{ret} · 종합 점수 산출 실패 -> 손절선·익절선만 감시")

    score = f"점수 {total_score}"
    if return_pct > 0 and total_score >= r.hold_score:
        return PositionAction(STRONG_HOLD, label[STRONG_HOLD], f"수익 중 & {score} ≥ {r.hold_score} -> 추세 끝까지 보유")
    if return_pct <= 0 and total_score < r.exit_score:
        return PositionAction(REDUCE, label[REDUCE], f"손실 구간 & {score} < {r.exit_score} -> 비중 축소로 손실 최소화")
    if return_pct > 0:
        note = f"수익 중 · {score} (강력 보유 {r.hold_score} 미만) -> 보유하며 익절선 {r.take_profit_pct:+g}%·점수 이탈 감시"
    else:
        note = f"손실 구간이나 {score} ≥ {r.exit_score} -> 손절선 {r.hard_stop_pct:+g}% 이탈 시 대응 규칙 적용"
    return PositionAction(HOLD, label[HOLD], note)


def _mfe_giveback_eligible(
    return_pct: float,
    days_held: int | None,
    rules: ActionRules,
    mfe_pct: float | None,
) -> bool:
    """돌파 실패 후 고점 반납 — holding_days·저수익·MFE·반납폭 조건."""
    if mfe_pct is None or days_held is None:
        return False
    try:
        mfe = float(mfe_pct)
    except (TypeError, ValueError):
        return False
    need = float(getattr(rules, "stagnant_mfe_giveback_pct", 2.5) or 0.0)
    if need <= 0 or mfe < need:
        return False
    if days_held < int(rules.stagnant_days):
        return False
    if return_pct > float(rules.stagnant_max_return_pct):
        return False
    giveback = mfe - float(return_pct)
    return giveback + 1e-9 >= need


def stagnant_base_eligible(
    action: PositionAction,
    return_pct: float,
    days_held: int | None,
    rules: ActionRules | None = None,
    *,
    mfe_pct: float | None = None,
) -> bool:
    """점수·부분익절 보호 제외 — 횡보 청산 기본 조건(또는 MFE 반납)만."""
    r = rules or ActionRules()
    if not r.stagnant_exit or days_held is None:
        return False
    if action.kind not in (HOLD, STRONG_HOLD):
        return False
    classic = days_held >= r.stagnant_days and return_pct <= r.stagnant_max_return_pct
    mfe_ok = _mfe_giveback_eligible(return_pct, days_held, r, mfe_pct)
    return bool(classic or mfe_ok)


def apply_stagnant_overlay(
    action: PositionAction,
    return_pct: float,
    days_held: int | None,
    rules: ActionRules | None = None,
    *,
    total_score: int | None = None,
    partial_stage: int = 0,
    mfe_pct: float | None = None,
) -> PositionAction:
    """HOLD/STRONG_HOLD 이면서 N일·저수익이면 정체 보유 조언으로 교체 (주문 없음).

    total_score ≥ stagnant_protect_min_score 또는 partial_stage≥1 이면 유예.
    MFE 고점반납(≥ stagnant_mfe_giveback_pct)은 고점수 유예를 덮어쓰되, 부분익절 진행 중이면 유예 유지.
    total_score is None 이면 점수 유예 없이 기존 규칙 적용.
    """
    r = rules or ActionRules()
    if not stagnant_base_eligible(action, return_pct, days_held, r, mfe_pct=mfe_pct):
        return action
    if bool(r.stagnant_require_non_partial) and int(partial_stage or 0) >= 1:
        return action
    mfe_hit = _mfe_giveback_eligible(return_pct, days_held, r, mfe_pct)
    if (
        not mfe_hit
        and total_score is not None
        and total_score >= int(r.stagnant_protect_min_score)
    ):
        return action
    label = r.labels()[STAGNANT_EXIT]
    if mfe_hit:
        try:
            mfe_v = float(mfe_pct)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            mfe_v = 0.0
        giveback = mfe_v - float(return_pct)
        reason = (
            f"보유 {days_held}일, MFE {mfe_v:+.2f}% -> 현재 {return_pct:+.2f}% "
            f"(반납 {giveback:.1f}%p >= {r.stagnant_mfe_giveback_pct:g}%p) "
            f"-> STAGNANT_MFE_GIVEBACK 교체 권고 (HTS 수동)"
        )
    else:
        reason = (
            f"보유 {days_held}일 ≥ {r.stagnant_days}일 & 수익률 {return_pct:+.2f}% "
            f"≤ {r.stagnant_max_return_pct:+g}% -> 기회비용·비중 재배치 검토 (HTS 수동)"
        )
    return PositionAction(STAGNANT_EXIT, label, reason)


def chart_context_from_item(item) -> dict | None:
    if item is None:
        return None
    chart = item.chart
    plan = getattr(chart, "plan", None) or {}
    metrics = getattr(chart, "metrics", None) or {}
    return {"plan": dict(plan), "metrics": dict(metrics)}


def leader_avg_from_item(item) -> float | None:
    data = getattr(item, "data", None) if item is not None else None
    if data is None:
        return None
    avg = getattr(data, "leader_avg_price", None)
    if avg is None and hasattr(data, "flow"):
        avg = getattr(data.flow, "leader_avg", None) if data.flow else None
    try:
        return float(avg) if avg else None
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# 계좌 분석 (실시간 평가 + 종합 점수 + 액션)
# ---------------------------------------------------------------------------


@dataclass
class PositionAnalysis:
    position: object  # trading.external_account.PositionEval
    weight_pct: float
    action: PositionAction
    item: object | None = None  # trading.recm_total.TotalItem (채점 성공 시)
    score_note: str = ""  # 채점 실패 사유
    missed_guide: MissedStopGuide | None = None

    @property
    def total_score(self) -> int | None:
        return self.item.total if self.item is not None else None

    def score_text(self) -> str:
        if self.item is None:
            return f"산출 실패 ({self.score_note or '사유 미상'})"
        br = self.item.score_breakdown()
        return f"{self.item.total}점 (수급 {br.supply_100} · 차트 {br.chart_100} · 환경·재료 {br.aux_100})"

    def to_dict(self) -> dict:
        """포트폴리오 항목 dict — recommended_action 포함 (AI 전달·외부 사용)."""
        p = self.position
        h = p.holding
        out = {
            "name": h.name or h.code,
            "qty": h.qty,
            "avg_price": round(h.avg_price),
            "price": p.price,
            "return_pct": round(p.return_pct, 2),
            "weight_pct": round(self.weight_pct, 2),
            "pnl_krw": round(p.pnl),
            "total_score": self.total_score,
            "recommended_action": self.action.label,
            "action_reason": self.action.reason,
        }
        g = self.missed_guide
        if g is not None:
            out.update(
                {
                    "loss_stage": g.stage,
                    "rebound_target_price": g.rebound_target_price,
                    "rebound_target_pct": g.rebound_target_pct,
                    "final_floor_price": g.final_floor_price,
                    "guide_summary": g.summary(),
                    "position_note": g.position_note,
                }
            )
        return out


@dataclass
class AccountAnalysis:
    portfolio: object  # trading.external_account.ExternalPortfolio
    rules: ActionRules
    rows: list[PositionAnalysis] = field(default_factory=list)
    diagnosis: object | None = None  # trading.portfolio_advisor.AdvisorResult
    tension_notes: dict[str, str] = field(default_factory=dict)  # WR2 code → stance
    tension_summary: str = ""
    winner_ladder_lines: list[str] = field(default_factory=list)  # WR3
    market_state_label: str = ""  # 대표 국면 (Bear/Bull/…)
    effective_hard_pct: float = -8.0
    stagnant_deferred: int = 0  # 고점수·부분익절로 STAGNANT 유예

    def count(self, kind: str) -> int:
        return sum(1 for r in self.rows if r.action.kind == kind)

    @property
    def scored(self) -> int:
        return sum(1 for r in self.rows if r.item is not None)

    @property
    def guide_count(self) -> int:
        return sum(1 for r in self.rows if r.missed_guide is not None)


def _score_notes(screen) -> dict[str, str]:
    """채점 못 한 종목코드 → 사유 (일봉 실패 · 차트 제외 · 수급 조회 실패)."""
    notes = {h.code: h.error for h in screen.hits if h.error}
    for s in screen.total.skipped:
        notes[s.code] = s.excluded or s.error or "차트 채점 제외"
    for label in screen.total.failed:
        code = label.rsplit("(", 1)[-1].rstrip(")") if "(" in label else label
        notes[code] = "수급 데이터 없음"
    return notes


def analyze_external_account(
    pf, host: str, *, progress: Callable[[str], None] | None = None, rules: ActionRules | None = None
) -> AccountAnalysis:
    """현재가가 있는 보유 종목을 watch analyze 와 같은 방식으로 전부 채점(조건 미통과 포함) → 종목별 액션."""
    from trading.watch_screener import screen_watchlist
    from trading.watchlist_manager import WatchItem

    rules = rules or ActionRules.from_settings()
    items = [WatchItem(p.holding.code, p.holding.name, "") for p in pf.evaluated]
    screen = screen_watchlist(
        host, items, include_all=True, progress=progress, source=f"타사 계좌 [{pf.account}]", log_source=None
    )
    by_code = {i.chart.code: i for i in screen.total.ranked}
    notes = _score_notes(screen)
    out = AccountAnalysis(pf, rules)
    from trading.external_account import holding_days
    from trading.external_watch_state import get_account_state
    from trading.watch_real_rules import (
        apply_concentration_overlay,
        apply_regime_overlay,
        apply_winner_protect,
        enrich_protect_note,
    )

    state = get_account_state(getattr(pf, "account", "") or "")
    bear_seen = False
    deferred = 0
    for p in pf.evaluated:
        item = by_code.get(p.holding.code)
        score = item.total if item else None
        action = determine_position_action(p.return_pct, score, rules)
        code = p.holding.code
        st = state.get(code) or {}
        peak = st.get("peak_pnl_pct")
        try:
            peak_f = float(peak) if peak is not None else None
        except (TypeError, ValueError):
            peak_f = None
        try:
            partial_stage = int(st.get("partial_stage") or 0)
        except (TypeError, ValueError):
            partial_stage = 0
        atr = 0.0
        if item is not None:
            m = getattr(item.chart, "metrics", None) or {}
            try:
                atr = float(m.get("atr_pct") or 0)
            except (TypeError, ValueError):
                atr = 0.0
        atr_arg = atr if atr > 0 else None
        # 승자보호를 횡보 오버레이보다 먼저 — 수익 보호 종목의 조기 STAGNANT 덮어쓰기 방지
        action = apply_winner_protect(
            action,
            p.return_pct,
            peak_pnl_pct=peak_f,
            partial_stage=partial_stage,
            atr_pct=atr,
            rules=rules,
        )
        action = enrich_protect_note(action, avg_price=float(p.holding.avg_price), atr_pct=atr)
        days = holding_days(p.holding)
        stagnant_kw = dict(
            total_score=score,
            partial_stage=partial_stage,
            mfe_pct=peak_f,
        )
        if stagnant_base_eligible(action, p.return_pct, days, rules, mfe_pct=peak_f):
            after = apply_stagnant_overlay(
                action,
                p.return_pct,
                days,
                rules,
                **stagnant_kw,
            )
            if after.kind != STAGNANT_EXIT and (
                (score is not None and score >= rules.stagnant_protect_min_score)
                or (rules.stagnant_require_non_partial and partial_stage >= 1)
            ):
                deferred += 1
            action = after
        else:
            action = apply_stagnant_overlay(
                action,
                p.return_pct,
                days,
                rules,
                **stagnant_kw,
            )
        weight = pf.weight_pct(p)
        action = apply_concentration_overlay(action, weight, rules=rules)
        market_state = ""
        market_panic = False
        if item is not None:
            market_panic = bool(getattr(item.chart, "market_panic", False))
            market_state = str(getattr(item.chart, "regime_label", "") or "")
        if is_bear_market(market_state):
            bear_seen = True
        action = apply_regime_overlay(
            action,
            p.return_pct,
            market_state=market_state,
            market_panic=market_panic,
            rules=rules,
        )
        guide = None
        hard = effective_hard_stop_pct(rules, market_state, atr_arg)
        if p.return_pct <= hard:
            guide = build_missed_stop_guide(
                return_pct=p.return_pct,
                price=float(p.price),
                avg_price=float(p.holding.avg_price),
                weight_pct=weight,
                total_score=score,
                rules=rules,
                chart=chart_context_from_item(item),
                leader_avg_price=leader_avg_from_item(item),
                action_kind=action.kind,
                hard_stop_pct=hard,
            )
        out.rows.append(
            PositionAnalysis(
                p,
                weight,
                action,
                item,
                "" if item else notes.get(p.holding.code, "채점 결과 없음"),
                guide,
            )
        )
    out.stagnant_deferred = deferred
    if bear_seen:
        out.market_state_label = "Bear"
        out.effective_hard_pct = effective_hard_stop_pct(rules, "Bear")
    else:
        out.market_state_label = "Neutral/Bull"
        out.effective_hard_pct = effective_hard_stop_pct(rules, "")
    from trading.signal_log import record_position_actions

    record_position_actions(out)
    return out


def format_overlay_checkup(analysis: AccountAnalysis) -> list[str]:
    """타사 계좌 포지션 대응·오버레이 점검 텔레그램 블록 (이모지 없음)."""
    from trading.report_format import SEP

    rules = analysis.rules
    hard = analysis.effective_hard_pct
    state = analysis.market_state_label or "Neutral"
    guides = analysis.guide_count
    stagnant_n = analysis.count(STAGNANT_EXIT)
    deferred = int(analysis.stagnant_deferred or 0)
    mfe_n = sum(
        1
        for r in analysis.rows
        if r.action.kind == STAGNANT_EXIT and "STAGNANT_MFE_GIVEBACK" in (r.action.reason or "")
    )
    atr_on = bool(getattr(rules, "atr_stop_enabled", True))
    lines = [
        SEP,
        "[1] 보유종목 ATR 손절 및 횡보반납 진단",
        (
            f"* 시장국면: {state} (오버레이 {rules.regime_overlay}, "
            f"실효손절 {hard:+.1f}%"
            + (f", Bear상한 {rules.bear_hard_stop_pct:+.1f}%" if is_bear_market(state) else "")
            + f", ATR손절 {'ON' if atr_on else 'OFF'})"
        ),
        f"* 횡보 청산(STAGNANT_EXIT): {stagnant_n}건 (MFE반납 {mfe_n} · 고점수/부분익절 유예 {deferred}건 · 가이드 {guides})",
    ]
    urgent = [
        r
        for r in analysis.rows
        if r.missed_guide is not None and r.position.return_pct <= hard
    ]
    for r in urgent[:5]:
        p = r.position
        name = p.holding.name or p.holding.code
        lines.append(
            f"- {p.holding.code}: {name} 수익률 {p.return_pct:+.2f}% -> "
            f"실효손절 {hard:+.1f}% 이탈 · FULL_STOP/가이드"
        )
    for r in analysis.rows:
        if r.action.kind != STAGNANT_EXIT:
            continue
        if "STAGNANT_MFE_GIVEBACK" not in (r.action.reason or ""):
            continue
        p = r.position
        lines.append(f"- {p.holding.code}: {r.action.reason}")
        if len([ln for ln in lines if ln.startswith("- ")]) >= 8:
            break
    lines.append(
        f"> 요약: ATR 동적손절·MFE 반납 횡보 진단 완료 (긴급 {len(urgent)} · MFE반납 {mfe_n})"
    )
    lines.append(SEP)
    return lines