"""하락장 실효 손절 가이드 · 횡보 오버레이 주도주 유예 단위 테스트."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading.position_action import (
    HOLD,
    STAGNANT_EXIT,
    STRONG_HOLD,
    ActionRules,
    PositionAction,
    apply_stagnant_overlay,
    build_missed_stop_guide,
    determine_position_action,
    effective_hard_stop_pct,
    format_overlay_checkup,
    AccountAnalysis,
)
from trading.watch_real_rules import regime_effective_hard_stop


RULES = ActionRules(
    hard_stop_pct=-8.0,
    missed_stop_pct=-15.0,
    bear_hard_stop_pct=-5.0,
    regime_overlay="tighten",
    stagnant_exit=True,
    stagnant_days=5,
    stagnant_max_return_pct=1.0,
    stagnant_protect_min_score=75,
    stagnant_require_non_partial=True,
    hold_score=70,
)


class EffectiveHardStopTest(unittest.TestCase):
    def test_bear_uses_minus_5(self) -> None:
        self.assertEqual(effective_hard_stop_pct(RULES, "Bear"), -5.0)
        self.assertEqual(regime_effective_hard_stop("Bear", rules=RULES), -5.0)

    def test_bull_keeps_minus_8(self) -> None:
        self.assertEqual(effective_hard_stop_pct(RULES, "Bull"), -8.0)
        self.assertEqual(effective_hard_stop_pct(RULES, "Neutral"), -8.0)

    def test_bear_guide_at_minus_6(self) -> None:
        hard = effective_hard_stop_pct(RULES, "Bear")
        self.assertLessEqual(-6.0, hard)  # -6.0% ≤ -5.0% → 가이드 대상
        guide = build_missed_stop_guide(
            return_pct=-6.0,
            price=9400,
            avg_price=10000,
            weight_pct=10.0,
            total_score=50,
            rules=RULES,
            hard_stop_pct=hard,
        )
        self.assertEqual(guide.stage, "손절 골든타임")
        self.assertTrue(any("실효 손절선" in ln for ln in guide.guide_lines))


class StagnantProtectTest(unittest.TestCase):
    def test_high_score_defers(self) -> None:
        hold = determine_position_action(0.5, 80, RULES)
        self.assertEqual(hold.kind, STRONG_HOLD)
        out = apply_stagnant_overlay(hold, 0.5, 5, RULES, total_score=80)
        self.assertEqual(out.kind, STRONG_HOLD)

    def test_partial_stage_defers(self) -> None:
        hold = PositionAction(HOLD, "보유 관망", "x")
        out = apply_stagnant_overlay(
            hold, 0.5, 5, RULES, total_score=50, partial_stage=1
        )
        self.assertEqual(out.kind, HOLD)

    def test_none_score_falls_back_to_stagnant(self) -> None:
        hold = determine_position_action(0.5, 80, RULES)
        out = apply_stagnant_overlay(hold, 0.5, 5, RULES, total_score=None)
        self.assertEqual(out.kind, STAGNANT_EXIT)

    def test_low_score_stagnant(self) -> None:
        hold = determine_position_action(0.5, 72, RULES)
        # 72 < hold_score 70? 0.5 profit & 72 >= 70 → STRONG_HOLD
        # use HOLD explicitly
        hold = PositionAction(HOLD, "보유 관망", "x")
        out = apply_stagnant_overlay(hold, 0.5, 5, RULES, total_score=60)
        self.assertEqual(out.kind, STAGNANT_EXIT)

    def test_missing_settings_keys_fallback(self) -> None:
        with mock.patch(
            "utils.settings.get_position_action",
            return_value={
                "hard_stop_pct": -8.0,
                "missed_stop_pct": -15.0,
                # stagnant_protect_* · bear_* 누락
            },
        ):
            rules = ActionRules.from_settings()
        self.assertEqual(rules.stagnant_protect_min_score, 75)
        self.assertTrue(rules.stagnant_require_non_partial)
        self.assertEqual(rules.bear_hard_stop_pct, -5.0)


class OverlayReportTest(unittest.TestCase):
    def test_format_overlay_checkup(self) -> None:
        holding = SimpleNamespace(code="005930", name="삼성전자", avg_price=10000, qty=10)
        pos = SimpleNamespace(holding=holding, return_pct=-6.2, pnl=-6200, price=9380)
        guide = build_missed_stop_guide(
            return_pct=-6.2,
            price=9380,
            avg_price=10000,
            weight_pct=12.0,
            total_score=40,
            rules=RULES,
            hard_stop_pct=-5.0,
        )
        from trading.position_action import PositionAnalysis

        row = PositionAnalysis(
            position=pos,
            weight_pct=12.0,
            action=PositionAction("full_stop", "전량 손절", "x"),
            item=None,
            score_note="",
            missed_guide=guide,
        )
        pf = SimpleNamespace(account="테스트", run_at=None, total_pnl=0, total_return_pct=0, total_value=0, failed=[])
        analysis = AccountAnalysis(
            portfolio=pf,
            rules=RULES,
            rows=[row],
            market_state_label="Bear",
            effective_hard_pct=-5.0,
            stagnant_deferred=2,
        )
        text = "\n".join(format_overlay_checkup(analysis))
        self.assertIn("[1] 보유종목 ATR 손절 및 횡보반납 진단", text)
        self.assertIn("시장국면: Bear", text)
        self.assertIn("실효손절 -5.0%", text)
        self.assertIn("고점수/부분익절 유예 2건", text)
        self.assertIn("005930", text)
        self.assertIn("-6.20%", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF]")


if __name__ == "__main__":
    unittest.main()
