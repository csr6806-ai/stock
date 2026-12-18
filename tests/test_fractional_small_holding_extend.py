"""소액 보유(≤500만원) 시 분할 매수 상한 7회 연장 단위 테스트."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from trading.fractional_manager import (
    EXTENDED_BUY_MAX_STEP,
    MAX_STEP,
    SMALL_HOLDING_KRW,
    FractionalState,
    buy_cap_for_holding,
    is_buy_maxed,
    position_notional_krw,
)
from trading.auto_buy import BuyCandidate


class BuyCapForHoldingTest(unittest.TestCase):
    def test_empty_or_zero_uses_default_cap(self) -> None:
        self.assertEqual(buy_cap_for_holding(0), MAX_STEP)
        self.assertEqual(buy_cap_for_holding(-1), MAX_STEP)

    def test_small_holding_allows_extended_cap(self) -> None:
        self.assertEqual(buy_cap_for_holding(1), EXTENDED_BUY_MAX_STEP)
        self.assertEqual(buy_cap_for_holding(SMALL_HOLDING_KRW), EXTENDED_BUY_MAX_STEP)
        # 알테오젠 예시: 3주 × 182,600 ≈ 54만
        self.assertEqual(buy_cap_for_holding(547_800), EXTENDED_BUY_MAX_STEP)

    def test_above_threshold_uses_default_cap(self) -> None:
        self.assertEqual(buy_cap_for_holding(SMALL_HOLDING_KRW + 1), MAX_STEP)
        self.assertEqual(buy_cap_for_holding(10_000_000), MAX_STEP)


class IsBuyMaxedTest(unittest.TestCase):
    def test_default_blocks_at_three(self) -> None:
        self.assertFalse(is_buy_maxed(2, position_krw=0))
        self.assertTrue(is_buy_maxed(3, position_krw=0))
        self.assertTrue(is_buy_maxed(3, position_krw=6_000_000))

    def test_small_holding_allows_up_to_seven(self) -> None:
        self.assertFalse(is_buy_maxed(3, position_krw=547_800))
        self.assertFalse(is_buy_maxed(6, position_krw=4_999_999))
        self.assertTrue(is_buy_maxed(7, position_krw=4_999_999))

    def test_extension_stops_when_holding_grows_past_threshold(self) -> None:
        # 이미 4회 매수했어도 평가가 500만 초과면 즉시 차단
        self.assertTrue(is_buy_maxed(4, position_krw=SMALL_HOLDING_KRW + 1))


class FractionalStateBlockedTest(unittest.TestCase):
    def test_is_buy_blocked_respects_holding(self) -> None:
        st = FractionalState(stock_code="196170", buy_step=3)
        self.assertTrue(st.buy_maxed)  # 보유금액 모를 때 기본 3 기준
        self.assertFalse(st.is_buy_blocked(547_800))
        self.assertTrue(st.is_buy_blocked(6_000_000))


class PositionNotionalTest(unittest.TestCase):
    def test_prefers_evaluation_then_purchase(self) -> None:
        self.assertEqual(position_notional_krw(None), 0)
        self.assertEqual(
            position_notional_krw(SimpleNamespace(evaluation=100, purchase=50, qty=1, price=1)),
            100,
        )
        self.assertEqual(
            position_notional_krw(SimpleNamespace(evaluation=0, purchase=50, qty=1, price=1)),
            50,
        )
        self.assertEqual(
            position_notional_krw(SimpleNamespace(evaluation=0, purchase=0, qty=3, price=182_600)),
            547_800,
        )


class BuyCandidateNextStepTest(unittest.TestCase):
    def test_next_step_respects_extended_cap(self) -> None:
        c = BuyCandidate(
            rank=1,
            code="196170",
            name="알테오젠",
            score=63,
            sd_score=62,
            avg_value=0.0,
            stop=100000,
            step=3,
            buy_step_cap=EXTENDED_BUY_MAX_STEP,
            holding_krw=547_800,
            maxed=False,
        )
        self.assertEqual(c.next_step, 4)
        self.assertIn("4차", c.label)

    def test_maxed_label_when_blocked(self) -> None:
        c = BuyCandidate(
            rank=1,
            code="196170",
            name="알테오젠",
            score=63,
            sd_score=62,
            avg_value=0.0,
            stop=100000,
            step=3,
            buy_step_cap=MAX_STEP,
            holding_krw=6_000_000,
            maxed=True,
        )
        self.assertEqual(c.label, "매수 차단")


if __name__ == "__main__":
    unittest.main()
