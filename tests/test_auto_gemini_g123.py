"""auto Gemini G1 sell apply · G2 buy gate · G3 position advisor.  python -m unittest tests.test_auto_gemini_g123"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading.auto_sell import PendingSell, apply_review_to_pending
from trading.expert_review import ExpertVerdict, ReviewResult


def _pending(code: str, qty: int = 10) -> PendingSell:
    return PendingSell(code, "테스트", qty, 10000, 9000, 70, "비중 축소", 2, qty, 0, 2, qty)


class ApplyReviewSellTest(unittest.TestCase):
    def test_soft_caution_halves_reject_excludes(self) -> None:
        a = _pending("A", 10)
        b = _pending("B", 9)
        c = _pending("C", 8)
        review = ReviewResult(
            verdicts={
                "A": ExpertVerdict("A", "CAUTION", 70, "축소"),
                "B": ExpertVerdict("B", "REJECT", 80, "보류"),
                "C": ExpertVerdict("C", "APPROVE", 90, "실행"),
            }
        )
        kept, excluded = apply_review_to_pending([a, b, c], review, "soft")
        self.assertEqual({p.code for p in kept}, {"A", "C"})
        self.assertEqual(kept[0].qty, 5)
        self.assertEqual(kept[0].orig_qty, 10)
        self.assertEqual([p.code for p in excluded], ["B"])

    def test_strict_reject_y_excluded(self) -> None:
        b = _pending("B", 9)
        review = ReviewResult(verdicts={"B": ExpertVerdict("B", "REJECT", 80, "보류")})
        kept, excluded = apply_review_to_pending([b], review, "strict")
        self.assertEqual(len(kept), 1)
        self.assertTrue(kept[0].y_excluded)
        self.assertEqual(excluded, [])

    def test_skip_fail_open(self) -> None:
        a = _pending("A", 10)
        kept, excluded = apply_review_to_pending([a], ReviewResult(skipped="quota"), "soft")
        self.assertEqual(kept[0].qty, 10)
        self.assertEqual(excluded, [])


class BuyGeminiGateTest(unittest.TestCase):
    def test_confirm_reject_and_caution(self) -> None:
        from trading.auto_buy import AutoBuyResult, BuyCandidate, apply_buy_gemini_gate

        result = AutoBuyResult(1_000_000, "0", 50)
        result.ranked = [
            BuyCandidate(1, "A", "A", 55, 40, 1000, 10000),
            BuyCandidate(2, "B", "B", 58, 40, 1000, 10000),
            BuyCandidate(3, "C", "C", 70, 40, 1000, 10000),  # above band → no gate
        ]
        review = ReviewResult(
            verdicts={
                "A": ExpertVerdict("A", "REJECT", 80, "추격"),
                "B": ExpertVerdict("B", "CAUTION", 60, "축소"),
            }
        )
        cfg = {
            "gemini_gate": "confirm",
            "gemini_band_max": 64,
            "auto_place_above": 65,
            "gemini_reject_soften": True,
        }
        with mock.patch("trading.expert_review.review_orders", return_value=review):
            apply_buy_gemini_gate(result, cfg)
        by = {c.code: c for c in result.ranked}
        self.assertEqual(by["A"].skip, "")
        self.assertAlmostEqual(by["A"].gemini_scale, 0.5)
        self.assertIn("REJECT→½", by["A"].note)
        self.assertEqual(by["B"].gemini_scale, 0.5)
        self.assertEqual(by["C"].gemini_scale, 1.0)
        self.assertIn("REJECT", result.gemini_gate_summary)


class AutoPositionAdvisorTest(unittest.TestCase):
    def test_format_and_skip(self) -> None:
        from trading.auto_position_advisor import AutoBookReview
        from trading.portfolio_advisor import AdvisorResult

        text = AutoBookReview(AdvisorResult(skipped="보유 종목 없음"), positions=0).format()
        self.assertIn("SKIP", text)
        text2 = AutoBookReview(
            AdvisorResult(bullets=["[보유] 관망", "[비중축소] X"], model="m"), positions=2
        ).format()
        self.assertIn("[보유]", text2)

    def test_settings_defaults(self) -> None:
        from utils.settings import get_auto_buy_settings, get_auto_position_advisor, get_auto_sell_settings

        self.assertEqual(get_auto_sell_settings()["gemini_action"], "soft")
        buy = get_auto_buy_settings()
        self.assertEqual(buy["gemini_gate"], "confirm")
        self.assertEqual(buy["gemini_band_max"], 64)
        adv = get_auto_position_advisor()
        self.assertTrue(adv["enabled"])
        self.assertIn("11:00", adv["schedule"])


if __name__ == "__main__":
    unittest.main()
