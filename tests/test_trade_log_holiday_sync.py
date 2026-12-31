"""휴장일 체결 동기화는 직전 거래일 체결을 다시 쓰지 않는다."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from trading import trade_log


class HolidaySyncTest(unittest.TestCase):
    def test_christmas_sync_does_not_fetch_or_rewrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "20261225_paper.csv"
            path.write_text("체결시간,종목명,매수매도,가격,수량,전략,남은주식수량,종목코드\n", encoding="utf-8")
            with mock.patch.object(trade_log, "_today_key", return_value="20261225"), mock.patch.object(
                trade_log, "log_csv_path", return_value=path
            ), mock.patch.object(trade_log, "datetime") as clock, mock.patch.object(
                trade_log, "_fetch_executions"
            ) as fetch:
                clock.now.return_value = datetime(2026, 12, 25, 20, 0, 0)
                result = trade_log.sync_day_log("https://example.test")
            self.assertIsNotNone(result)
            self.assertIn("성탄절", result.note)
            fetch.assert_not_called()
            self.assertEqual(path.read_text(encoding="utf-8").count("\n"), 1)


class SplitFillStrategyTest(unittest.TestCase):
    def test_partial_fills_keep_order_strategy(self) -> None:
        trade_log._expected.clear()
        trade_log.register_order("005930", "sell", strategy="auto_sell", qty=73, reason="익절", stk_nm="삼성카드")
        first = trade_log._resolve_strategy("005930", "매도", 18)
        second = trade_log._resolve_strategy("005930", "매도", 13)
        self.assertEqual(first, "auto_sell")
        self.assertEqual(second, "auto_sell")
        trade_log._expected.clear()


if __name__ == "__main__":
    unittest.main()
