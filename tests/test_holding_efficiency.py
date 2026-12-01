"""복기 [7] 보유 효율."""

import unittest
from datetime import datetime, timedelta

from trading.trade_review import (
    HoldEfficiency,
    RoundTrip,
    TradeReview,
    _entry_time_bucket,
    _hold_duration_bucket,
    _profit_retention,
    attach_holding_efficiency,
    holding_efficiency_lines,
)


class HoldingEfficiencyTest(unittest.TestCase):
    def test_buckets(self) -> None:
        self.assertEqual(_entry_time_bucket(datetime(2026, 1, 2, 9, 30)), "09시대")
        self.assertEqual(_entry_time_bucket(datetime(2026, 1, 2, 14, 0)), "14시 이후")
        self.assertEqual(_hold_duration_bucket(1800), "1시간 이내")
        self.assertEqual(_hold_duration_bucket(86400 * 8), "7일 이상")

    def test_profit_retention(self) -> None:
        self.assertAlmostEqual(_profit_retention(5.0, 10.0) or 0, 50.0)
        self.assertIsNone(_profit_retention(5.0, 0.2))

    def test_report_section(self) -> None:
        now = datetime(2026, 6, 1, 10, 0, 0)
        trip = RoundTrip(
            "삼성전자",
            100,
            now,
            10000.0,
            now + timedelta(hours=5),
            10500,
            "auto_buy",
            "auto_sell",
            code="005930",
            entry_order_time=now,
        )
        review = TradeReview(now.date(), now.date(), "paper", [trip])
        attach_holding_efficiency(review, None)
        text = "\n".join(holding_efficiency_lines(review))
        self.assertIn("[7]", text)
        self.assertIn("진입 시각대별", text)
        self.assertIn("10시대", text)


if __name__ == "__main__":
    unittest.main()