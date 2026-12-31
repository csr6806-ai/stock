"""매수 주문 전에 전략을 등록한다. python -m unittest tests.test_buy_register_before_order"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from trading import trade_log


class BuyRegisterBeforeOrderTest(unittest.TestCase):
    def setUp(self) -> None:
        trade_log._expected.clear()

    def test_fill_before_order_returns_keeps_strategy(self) -> None:
        from trading.auto_buy import BuyCandidate, _send_buy

        seen: list[str] = []

        def _buy(*_args, **_kwargs):
            seen.append(trade_log._resolve_strategy("005930", "매수", 57))
            return {"return_code": 0, "ord_no": "9"}

        c = BuyCandidate(1, "005930", "카카오뱅크", 70, 60, 1000, 70000)
        c.qty = 57
        c.price = 22000
        c.order_price = 22000
        with (
            mock.patch("utils.settings.get_auto_buy_settings", return_value={"limit_followup": False}),
            mock.patch("trading.auto_buy.guarded_buy", side_effect=_buy),
            mock.patch("trading.trade_journal.record_order_reason"),
            mock.patch("trading.auto_buy.record_entry"),
            mock.patch("trading.auto_buy.fractional") as frac,
            mock.patch("trading.auto_buy.auto_stop") as stop,
            mock.patch("utils.trade_strategy.strategy_scope"),
            mock.patch("trading.condition_strategy.save_position_strategy_meta"),
        ):
            frac.register_buy = mock.Mock()
            stop.register_stop = mock.Mock(return_value=SimpleNamespace(stop_price=1, tp1=0, tp2=0))
            stop.registered_codes = mock.Mock(return_value=set())
            _send_buy("http://x", c)
        self.assertEqual(seen, ["auto_buy"])

    def test_failed_order_drops_registration(self) -> None:
        from trading.auto_buy import BuyCandidate, _send_buy

        c = BuyCandidate(1, "005930", "카카오뱅크", 70, 60, 1000, 70000)
        c.qty = 57
        c.price = 22000
        with (
            mock.patch("utils.settings.get_auto_buy_settings", return_value={"limit_followup": False}),
            mock.patch(
                "trading.auto_buy.guarded_buy",
                return_value={"return_code": 20, "return_msg": "거부"},
            ),
            mock.patch("trading.trade_journal.record_order_reason"),
            mock.patch("utils.trade_strategy.strategy_scope"),
        ):
            _send_buy("http://x", c)
        self.assertEqual(trade_log._resolve_strategy("005930", "매수", 57), "미상")
        self.assertIn("주문 실패", c.error)


if __name__ == "__main__":
    unittest.main()
