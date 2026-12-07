"""셀온 exit_thirds·open_guard 유예 · 스코어 구간 기대값 폴백."""

from __future__ import annotations

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from trading.exit_policy import event_exit_thirds, sell_on_news_should_defer
from trading.recm_backtest import expectancy_by_score
from trading.recm_sell_scoring import SellOpportunity, apply_event_exit
from trading.trade_review import (
    RoundTrip,
    expectancy_pct,
    expectancy_score_bands,
    format_expectancy_block,
    trip_stats,
)
from trading.trade_review import TradeReview
from datetime import date


class TestSellOnNewsThirds(unittest.TestCase):
    def test_exit_thirds_clamped(self) -> None:
        self.assertEqual(event_exit_thirds({"exit_thirds": 1}), 1)
        self.assertEqual(event_exit_thirds({"exit_thirds": 5}), 3)
        self.assertEqual(event_exit_thirds({"exit_thirds": 0}), 1)

    def test_open_guard_defers_unless_floor(self) -> None:
        now = datetime(2026, 12, 5, 9, 5)
        with patch(
            "trading.exit_policy._cfg",
            return_value={"open_guard_until": "09:10", "hard_floor_pct": 8.0, "final_take_pct": 20},
        ):
            self.assertTrue(
                sell_on_news_should_defer(-3.0, now=now, event_cfg={"exit_respect_open_guard": True})
            )
            self.assertFalse(
                sell_on_news_should_defer(-9.0, now=now, event_cfg={"exit_respect_open_guard": True})
            )
        later = datetime(2026, 12, 5, 10, 0)
        with patch(
            "trading.exit_policy._cfg",
            return_value={"open_guard_until": "09:10", "hard_floor_pct": 8.0, "final_take_pct": 20},
        ):
            self.assertFalse(
                sell_on_news_should_defer(-3.0, now=later, event_cfg={"exit_respect_open_guard": True})
            )

    def test_apply_event_exit_defers_in_open_guard(self) -> None:
        timeline = SimpleNamespace(exhausted=True, reason="실적 D-Day")
        news = SimpleNamespace(timeline=timeline, traffic=None)
        opp = SellOpportunity(code="005930", name="삼성", price=70000, avg_price=75000)
        # return_pct from price/avg
        now = datetime(2026, 12, 5, 9, 0)
        with patch(
            "utils.settings.get_event_driven",
            return_value={
                "enabled": True,
                "exit_on_sell_news": True,
                "exit_thirds": 2,
                "exit_respect_open_guard": True,
                "traffic_flow_min": 60,
            },
        ), patch(
            "trading.exit_policy._cfg",
            return_value={"open_guard_until": "09:10", "hard_floor_pct": 8.0, "final_take_pct": 20},
        ):
            apply_event_exit(opp, news, now=now)
        self.assertEqual(opp.event_exit, "")
        self.assertIn("open_guard", opp.event_exit_deferred)
        self.assertEqual(opp.event_exit_thirds, 0)

    def test_apply_event_exit_seeds_thirds(self) -> None:
        timeline = SimpleNamespace(exhausted=True, reason="임상 결과 발표")
        news = SimpleNamespace(timeline=timeline, traffic=None)
        opp = SellOpportunity(code="000660", name="하이닉스", price=100000, avg_price=100000)
        now = datetime(2026, 12, 5, 11, 0)
        with patch(
            "utils.settings.get_event_driven",
            return_value={
                "enabled": True,
                "exit_on_sell_news": True,
                "exit_thirds": 2,
                "exit_respect_open_guard": True,
                "traffic_flow_min": 60,
            },
        ), patch(
            "trading.exit_policy._cfg",
            return_value={"open_guard_until": "09:10", "hard_floor_pct": 8.0, "final_take_pct": 20},
        ):
            apply_event_exit(opp, news, now=now)
        self.assertIn("임상", opp.event_exit)
        self.assertEqual(opp.event_exit_thirds, 2)
        self.assertEqual(opp.sell_thirds, 2)


class TestExpectancy(unittest.TestCase):
    def test_zero_trades_fallback(self) -> None:
        self.assertIsNone(expectancy_pct(None))
        self.assertIsNone(expectancy_pct(trip_stats([])))
        bands = expectancy_score_bands([])
        self.assertEqual(len(bands), 3)
        for label, stats, exp in bands:
            self.assertIsNone(stats)
            self.assertIsNone(exp)

    def test_expectancy_formula(self) -> None:
        # 2 win +10%, 2 loss -5% → win_p=0.5 → 0.5*10 - 0.5*5 = 2.5
        from datetime import datetime as dt

        def _t(pnl_pct: float) -> RoundTrip:
            entry = dt(2026, 1, 1, 10, 0)
            exit_t = dt(2026, 1, 5, 10, 0)
            # qty*price approx pnl via prices
            buy = 10000
            sell = int(buy * (1 + pnl_pct / 100))
            return RoundTrip(
                code="X",
                name="X",
                qty=1,
                entry_time=entry,
                entry_price=buy,
                exit_time=exit_t,
                exit_price=sell,
                entry_strategy="auto_buy",
                exit_strategy="auto_sell",
                entry_scores={"종합": 75.0, "시황": 55.0},
            )

        trips = [_t(10), _t(10), _t(-5), _t(-5)]
        stats = trip_stats(trips)
        exp = expectancy_pct(stats)
        self.assertIsNotNone(exp)
        self.assertAlmostEqual(exp, 2.5, places=5)

    def test_format_block_empty(self) -> None:
        review = TradeReview(start=date(2026, 1, 1), end=date(2026, 1, 31), mode_tag="paper")
        text = "\n".join(format_expectancy_block(review))
        self.assertIn("스코어 구간별 기대값", text)
        self.assertIn("셀온 분할 청산: 0건", text)
        self.assertIn("표본 0", text)

    def test_backtest_expectancy_empty(self) -> None:
        import pandas as pd

        df = pd.DataFrame(columns=["total", "ret10"])
        text = expectancy_by_score(df)
        self.assertIn("표본 0", text)


if __name__ == "__main__":
    unittest.main()
