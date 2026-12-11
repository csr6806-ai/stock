"""매매 비용(수수료·세금) 중앙 모듈 단위 테스트."""

from __future__ import annotations

import unittest
from unittest import mock

from utils import trade_costs as tc


class MaxAffordableQtyTest(unittest.TestCase):
    def test_fee_reduces_qty(self) -> None:
        # 100,000원 · 10,000원 → 수수료 반영 시 9주
        self.assertEqual(tc.max_affordable_qty(100_000, 10_000), 9)

    def test_zero_inputs(self) -> None:
        self.assertEqual(tc.max_affordable_qty(0, 10_000), 0)
        self.assertEqual(tc.max_affordable_qty(100_000, 0), 0)


class NetReturnTest(unittest.TestCase):
    def test_small_gain_is_net_loss(self) -> None:
        # 명목 +0.15% 매도 → 세후 손실
        net = tc.net_return_pct(10_000, 10_015)
        self.assertLess(net, 0.0)
        gross = (10_015 / 10_000 - 1) * 100
        self.assertGreater(gross, 0.0)

    def test_sufficient_gain_is_net_profit(self) -> None:
        # +1% 정도면 세후도 흑자
        self.assertGreater(tc.net_return_pct(10_000, 10_100), 0.0)

    def test_net_pnl_won_sign(self) -> None:
        self.assertLess(tc.net_pnl_won(10_000, 10_015, 10), 0)
        self.assertGreater(tc.net_pnl_won(10_000, 10_100, 10), 0)


class BreakevenSellPriceTest(unittest.TestCase):
    def test_above_entry_and_aligned(self) -> None:
        be = tc.breakeven_sell_price(10_000, extra_pct=0.3)
        self.assertGreaterEqual(be, 10_000)
        # 세후 +0.3% 이상이 되도록 충분히 위
        self.assertGreaterEqual(tc.net_return_pct(10_000, be), 0.3 - 1e-6)

    def test_exit_policy_breakeven_uses_costs(self) -> None:
        from trading.exit_policy import breakeven

        price = breakeven(10_000, {"breakeven_pct": 0.3})
        self.assertGreaterEqual(tc.net_return_pct(10_000, price), 0.3 - 1e-6)


class RoundtripCostTest(unittest.TestCase):
    def test_matches_defaults(self) -> None:
        # 0.015+0.015+0.18+0.09 = 0.30
        self.assertAlmostEqual(tc.roundtrip_cost_pct(include_slippage=True), 0.30, places=4)
        self.assertAlmostEqual(tc.roundtrip_cost_pct(include_slippage=False), 0.21, places=4)


class SettingsFallbackTest(unittest.TestCase):
    def test_missing_trade_costs_block(self) -> None:
        with mock.patch("utils.settings.load_settings", return_value={}), mock.patch(
            "utils.settings.load_json", return_value={}
        ):
            c = tc.get_trade_costs()
        self.assertEqual(c["buy_fee_pct"], 0.015)
        self.assertEqual(c["sell_tax_pct"], 0.18)


class TradeReviewNetExpectancyTest(unittest.TestCase):
    def test_round_trip_uses_net(self) -> None:
        from datetime import datetime

        from trading.trade_review import RoundTrip, expectancy_pct, trip_stats

        trip = RoundTrip(
            name="테스트",
            qty=10,
            entry_time=datetime(2026, 1, 1),
            entry_price=10_000,
            exit_time=datetime(2026, 1, 2),
            exit_price=10_015,
            entry_strategy="auto_buy",
            exit_strategy="manual",
        )
        self.assertGreater(trip.gross_pnl_pct, 0)
        self.assertLess(trip.pnl_pct, 0)
        self.assertLess(trip.pnl, 0)
        stats = trip_stats([trip])
        self.assertIsNotNone(stats)
        self.assertEqual(stats.wins, 0)
        exp = expectancy_pct(stats)
        self.assertIsNotNone(exp)
        self.assertLess(exp, 0)


class ReportFormatTest(unittest.TestCase):
    def test_costs_report_no_emoji(self) -> None:
        text = tc.format_trade_costs_report(samples=[(10_000, 10_015, 10)])
        self.assertIn("[1] 매매 비용(수수료·세금) 반영 손익 요약", text)
        self.assertIn("매수 0.015%", text)
        self.assertIn("세후 손실 1건", text)
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF]")


if __name__ == "__main__":
    unittest.main()
