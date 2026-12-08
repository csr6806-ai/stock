"""진입 필터 유동성 — 개인형 기본 임계값. python -m unittest tests.test_entry_guard_liquidity"""

import unittest
from datetime import datetime

import pandas as pd

from trading import entry_guard as eg
from trading.recm_scoring import exclusion_reason, min_avg_trade_exclude_mil


def _daily(avg_mil: float, today_mil: float = 0.0) -> pd.DataFrame:
    today = datetime.now().strftime("%Y%m%d")
    rows = [{"date": f"2026010{i}", "trade_value": avg_mil} for i in range(1, 10)]
    rows += [{"date": f"202601{i}", "trade_value": avg_mil} for i in range(10, 20)]
    rows.append({"date": today, "trade_value": today_mil or avg_mil})
    return pd.DataFrame(rows)


class LiquidityGuardTest(unittest.TestCase):
    def test_personal_kosdaq_passes_at_5eok(self) -> None:
        cfg = {
            "min_avg_value_kospi_mil": 1500,
            "min_avg_value_kosdaq_mil": 500,
            "min_value_pace": 0.5,
        }
        daily = _daily(600)
        check = eg.check_liquidity(daily, "10", datetime(2026, 3, 2, 14, 0), cfg)
        self.assertTrue(check.ok)

    def test_personal_kosdaq_below_floor_does_not_block(self) -> None:
        cfg = {"min_avg_value_kospi_mil": 1500, "min_avg_value_kosdaq_mil": 500, "min_value_pace": 0.5}
        daily = _daily(400)
        check = eg.check_liquidity(daily, "10", datetime(2026, 3, 2, 14, 0), cfg)
        self.assertTrue(check.ok)
        self.assertFalse(check.severe)
        self.assertIn("매수 차단 없음", check.detail)

    def test_exclude_mil_from_settings(self) -> None:
        from unittest import mock

        with mock.patch("utils.settings.get_entry_guard", return_value={"min_exclude_avg_value_mil": 500}):
            self.assertEqual(min_avg_trade_exclude_mil(), 500.0)
            reason = exclusion_reason(_daily(450), {}, "테스트")
            self.assertIn("유동성 부족", reason)
            self.assertEqual(exclusion_reason(_daily(550), {}, "테스트"), "")


if __name__ == "__main__":
    unittest.main()