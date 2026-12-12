"""watch real WR4 부분익절 · WR5 soft-exit 규칙 · WR6 정체.  python -m unittest tests.test_watch_real_wr456"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading.external_account import Holding, holding_days, merge_lots, today_opened_at
from trading.external_exit_pending import (
    SoftExitItem,
    extract_soft_exits,
    merge_soft_exits,
    offer_from_analysis,
    seed_soft_exits_from_actions,
    sort_soft_exit_urgency,
)
from trading.position_action import (
    ActionRules,
    FULL_STOP,
    FULL_TAKE,
    HOLD,
    PARTIAL_TAKE,
    STAGNANT_EXIT,
    STRONG_HOLD,
    apply_stagnant_overlay,
    determine_position_action,
)


class PartialTakeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = ActionRules(take_profit_pct=20.0, partial_take_pct=8.0, partial_sell_ratio=0.5, hold_score=70)

    def test_partial_between_and_full(self) -> None:
        self.assertEqual(determine_position_action(8.0, 90, self.rules).kind, PARTIAL_TAKE)
        self.assertEqual(determine_position_action(19.9, 40, self.rules).kind, PARTIAL_TAKE)
        self.assertEqual(determine_position_action(20.0, 40, self.rules).kind, FULL_TAKE)

    def test_below_partial_still_strong_hold(self) -> None:
        self.assertEqual(determine_position_action(7.9, 80, self.rules).kind, STRONG_HOLD)


class SoftExitRuleTest(unittest.TestCase):
    def _row(self, code: str, kind: str, pnl: float, name: str = "", change_pct: float | None = -1.5) -> SimpleNamespace:
        action = SimpleNamespace(kind=kind, reason=f"{kind} reason", label=kind)
        holding = SimpleNamespace(code=code, name=name or code)
        position = SimpleNamespace(holding=holding, return_pct=pnl, price=10000, change_pct=change_pct)
        return SimpleNamespace(position=position, action=action, item=None, weight_pct=10.0)

    def test_seed_and_urgency(self) -> None:
        analysis = SimpleNamespace(
            rows=[
                self._row("A", PARTIAL_TAKE, 10.0, change_pct=1.5),
                self._row("B", FULL_STOP, -9.0),
                self._row("C", STAGNANT_EXIT, 0.5, change_pct=-1.5),
            ],
            diagnosis=None,
            portfolio=SimpleNamespace(account="한투"),
        )
        with mock.patch("trading.watch_real_rules.session_phase", return_value="active"):
            seeded = seed_soft_exits_from_actions(analysis)
        self.assertEqual(len(seeded), 3)
        ordered = sort_soft_exit_urgency(seeded)
        self.assertEqual(ordered[0].code, "B")
        self.assertEqual(ordered[0].urgency_tier, 0)

    def test_merge_prefers_ai_bullet(self) -> None:
        rule = [SoftExitItem("A", "가", "[익절]", "rule text", 8.0, action_kind=PARTIAL_TAKE)]
        ai = [SoftExitItem("A", "가", "[익절]", "AI says take", 8.0)]
        merged = merge_soft_exits(ai, rule)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].bullet, "AI says take")
        self.assertEqual(merged[0].action_kind, PARTIAL_TAKE)

    def test_offer_without_gemini_bullets(self) -> None:
        analysis = SimpleNamespace(
            rows=[self._row("X", FULL_STOP, -10.0, name="테스트")],
            diagnosis=SimpleNamespace(bullets=[]),
            portfolio=SimpleNamespace(account="삼증"),
        )
        cfg = {
            "soft_exit_pending": "checklist",
            "soft_exit_rule_seed": True,
            "soft_exit_urgency_sort": True,
            "soft_exit_timeout_sec": 120,
            "soft_exit_rank": "off",
        }
        with mock.patch("utils.settings.get_portfolio_advisor", return_value=cfg), mock.patch(
            "trading.watch_real_rules.session_phase", return_value="active"
        ):
            text = offer_from_analysis(analysis)
        self.assertIn("소프트 청산 체크리스트", text)
        self.assertIn("[매도]", text)


class StagnantTest(unittest.TestCase):
    def test_holding_days(self) -> None:
        h = Holding("005930", "삼성", 1, 1000.0, opened_at="2026-11-27")
        self.assertEqual(holding_days(h, today="2026-12-02", business_days=False), 5)

    def test_merge_keeps_opened_at(self) -> None:
        a = Holding("005930", "삼성", 10, 1000.0, opened_at="2026-01-01")
        b = Holding("005930", "삼성", 5, 1200.0, opened_at="2026-06-01")
        merged = merge_lots([a, b])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].opened_at, "2026-01-01")
        self.assertEqual(merged[0].qty, 15)

    def test_overlay(self) -> None:
        # 점수 유예 없이(None) 기존 STAGNANT 동작 유지
        rules = ActionRules(
            stagnant_exit=True,
            stagnant_days=5,
            stagnant_max_return_pct=1.0,
            hold_score=70,
            stagnant_protect_min_score=75,
        )
        hold = determine_position_action(0.5, 80, rules)
        self.assertEqual(hold.kind, STRONG_HOLD)
        out = apply_stagnant_overlay(hold, 0.5, 5, rules, total_score=None)
        self.assertEqual(out.kind, STAGNANT_EXIT)
        keep = apply_stagnant_overlay(hold, 0.5, 4, rules, total_score=None)
        self.assertEqual(keep.kind, STRONG_HOLD)
        # 손절/익절 계열은 overlay 안 함
        stop = determine_position_action(-9.0, 50, rules)
        self.assertEqual(stop.kind, FULL_STOP)
        self.assertEqual(apply_stagnant_overlay(stop, -9.0, 30, rules).kind, FULL_STOP)

    def test_new_holding_gets_opened_at(self) -> None:
        h = Holding("000660", "하이닉스", 1, 100.0)
        merged = merge_lots([h])
        self.assertEqual(merged[0].opened_at, today_opened_at())


class SettingsKeysTest(unittest.TestCase):
    def test_keys(self) -> None:
        from utils.settings import get_portfolio_advisor, get_position_action

        pa = get_position_action()
        self.assertIn("partial_take_pct", pa)
        self.assertIn("stagnant_days", pa)
        adv = get_portfolio_advisor()
        self.assertTrue(adv.get("soft_exit_rule_seed"))
        self.assertTrue(adv.get("soft_exit_urgency_sort"))


if __name__ == "__main__":
    unittest.main()
