"""매도 재주문 실패 뒤 잔량 재시도. python -m unittest tests.test_sell_reorder_retry"""

from __future__ import annotations

import unittest
from unittest import mock

from trading import sell_followup


class SellReorderRetryTest(unittest.TestCase):
    def test_retries_when_shares_remain_and_no_open_sell(self) -> None:
        with mock.patch.object(sell_followup, "_held_sell_qty", return_value=7), mock.patch.object(
            sell_followup, "_open_sell_qty", return_value=0
        ), mock.patch.object(sell_followup, "_place_aggressive_sell", return_value="12345") as place:
            order_no = sell_followup.retry_remaining_sell("https://mock", "285130", "auto_sell")
        self.assertEqual(order_no, "12345")
        place.assert_called_once_with("https://mock", "285130", 7, strategy="auto_sell")

    def test_skips_retry_when_sell_order_still_open(self) -> None:
        with mock.patch.object(sell_followup, "_held_sell_qty", return_value=7), mock.patch.object(
            sell_followup, "_open_sell_qty", return_value=7
        ), mock.patch.object(sell_followup, "_place_aggressive_sell") as place:
            order_no = sell_followup.retry_remaining_sell("https://mock", "285130", "auto_sell")
        self.assertIsNone(order_no)
        place.assert_not_called()


if __name__ == "__main__":
    unittest.main()
