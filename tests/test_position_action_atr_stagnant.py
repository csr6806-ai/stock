"""position_action ATR 동적손절 · MFE 반납 횡보청산. python -m unittest tests.test_position_action_atr_stagnant"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from trading.position_action import (
    HOLD,
    STAGNANT_EXIT,
    ActionRules,
    PositionAction,
    apply_stagnant_overlay,
    effective_hard_stop_pct,
    format_overlay_checkup,
    AccountAnalysis,
)


RULES = ActionRules(
    hard_stop_pct=-8.0,
    bear_hard_stop_pct=-5.0,
    regime_overlay="tighten",
    atr_stop_enabled=True,
    atr_stop_mult=2.0,
    atr_stop_min_pct=4.0,
    atr_stop_max_pct=9.0,
    stagnant_exit=True,
    stagnant_days=5,
    stagnant_max_return_pct=1.0,
    stagnant_protect_min_score=75,
    stagnant_require_non_partial=True,
    stagnant_mfe_giveback_pct=2.5,
)


class AtrHardStopTest(unittest.TestCase):
    def test_atr_hard_stop_clamps_between_min_and_max(self) -> None:
        self.assertAlmostEqual(effective_hard_stop_pct(RULES, "Bull", 1.2), -4.0, places=4)
        self.assertAlmostEqual(effective_hard_stop_pct(RULES, "Bull", 6.0), -9.0, places=4)
        self.assertAlmostEqual(effective_hard_stop_pct(RULES, "Bull", 3.5), -7.0, places=4)

    def test_bear_regime_tightens_atr_stop_without_loosening(self) -> None:
        self.assertAlmostEqual(effective_hard_stop_pct(RULES, "Bear", 3.5), -5.0, places=4)
        self.assertAlmostEqual(effective_hard_stop_pct(RULES, "Bear", 1.2), -4.0, places=4)

    def test_missing_or_zero_atr_falls_back_to_static_hard_stop(self) -> None:
        self.assertEqual(effective_hard_stop_pct(RULES, "Bull", None), -8.0)
        self.assertEqual(effective_hard_stop_pct(RULES, "Bull", 0), -8.0)
        self.assertEqual(effective_hard_stop_pct(RULES, "Bull", -1), -8.0)
        self.assertEqual(effective_hard_stop_pct(RULES, "Bear", None), -5.0)

    def test_two_arg_signature_backward_compatible(self) -> None:
        self.assertEqual(effective_hard_stop_pct(RULES, "Bear"), -5.0)
        self.assertEqual(effective_hard_stop_pct(RULES, "Bull"), -8.0)


class StagnantMfeTest(unittest.TestCase):
    def test_stagnant_mfe_giveback_triggers_exit_even_with_high_score(self) -> None:
        hold = PositionAction(HOLD, "보유 관망", "x")
        out = apply_stagnant_overlay(
            hold,
            1.0,
            6,
            RULES,
            total_score=80,
            partial_stage=0,
            mfe_pct=4.0,
        )
        self.assertEqual(out.kind, STAGNANT_EXIT)
        self.assertIn("STAGNANT_MFE_GIVEBACK", out.reason)

    def test_partial_stage_protects_from_stagnant_mfe_giveback(self) -> None:
        hold = PositionAction(HOLD, "보유 관망", "x")
        out = apply_stagnant_overlay(
            hold,
            1.0,
            6,
            RULES,
            total_score=80,
            partial_stage=1,
            mfe_pct=4.0,
        )
        self.assertEqual(out.kind, HOLD)

    def test_none_mfe_preserves_classic_protect(self) -> None:
        hold = PositionAction(HOLD, "보유 관망", "x")
        out = apply_stagnant_overlay(
            hold, 0.5, 5, RULES, total_score=80, partial_stage=0, mfe_pct=None
        )
        self.assertEqual(out.kind, HOLD)


class FormatTest(unittest.TestCase):
    def test_format_overlay_checkup_emoji_free(self) -> None:
        holding = SimpleNamespace(code="035720", name="카카오", avg_price=50000, qty=10)
        pos = SimpleNamespace(holding=holding, return_pct=0.8, pnl=400, price=50400)
        from trading.position_action import PositionAnalysis

        row = PositionAnalysis(
            position=pos,
            weight_pct=5.0,
            action=PositionAction(
                STAGNANT_EXIT,
                "정체 보유(5일)",
                "보유 6일, MFE +4.1% -> 현재 +0.8% (반납 3.3%p >= 2.5%p) -> STAGNANT_MFE_GIVEBACK 교체 권고 (HTS 수동)",
            ),
            item=None,
            score_note="",
            missed_guide=None,
        )
        pf = SimpleNamespace(account="t", run_at=None, total_pnl=0, total_return_pct=0, total_value=0, failed=[])
        analysis = AccountAnalysis(
            portfolio=pf,
            rules=RULES,
            rows=[row],
            market_state_label="Bear",
            effective_hard_pct=-5.0,
            stagnant_deferred=0,
        )
        text = "\n".join(format_overlay_checkup(analysis))
        self.assertIn("[1] 보유종목 ATR 손절 및 횡보반납 진단", text)
        self.assertIn("====================", text)
        self.assertIn("STAGNANT_MFE_GIVEBACK", text)
        self.assertIn(">", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF]")


if __name__ == "__main__":
    unittest.main()
