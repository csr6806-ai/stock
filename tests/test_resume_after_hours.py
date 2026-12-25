"""장 마감 후 분할매매 복원·자동청산 감시 재개 생략.
python -m unittest tests.test_resume_after_hours -v
"""

from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class WeekdaySessionTest(unittest.TestCase):
    def test_weekend_closed(self) -> None:
        from utils.market_hours import is_weekday_session

        sat = datetime(2026, 12, 19, 10, 0)  # Saturday
        with mock.patch("utils.market_hours.get_market_hours", return_value=("09:00", "15:30")):
            self.assertFalse(is_weekday_session(now=sat))

    def test_weekday_after_close(self) -> None:
        from utils.market_hours import is_weekday_session

        after = datetime(2026, 12, 17, 16, 0)  # Thursday after close
        with mock.patch("utils.market_hours.get_market_hours", return_value=("09:00", "15:30")):
            self.assertFalse(is_weekday_session(now=after))

    def test_weekday_in_session(self) -> None:
        from utils.market_hours import is_weekday_session

        noon = datetime(2026, 12, 17, 12, 0)
        with mock.patch("utils.market_hours.get_market_hours", return_value=("09:00", "15:30")):
            self.assertTrue(is_weekday_session(now=noon))

    def test_holiday_closed(self) -> None:
        from utils.market_hours import is_weekday_session

        christmas = datetime(2026, 12, 25, 12, 0)
        with mock.patch("utils.market_hours.get_market_hours", return_value=("09:00", "15:30")):
            self.assertFalse(is_weekday_session(now=christmas))


class ResumeSkipTest(unittest.TestCase):
    def test_resume_auto_stops_skips_after_hours(self) -> None:
        from trading import auto_stop

        auto_stop._resume_day = ""
        with mock.patch("utils.market_hours.is_weekday_session", return_value=False), mock.patch(
            "trading.auto_stop.ensure_running"
        ) as ensure, mock.patch("trading.auto_stop.list_stops", return_value=[object()]):
            msg = auto_stop.resume_auto_stops()
        self.assertIsNone(msg)
        ensure.assert_not_called()

    def test_fractional_resume_skips_after_hours(self) -> None:
        from trading.fractional_manager import FractionalOrderManager

        mgr = FractionalOrderManager(path=Path("/tmp/no-fractional.json"))
        with mock.patch("utils.market_hours.is_weekday_session", return_value=False), mock.patch.object(
            mgr, "snapshot", return_value={"X": object()}
        ), mock.patch.object(mgr, "ensure_running") as ensure:
            msg = mgr.resume()
        self.assertIsNone(msg)
        ensure.assert_not_called()

    def test_resume_auto_stops_runs_in_session(self) -> None:
        from trading import auto_stop

        auto_stop._resume_day = ""

        class _E:
            stk_nm = "테스트"
            stop_price = 10000

        with mock.patch("utils.market_hours.is_weekday_session", return_value=True), mock.patch(
            "trading.auto_stop.refresh_final_levels", return_value=0
        ), mock.patch("trading.auto_stop.list_stops", return_value=[_E()]), mock.patch(
            "trading.auto_stop.ensure_running"
        ) as ensure, mock.patch(
            "utils.settings.get_exit_policy", return_value={"cover_all_holdings": True}
        ), mock.patch(
            "trading.exit_policy.final_levels_pct", return_value=(7.0, 15.0)
        ):
            msg = auto_stop.resume_auto_stops()
        self.assertIsNotNone(msg)
        self.assertIn("자동 청산 감시 재개", msg or "")
        ensure.assert_called_once()
        # second call same day: no duplicate notice
        with mock.patch("utils.market_hours.is_weekday_session", return_value=True), mock.patch(
            "trading.auto_stop.ensure_running"
        ) as ensure2:
            self.assertIsNone(auto_stop.resume_auto_stops())
            ensure2.assert_called_once()


if __name__ == "__main__":
    unittest.main()
