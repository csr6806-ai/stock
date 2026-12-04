"""watch real WR7~WR11.  python -m unittest tests.test_watch_real_wr7_11"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trading.position_action import (
    ActionRules,
    HOLD,
    PARTIAL_TAKE,
    PositionAction,
    REDUCE,
    STRONG_HOLD,
    TRAIL_PROTECT,
    determine_position_action,
)
from trading.watch_real_rules import (
    apply_concentration_overlay,
    apply_regime_overlay,
    apply_winner_protect,
)


class WinnerProtectTest(unittest.TestCase):
    def test_trail_on_drawdown(self) -> None:
        base = determine_position_action(10.0, 80, ActionRules())
        self.assertEqual(base.kind, PARTIAL_TAKE)
        with (
            mock.patch(
                "utils.settings.get_position_action",
                return_value={
                    "winner_protect": True,
                    "partial_take_pct": 8.0,
                    "take_profit_pct": 20.0,
                    "trail_protect_ratio": 0.5,
                    "post_partial_breakeven": True,
                },
            ),
            mock.patch("trading.exit_policy.trail_gap_pct", return_value=3.0),
        ):
            out = apply_winner_protect(
                base, 10.0, peak_pnl_pct=16.0, partial_stage=1, atr_pct=2.0, rules=ActionRules()
            )
        self.assertEqual(out.kind, TRAIL_PROTECT)


class ConcentrationTest(unittest.TestCase):
    def test_heavy_weight_reduce(self) -> None:
        action = PositionAction(STRONG_HOLD, "강력 보유", "ok")
        with (
            mock.patch(
                "utils.settings.get_position_action",
                return_value={
                    "concentration_reduce": True,
                    "concentration_reduce_pct": 20,
                    "concentration_sell_ratio": 0.3,
                },
            ),
            mock.patch("utils.settings.get_portfolio_advisor", return_value={"concentration_pct": 20}),
        ):
            out = apply_concentration_overlay(action, 25.0)
        self.assertEqual(out.kind, REDUCE)
        self.assertIn("비중", out.reason)


class RegimeTest(unittest.TestCase):
    def test_bear_tighten(self) -> None:
        action = PositionAction(HOLD, "보유", "ok")
        with mock.patch(
            "utils.settings.get_position_action",
            return_value={"regime_overlay": "tighten", "bear_hard_stop_pct": -5.0, "panic_force_reduce": True},
        ):
            out = apply_regime_overlay(action, -6.0, market_state="Bear", market_panic=False)
        self.assertEqual(out.kind, REDUCE)

    def test_panic_force(self) -> None:
        action = PositionAction(STRONG_HOLD, "강력", "ok")
        with mock.patch(
            "utils.settings.get_position_action",
            return_value={"regime_overlay": "tighten", "bear_hard_stop_pct": -5.0, "panic_force_reduce": True},
        ):
            out = apply_regime_overlay(action, -1.0, market_state="Bull", market_panic=True)
        self.assertEqual(out.kind, REDUCE)


class SoftExitAckStateTest(unittest.TestCase):
    def test_ack_and_suppress(self) -> None:
        import trading.external_watch_state as st

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            with mock.patch.object(st, "_FILE", path):
                st.record_soft_exit_acks(
                    "한투",
                    [SimpleNamespace(code="005930", name="삼성", tag="[익절]", action_kind=PARTIAL_TAKE, bullet="")],
                )
                self.assertTrue(st.is_soft_exit_suppressed("한투", "005930", "[익절]", hours=24))
                self.assertFalse(st.is_soft_exit_suppressed("한투", "005930", "[매도]", hours=24))
                items = st.get_account_state("한투")
                self.assertGreaterEqual(int(items["005930"].get("partial_stage") or 0), 1)


class HighWaterPulseTest(unittest.TestCase):
    def test_update_peak(self) -> None:
        import trading.external_watch_state as st

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            holding = SimpleNamespace(code="A", name="가")
            p1 = SimpleNamespace(holding=holding, return_pct=12.0, price=10000, ok=True)
            with mock.patch.object(st, "_FILE", path):
                st.update_high_water("삼증", [p1])
                peak = float(st.get_account_state("삼증")["A"]["peak_pnl_pct"])
                self.assertAlmostEqual(peak, 12.0)
                p2 = SimpleNamespace(holding=holding, return_pct=8.0, price=9600, ok=True)
                st.update_high_water("삼증", [p2])
                peak2 = float(st.get_account_state("삼증")["A"]["peak_pnl_pct"])
                self.assertAlmostEqual(peak2, 12.0)


class SettingsKeysTest(unittest.TestCase):
    def test_keys(self) -> None:
        from utils.settings import get_portfolio_advisor

        self.assertIn("soft_exit_ack_state", get_portfolio_advisor())
        self.assertIn("soft_exit_suppress_hours", get_portfolio_advisor())


if __name__ == "__main__":
    unittest.main()
