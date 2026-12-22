"""최대예수금 모드 1차 전액 · 리포트.  python -m unittest tests.test_auto_buy_max_deposit_tranche"""

from __future__ import annotations

import unittest
from datetime import datetime
from unittest import mock

from trading.auto_buy import (
    AutoBuyResult,
    BuyCandidate,
    format_report,
    is_max_deposit_mode,
    max_deposit_first_tranche,
)
from trading.fractional_manager import MAX_STEP, tranche_amount
from trading.portfolio_manager import Portfolio


class MaxDepositModeTest(unittest.TestCase):
    def test_threshold_detects_full_deposit(self) -> None:
        cfg = {"max_deposit_mode_threshold": 0.9}
        self.assertTrue(is_max_deposit_mode(94_986_740, 94_986_740, cfg))
        self.assertTrue(is_max_deposit_mode(90_000_000, 100_000_000, cfg))
        self.assertFalse(is_max_deposit_mode(50_000_000, 100_000_000, cfg))
        self.assertFalse(is_max_deposit_mode(0, 100_000_000, cfg))

    def test_first_tranche_full_when_ratio_one(self) -> None:
        target = 19_992_407
        tranche, ratio = max_deposit_first_tranche(target, {"max_deposit_first_tranche_ratio": 1.0})
        self.assertEqual(ratio, 1.0)
        self.assertEqual(tranche, target)
        self.assertGreater(tranche, tranche_amount(target, 0))

    def test_first_tranche_default_is_one_third(self) -> None:
        target = 19_992_407
        with mock.patch(
            "utils.settings.get_auto_buy_settings",
            return_value={"max_deposit_first_tranche_ratio": 1.0 / MAX_STEP},
        ):
            tranche, ratio = max_deposit_first_tranche(target)
        self.assertAlmostEqual(ratio, 1.0 / MAX_STEP)
        self.assertEqual(tranche, tranche_amount(target, 0))

    def test_first_tranche_ratio_floor_is_one_over_max_step(self) -> None:
        target = 9_000_000
        tranche, ratio = max_deposit_first_tranche(
            target, {"max_deposit_first_tranche_ratio": 0.01}
        )
        self.assertAlmostEqual(ratio, 1.0 / MAX_STEP)
        self.assertEqual(tranche, tranche_amount(target, 0))


class BuyCandidateMaxDepositStepTest(unittest.TestCase):
    def test_buy_to_step_overrides_next_step(self) -> None:
        c = BuyCandidate(
            rank=1,
            code="005930",
            name="삼성전자",
            score=70,
            sd_score=60,
            avg_value=100.0,
            stop=9400,
            step=0,
            buy_to_step=MAX_STEP,
            max_deposit_full=True,
        )
        self.assertEqual(c.next_step, MAX_STEP)


class FormatReportMaxDepositTest(unittest.TestCase):
    def _ordered(self, amount: int = 2_436_000) -> BuyCandidate:
        px = 10_000
        qty = max(1, amount // px)
        return BuyCandidate(
            rank=1,
            code="005930",
            name="삼성전자",
            score=55,
            sd_score=50,
            avg_value=100.0,
            stop=6000,
            step=0,
            target_budget=19_992_407,
            price=px,
            order_price=px,
            qty=qty,
            ord_no="99",
            max_deposit_full=True,
            buy_to_step=MAX_STEP,
        )

    def test_report_shows_max_deposit_mode_and_chain(self) -> None:
        c = self._ordered()
        result = AutoBuyResult(
            budget=94_986_740,
            cond_seq="0,1,2",
            min_score=50,
            deposit=94_986_740,
            max_deposit_mode=True,
            run_at=datetime(2026, 12, 17, 14, 15),
            portfolio=Portfolio(94_986_740, 4_975_295, {}),
            ranked=[c],
        )
        with mock.patch("trading.auto_buy.market_panel_lines", return_value=[]), mock.patch(
            "utils.account.get_trading_mode_label", return_value="모의투자"
        ), mock.patch(
            "trading.total_score.weights_text", return_value="차트50 수급50"
        ):
            text = format_report(result)
        self.assertIn("예산 모드: 최대 예수금", text)
        self.assertIn("집행 축소 경로", text)
        self.assertIn("전액 · 최대예수금 1차", text)
        self.assertIn("같은 종목은 하루 1회", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF]")


if __name__ == "__main__":
    unittest.main()
