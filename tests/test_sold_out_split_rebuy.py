"""전량 매도 뒤 분할 상태 초기화·당일 재진입. python -m unittest tests.test_sold_out_split_rebuy"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trading.auto_buy import BuyCandidate, apply_filters
from trading.fractional_manager import (
    FractionalOrderManager,
    FractionalState,
    PendingOrder,
    SIDE_BUY,
    SIDE_SELL,
)
from trading.portfolio_manager import Portfolio


def _cand(code: str = "005930") -> BuyCandidate:
    return BuyCandidate(
        rank=1,
        code=code,
        name="삼성전자",
        score=70,
        sd_score=60,
        avg_value=100.0,
        stop=6000,
    )


class SoldOutFilterTest(unittest.TestCase):
    def test_sold_out_maxed_state_allows_fresh_entry(self) -> None:
        c = _cand()
        st = FractionalState(
            stock_code="005930",
            buy_step=3,
            last_buy_day=datetime.now().strftime("%Y-%m-%d"),
            last_updated=datetime.now().isoformat(timespec="seconds"),
        )
        portfolio = Portfolio(deposit=10_000_000, total_purchase=0, positions={})
        with mock.patch("trading.auto_buy.auto_stop.registered_codes", return_value=set()), mock.patch(
            "trading.auto_buy.fractional.snapshot", return_value={"005930": st}
        ), mock.patch(
            "trading.auto_buy.get_auto_buy_settings", return_value={"panic_mode": "block"}
        ), mock.patch(
            "trading.auto_buy.trade_block_reason", return_value=""
        ), mock.patch(
            "trading.auto_buy.buy_block_reason", return_value=""
        ), mock.patch(
            "trading.fractional_manager._today_buy_times", return_value={"005930": {"오전"}}
        ):
            apply_filters([c], portfolio)
        self.assertEqual(c.skip, "")
        self.assertFalse(c.maxed)
        self.assertEqual(c.step, 0)
        self.assertEqual(c.target_budget, 0)

    def test_held_same_day_buy_still_blocks_add(self) -> None:
        c = _cand()
        today = datetime.now().strftime("%Y-%m-%d")
        st = FractionalState(stock_code="005930", buy_step=1, last_buy_day=today)
        pos = SimpleNamespace(qty=10, avg_price=70000, evaluation=700_000, purchase=700_000, price=70000)
        portfolio = Portfolio(deposit=10_000_000, total_purchase=700_000, positions={"005930": pos})
        scale = SimpleNamespace(held=True, can_buy=True, reason="")
        c.scale_in = scale
        with mock.patch("trading.auto_buy.auto_stop.registered_codes", return_value=set()), mock.patch(
            "trading.auto_buy.fractional.snapshot", return_value={"005930": st}
        ), mock.patch(
            "trading.auto_buy.get_auto_buy_settings", return_value={"panic_mode": "block"}
        ), mock.patch(
            "trading.auto_buy.trade_block_reason", return_value=""
        ), mock.patch(
            "trading.auto_buy.buy_block_reason", return_value=""
        ), mock.patch(
            "trading.fractional_manager._today_buy_times", return_value={}
        ):
            apply_filters([c], portfolio)
        self.assertIn("당일 분할 매수 완료", c.skip)
        self.assertEqual(c.step, 1)

    def test_high_score_afternoon_allows_second_split(self) -> None:
        c = _cand()
        c.score = 71
        today = datetime.now().strftime("%Y-%m-%d")
        st = FractionalState(
            stock_code="005930",
            buy_step=1,
            last_buy_day=today,
            last_buy_at=f"{today}T09:40:00",
        )
        pos = SimpleNamespace(qty=10, avg_price=70000, evaluation=700_000, purchase=700_000, price=70000)
        portfolio = Portfolio(deposit=10_000_000, total_purchase=700_000, positions={"005930": pos})
        c.scale_in = SimpleNamespace(held=True, can_buy=True, reason="")
        afternoon = datetime.now().replace(hour=13, minute=10, second=0, microsecond=0)
        with mock.patch("trading.auto_buy.auto_stop.registered_codes", return_value=set()), mock.patch(
            "trading.auto_buy.fractional.snapshot", return_value={"005930": st}
        ), mock.patch(
            "trading.auto_buy.get_auto_buy_settings", return_value={"panic_mode": "block"}
        ), mock.patch(
            "trading.auto_buy.trade_block_reason", return_value=""
        ), mock.patch(
            "trading.auto_buy.buy_block_reason", return_value=""
        ), mock.patch(
            "trading.fractional_manager._today_buy_times", return_value={"005930": {"오전"}}
        ), mock.patch("trading.fractional_manager.datetime", wraps=datetime) as clock:
            clock.now.return_value = afternoon
            apply_filters([c], portfolio)
        self.assertEqual(c.skip, "")
        self.assertEqual(c.step, 1)


class ReconcileSoldOutTest(unittest.TestCase):
    def test_sold_out_clears_immediately_even_within_grace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = FractionalOrderManager(Path(tmp) / "fractional_state.json")
            now = datetime.now().isoformat(timespec="seconds")
            states = {
                "005930": FractionalState(
                    stock_code="005930",
                    stock_name="삼성전자",
                    buy_step=3,
                    sell_step=1,
                    last_updated=now,
                    last_buy_day=now[:10],
                )
            }
            mgr._save(states)
            removed = mgr.reconcile(set())
            self.assertTrue(removed)
            self.assertIsNone(mgr.get("005930"))

    def test_recent_buy_without_holding_kept_for_balance_lag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = FractionalOrderManager(Path(tmp) / "fractional_state.json")
            now = datetime.now().isoformat(timespec="seconds")
            mgr._save(
                {
                    "005930": FractionalState(
                        stock_code="005930",
                        buy_step=1,
                        sell_step=0,
                        last_updated=now,
                    )
                }
            )
            removed = mgr.reconcile(set())
            self.assertEqual(removed, [])
            self.assertIsNotNone(mgr.get("005930"))

    def test_stale_sell_pending_cleared_when_not_held(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = FractionalOrderManager(Path(tmp) / "fractional_state.json")
            old = (datetime.now() - timedelta(minutes=30)).isoformat(timespec="seconds")
            mgr._save(
                {
                    "005930": FractionalState(
                        stock_code="005930",
                        buy_step=3,
                        last_updated=old,
                        pending=[
                            PendingOrder("1", SIDE_SELL, 10, 3, 10, old, True),
                        ],
                    )
                }
            )
            removed = mgr.reconcile(set())
            self.assertTrue(removed)
            self.assertIsNone(mgr.get("005930"))

    def test_pending_buy_is_kept_when_not_held(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = FractionalOrderManager(Path(tmp) / "fractional_state.json")
            now = datetime.now().isoformat(timespec="seconds")
            mgr._save(
                {
                    "005930": FractionalState(
                        stock_code="005930",
                        buy_step=0,
                        last_updated=now,
                        pending=[PendingOrder("9", SIDE_BUY, 3, 1, 0, now)],
                    )
                }
            )
            removed = mgr.reconcile(set())
            self.assertEqual(removed, [])
            kept = mgr.get("005930")
            self.assertIsNotNone(kept)
            self.assertTrue(kept.has_pending(SIDE_BUY))


if __name__ == "__main__":
    unittest.main()
