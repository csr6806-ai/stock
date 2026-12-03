import unittest

from trading.position_action import (
    ActionRules,
    FULL_TAKE,
    HOLD,
    REDUCE,
    STRONG_HOLD,
    determine_position_action,
)


class TestPositionAction(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = ActionRules(
            take_profit_pct=20.0,
            exit_score=60,
            hold_score=70,
        )

    def test_take_profit(self) -> None:
        action = determine_position_action(25.0, 50, self.rules)
        self.assertEqual(action.kind, FULL_TAKE)

    def test_strong_hold(self) -> None:
        action = determine_position_action(1.0, 80, self.rules)
        self.assertEqual(action.kind, STRONG_HOLD)

    def test_reduce_on_loss_low_score(self) -> None:
        action = determine_position_action(-1.0, 50, self.rules)
        self.assertEqual(action.kind, REDUCE)

    def test_hold_when_score_missing(self) -> None:
        action = determine_position_action(1.0, None, self.rules)
        self.assertEqual(action.kind, HOLD)

    def test_no_temporal_exit_param(self) -> None:
        """시한부 청산 제거 — days_held 인자 없음."""
        with self.assertRaises(TypeError):
            determine_position_action(1.0, 80, self.rules, days_held=4)  # type: ignore[call-arg]


if __name__ == "__main__":
    unittest.main()
