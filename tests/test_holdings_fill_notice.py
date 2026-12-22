"""체결은 내부 기록만 하고 텔레그램 체결 줄은 보내지 않는다.

python -m unittest tests.test_holdings_fill_notice
"""

from __future__ import annotations

import unittest
from unittest import mock

from trading import holdings_watch as hw
from trading.trade_log import HoldingFill


class HoldingsFillNoticeTest(unittest.TestCase):
    def test_fill_records_internally_without_telegram(self) -> None:
        prev = {"005930": (1, "삼성전자")}
        curr = {"005930": (3, "삼성전자")}
        sent: list[str] = []
        recorded: list[HoldingFill] = []

        with mock.patch.object(hw, "is_market_open", return_value=True), mock.patch.object(
            hw, "_fetch_snapshot", return_value=curr
        ), mock.patch.object(hw, "_current_session_fingerprint", return_value="paper|h|1"), mock.patch.object(
            hw, "record_fill_from_holdings", side_effect=lambda fill: recorded.append(fill)
        ), mock.patch.object(
            hw, "send_message", side_effect=lambda text: sent.append(text)
        ), mock.patch.object(hw, "_prev", prev), mock.patch.object(
            hw, "_session_fingerprint", "paper|h|1"
        ), mock.patch.object(hw, "_was_market_open", True):
            hw._tick()

        self.assertEqual(sent, [])
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0].qty, 2)
        self.assertFalse(hasattr(hw, "_notify_balance_after_fill"))

    def test_diff_message_stays_one_line_per_fill(self) -> None:
        lines = hw._diff_messages(
            [HoldingFill(stk_cd="005930", stk_nm="삼성전자", side="매도", qty=2, remaining_qty=0)]
        )
        self.assertEqual(lines, ["[holdings] 매도 · 삼성전자(005930) 전량 2주"])


if __name__ == "__main__":
    unittest.main()
