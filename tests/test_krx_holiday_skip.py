"""휴일·공휴일에는 자동 매수·자동 매도를 건너뛴다.
python -m pytest tests/test_krx_holiday_skip.py -q
"""

from __future__ import annotations

import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

KST = ZoneInfo("Asia/Seoul")


class KrxCalendarTest(unittest.TestCase):
    def test_christmas_and_weekend_are_closed(self) -> None:
        from utils.krx_calendar import is_krx_trading_day, krx_holiday_name

        self.assertEqual(krx_holiday_name(date(2026, 12, 25)), "성탄절")
        self.assertFalse(is_krx_trading_day(date(2026, 12, 25)))
        self.assertFalse(is_krx_trading_day(date(2026, 12, 26)))
        self.assertTrue(is_krx_trading_day(date(2026, 12, 24)))
        self.assertTrue(is_krx_trading_day(date(2026, 12, 28)))

    def test_year_end_and_substitute_holiday(self) -> None:
        from utils.krx_calendar import is_krx_trading_day, krx_holiday_name

        self.assertEqual(krx_holiday_name(date(2026, 12, 31)), "연말 휴장")
        self.assertFalse(is_krx_trading_day(date(2026, 3, 2)))
        self.assertTrue(is_krx_trading_day(date(2026, 3, 3)))


class HolidayMarketGateTest(unittest.TestCase):
    def test_holiday_session_is_closed(self) -> None:
        from utils.market_hours import is_trading_session, is_weekday_session

        noon = datetime(2026, 12, 25, 12, 0)
        with mock.patch("utils.market_hours.get_market_hours", return_value=("09:00", "15:30")):
            self.assertFalse(is_trading_session(now=noon))
            self.assertFalse(is_weekday_session(now=noon))

    def test_trading_day_session_stays_open(self) -> None:
        from utils.market_hours import is_trading_session

        noon = datetime(2026, 12, 24, 12, 0)
        with mock.patch("utils.market_hours.get_market_hours", return_value=("09:00", "15:30")):
            self.assertTrue(is_trading_session(now=noon))

    def test_market_closed_reason_on_holiday(self) -> None:
        from trading import auto_buy

        frozen = datetime(2026, 12, 25, 10, 0)
        with mock.patch.object(auto_buy, "datetime") as dt:
            dt.now.return_value = frozen
            reason = auto_buy.market_closed_reason()
        self.assertIsNotNone(reason)
        self.assertIn("성탄절", reason or "")
        self.assertIn("자동 매수", reason or "")

    def test_order_session_blocks_holiday(self) -> None:
        from utils.order_session import current_session

        holiday = datetime(2026, 12, 25, 10, 0)
        trading = datetime(2026, 12, 24, 10, 0)
        self.assertIsNone(current_session(holiday, mock=True))
        self.assertIsNotNone(current_session(trading, mock=True))


class ScheduledTradeSkipTest(unittest.TestCase):
    def test_scheduled_buy_skips_on_holiday(self) -> None:
        from telegram import exit_scheduler as es

        with mock.patch.object(es, "_logged_in_host", return_value="http://x"), mock.patch(
            "utils.market_hours.is_trading_session", return_value=False
        ), mock.patch("telegram.commands.auto_cmd.handle_auto") as handle:
            status = es._run_auto_buy("09:10")
        self.assertEqual(status, "skipped")
        handle.assert_not_called()

    def test_scheduled_sell_skips_on_holiday(self) -> None:
        from telegram import exit_scheduler as es

        with mock.patch.object(es, "_logged_in_host", return_value="http://x"), mock.patch(
            "utils.market_hours.is_trading_session", return_value=False
        ), mock.patch("telegram.commands.sell_cmd.handle_auto_sell") as handle:
            status = es._run_sell_diagnosis("09:15")
        self.assertEqual(status, "skipped")
        handle.assert_not_called()

    def test_auto_sell_execute_refuses_holiday(self) -> None:
        from trading import auto_sell
        from trading.auto_sell import AutoSellError

        with mock.patch.object(
            auto_sell,
            "market_closed_reason",
            return_value="휴장일(성탄절)에는 자동 매수·자동 매도를 실행하지 않습니다.",
        ):
            with self.assertRaises(AutoSellError) as ctx:
                auto_sell.execute_pending("http://x", [])
        self.assertIn("성탄절", str(ctx.exception))


class HolidayScheduleHealthTest(unittest.TestCase):
    def test_holiday_is_wait_not_missed(self) -> None:
        from dashboard.data_loader import evaluate_schedule_health

        health = evaluate_schedule_health(
            enabled=True,
            weekday_only=True,
            trading_day_only=True,
            now=datetime(2026, 12, 25, 10, 30, tzinfo=KST),
            slots=["09:15"],
            job={},
            heartbeat_at="2026-12-25T10:29:00+09:00",
        )
        self.assertEqual(health["health"], "weekend_wait")
        self.assertNotEqual(health["health"], "missed")
        self.assertIn("성탄절", health["health_reason"])

    def test_weekday_job_still_runs_on_holiday(self) -> None:
        from dashboard.data_loader import evaluate_schedule_health

        health = evaluate_schedule_health(
            enabled=True,
            weekday_only=True,
            trading_day_only=False,
            now=datetime(2026, 12, 25, 10, 30, tzinfo=KST),
            slots=["09:15"],
            job={"today": "2026-12-25", "slots": {}},
            heartbeat_at="2026-12-25T10:29:00+09:00",
        )
        self.assertEqual(health["health"], "missed")


if __name__ == "__main__":
    unittest.main()
