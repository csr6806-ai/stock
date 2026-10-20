"""타사 계좌 포지션 대응 (watch real anal {계좌}) — 실시간 수익률 최우선 + 종합 점수(Total Score) 보조 → 기계적 액션.

  판단 순서 (위에서 먼저 걸리는 규칙 적용, 임계값은 settings position_action):
    1. 수익률 ≤ hard_stop_pct(-8%)          → 전량 손절   (점수와 무관 · 계좌 붕괴 방지)
    2. 수익률 ≥ take_profit_pct(+20%)       → 전량 익절   (점수와 무관 · 목표 수익 확정)
    3. 수익률 > 0 & 점수 ≥ hold_score(70)   → 강력 보유   (Let Profit Run)
    4. 수익률 ≤ 0 & 점수 < exit_score(60)   → 비중 축소   (손실 최소화)
    5. 그 외                                → 보유 관망
  종합 점수는 watch analyze 와 같은 recmtotal 채점 (수급 55 · 차트 25 · 섹터·시황·유동성·재료 각 5%, 0~100).
  점수를 못 구한 종목(ETF 수급 없음 등)은 1·2번(손절선·익절선)만 적용하고 나머지는 보유 관망으로 둔다.
  PARTIAL_TAKE(부분 매도)는 예전 규칙의 기록·라벨 호환용으로만 남아 있다.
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
ACTION_ORDER = (FULL_STOP, FULL_TAKE, REDUCE, STRONG_HOLD, HOLD)  # 요약·AI 전달 시 긴급도 순


@dataclass(frozen=True)
class ActionRules:
    hard_stop_pct: float = -8.0
    take_profit_pct: float = 20.0
    exit_score: int = 60
    hold_score: int = 70
    partial_sell_ratio: float = 0.5

    @classmethod
    def from_settings(cls) -> ActionRules:
        from utils.settings import get_position_action

        cfg = get_position_action()
        base = cls()
        return cls(
            hard_stop_pct=float(cfg.get("hard_stop_pct", base.hard_stop_pct)),
            take_profit_pct=float(cfg.get("take_profit_pct", base.take_profit_pct)),
            exit_score=int(cfg.get("exit_score", base.exit_score)),
            hold_score=int(cfg.get("hold_score", base.hold_score)),
            partial_sell_ratio=float(cfg.get("partial_sell_ratio", base.partial_sell_ratio)),
        )

    def labels(self) -> dict[str, str]:
        return {
            FULL_STOP: "전량 손절",
            FULL_TAKE: "전량 익절",
            PARTIAL_TAKE: f"부분 매도 {self.partial_sell_ratio:.0%}",
            STRONG_HOLD: "강력 보유",
            REDUCE: "비중 축소",
            HOLD: "보유 관망",
        }

    def text(self) -> str:
        return (
            f"손절 수익률≤{self.hard_stop_pct:+g}% (점수 무관) · "
            f"익절 수익률≥{self.take_profit_pct:+g}% -> 전량 익절 (점수 무관) · "
            f"수익 & 점수≥{self.hold_score} -> 강력 보유 · 손실 & 점수<{self.exit_score} -> 비중 축소"
        )


@dataclass(frozen=True)
class PositionAction:
    kind: str
    label: str
    reason: str

    @property
    def tag(self) -> str:
        return f"[{self.label}]"


def determine_position_action(
    return_pct: float, total_score: int | None, rules: ActionRules | None = None
) -> PositionAction:
    """실시간 수익률(%) + 종합 점수(0~100, 없으면 None) → 대응 액션. 수익률 규칙이 점수보다 먼저다."""
    r = rules or ActionRules()
    label = r.labels()
    ret = f"수익률 {return_pct:+.2f}%"
    if return_pct <= r.hard_stop_pct:
        return PositionAction(FULL_STOP, label[FULL_STOP], f"{ret} ≤ 손절선 {r.hard_stop_pct:+g}% -> 점수와 무관하게 전량 손절")
    if return_pct >= r.take_profit_pct:
        return PositionAction(FULL_TAKE, label[FULL_TAKE], f"{ret} ≥ 익절선 {r.take_profit_pct:+g}% -> 점수와 무관하게 전량 익절")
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
        note = f"손실 구간이나 {score} ≥ {r.exit_score} -> 손절선 {r.hard_stop_pct:+g}% 이탈 시 전량 손절"
    return PositionAction(HOLD, label[HOLD], note)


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
        return {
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


@dataclass
class AccountAnalysis:
    portfolio: object  # trading.external_account.ExternalPortfolio
    rules: ActionRules
    rows: list[PositionAnalysis] = field(default_factory=list)  # 비중 높은 순 (현재가 실패 종목 제외)
    diagnosis: object | None = None  # trading.portfolio_advisor.AdvisorResult

    def count(self, kind: str) -> int:
        return sum(1 for r in self.rows if r.action.kind == kind)

    @property
    def scored(self) -> int:
        return sum(1 for r in self.rows if r.item is not None)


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
    for p in pf.evaluated:
        item = by_code.get(p.holding.code)
        action = determine_position_action(p.return_pct, item.total if item else None, rules)
        out.rows.append(
            PositionAnalysis(p, pf.weight_pct(p), action, item, "" if item else notes.get(p.holding.code, "채점 결과 없음"))
        )
    from trading.signal_log import record_position_actions

    record_position_actions(out)
    return out
