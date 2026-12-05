"""WR18 soft-exit size · WR19 budget · WR20 score gate."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from trading.external_exit_pending import SoftExitItem, apply_soft_exit_budget, format_checklist, SoftExitPending
from trading.position_action import FULL_STOP, PARTIAL_TAKE, REDUCE, STAGNANT_EXIT
from trading.watch_real_rules import soft_exit_score_gate, soft_exit_size_hint


class TestWR18Size(unittest.TestCase):
    def test_full_stop_all(self) -> None:
        with patch(
            "utils.settings.get_portfolio_advisor",
            return_value={"soft_exit_stage_boost": 0.25},
        ), patch(
            "utils.settings.get_position_action",
            return_value={"trail_protect_ratio": 0.5, "concentration_sell_ratio": 0.3},
        ):
            ratio, qty, note = soft_exit_size_hint(FULL_STOP, 100)
        self.assertEqual(ratio, 1.0)
        self.assertEqual(qty, 100)
        self.assertIn("100주", note)

    def test_partial_stage_boost(self) -> None:
        with patch(
            "utils.settings.get_portfolio_advisor",
            return_value={"soft_exit_stage_boost": 0.25},
        ), patch(
            "utils.settings.get_position_action",
            return_value={"trail_protect_ratio": 0.5, "concentration_sell_ratio": 0.3},
        ):
            ratio0, qty0, _ = soft_exit_size_hint(PARTIAL_TAKE, 100, partial_stage=0)
            ratio1, qty1, _ = soft_exit_size_hint(PARTIAL_TAKE, 100, partial_stage=1)
        self.assertAlmostEqual(ratio0, 0.5)
        self.assertEqual(qty0, 50)
        self.assertAlmostEqual(ratio1, 0.75)
        self.assertEqual(qty1, 75)


class TestWR19Budget(unittest.TestCase):
    def test_defers_over_cap(self) -> None:
        crit = SoftExitItem(
            "A", "손절", "[매도]", "x", -10.0, action_kind=FULL_STOP, weight_pct=10, suggest_ratio=1.0
        )
        mid1 = SoftExitItem(
            "B", "축소1", "[비중축소]", "x", -2.0, action_kind=REDUCE, weight_pct=20, suggest_ratio=0.5
        )  # cost 10
        mid2 = SoftExitItem(
            "C", "축소2", "[비중축소]", "x", -1.0, action_kind=REDUCE, weight_pct=30, suggest_ratio=0.5
        )  # cost 15 → over
        with patch(
            "utils.settings.get_portfolio_advisor",
            return_value={"soft_exit_budget_gate": True, "soft_exit_budget_weight_pct": 25},
        ):
            kept, used, cap = apply_soft_exit_budget([crit, mid1, mid2])
        self.assertEqual(cap, 25)
        codes = [i.code for i in kept]
        self.assertIn("A", codes)
        self.assertIn("B", codes)
        self.assertNotIn("C", codes)
        self.assertGreater(used, 0)

    def test_checklist_budget_line(self) -> None:
        pending = SoftExitPending(
            "한투",
            [SoftExitItem("A", "x", "[매도]", "b", -8.0, size_note="10주(100%)")],
            budget_used_pct=12.5,
            budget_cap_pct=35,
        )
        text = format_checklist(pending, 300)
        self.assertIn("청산예산", text)
        self.assertIn("권고 10주", text)


class TestWR20Score(unittest.TestCase):
    def test_hold_blocks_reduce(self) -> None:
        allow, note, boost = soft_exit_score_gate(REDUCE, 75, hold_score=70, collapse_max=45)
        self.assertFalse(allow)
        self.assertIn("SCORE_HOLD", note)
        self.assertEqual(boost, 0)

    def test_collapse_escalates(self) -> None:
        allow, note, boost = soft_exit_score_gate(STAGNANT_EXIT, 30, hold_score=70, collapse_max=45)
        self.assertTrue(allow)
        self.assertIn("SCORE_COLLAPSE", note)
        self.assertEqual(boost, 1)

    def test_concentration_exception(self) -> None:
        allow, note, boost = soft_exit_score_gate(
            REDUCE, 80, reason="비중 22% 과다 — 축소", hold_score=70, collapse_max=45
        )
        self.assertTrue(allow)
        self.assertEqual(note, "")
        self.assertEqual(boost, 0)


if __name__ == "__main__":
    unittest.main()
