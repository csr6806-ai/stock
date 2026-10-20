"""와치 추천용 포지션 액션 — 현재가 보유(평단=현재가, 수익률 0%) 가정.

국내·해외 watch recm/analyze 리포트에 공통으로 쓴다.
총점 기준은 recmtotal 결론·auto sell 비중 축소와 맞춘다.
  총점 ≥ 70(매수 긍정적) → 추매
  총점 ≥ 45(관망)       → 보유
  총점 ≥ 30             → 부분매도 1/3
  총점 < 30 또는 치명적 악재 → 전량매도
"""

from __future__ import annotations

from dataclasses import dataclass

from trading.smart_score import NEUTRAL_MIN, POSITIVE_MIN

PARTIAL_MIN = 30  # 이 미만이면 전량
ASSUME_NOTE = "현재가 보유 가정 (평단=현재가 · 수익률 0%)"


@dataclass(frozen=True)
class WatchAction:
    kind: str  # add / hold / partial_sell / full_sell
    label: str
    short: str  # 순위 한 줄용
    reason: str
    thirds: int = 0  # 부분·전량 매도 시 목표 회차 (1|2|3), 추매·보유는 0

    @property
    def line(self) -> str:
        """'🎯 액션(현재가 보유 가정): 🔄 추매 — …'."""
        return f"* 액션({ASSUME_NOTE}): {self.label} — {self.reason}"


def advise_watch_action(
    total: int,
    *,
    news_blocked: bool = False,
    min_score: int = POSITIVE_MIN,
) -> WatchAction:
    """종합 총점 → 보유/추매/부분매도/전량매도."""
    if news_blocked:
        return WatchAction(
            "full_sell",
            "전량매도",
            "전량매도",
            "치명적 악재 → 종합 0점 차단",
            thirds=3,
        )
    if total >= max(min_score, POSITIVE_MIN):
        return WatchAction(
            "add",
            "추매",
            "추매",
            f"총점 {total} ≥ {max(min_score, POSITIVE_MIN)} (매수 긍정적) → 분할 추매 검토",
        )
    if total >= NEUTRAL_MIN:
        return WatchAction(
            "hold",
            "보유",
            "보유",
            f"총점 {total} · 관망 구간({NEUTRAL_MIN}~{POSITIVE_MIN - 1}) → 신규·추매 없이 유지",
        )
    if total >= PARTIAL_MIN:
        return WatchAction(
            "partial_sell",
            "부분매도 1/3",
            "부분1/3",
            f"총점 {total} < {NEUTRAL_MIN} (주의) → 비중 1/3 축소 검토",
            thirds=1,
        )
    return WatchAction(
        "full_sell",
        "전량매도",
        "전량매도",
        f"총점 {total} < {PARTIAL_MIN} → 전량 청산 검토",
        thirds=3,
    )


def action_lines(action: WatchAction) -> list[str]:
    """텔레그램 HTML용 줄 (이스케이프는 호출측)."""
    return [action.line]
