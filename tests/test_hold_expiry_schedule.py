"""보유기간 검증 스케줄.
python -m pytest tests/test_hold_expiry_schedule.py -q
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


class HoldExpiryScheduleTest(unittest.TestCase):
    def test_close_check_notifies_and_sells_due_danta(self) -> None:
        from trading.hold_expiry_schedule import run_hold_period_schedule

        notes: list[str] = []
        sold: list[tuple] = []

        def _sell(host, code, name, qty, price, reason):
            sold.append((name, qty, reason))
            return True

        holdings = {
            "111111": {"qty": 3, "price": 1000, "name": "단타종목"},
            "222222": {"qty": 1, "price": 2000, "name": "스윙종목"},
        }
        meta = {
            "111111": {"strategy_key": "단타", "bought_date": "2026-12-18"},
            "222222": {"strategy_key": "스윙", "bought_date": "2026-12-18"},
        }
        with mock.patch("utils.market_hours.is_trading_session", return_value=True):
            result = run_hold_period_schedule(
                "close",
                now=datetime(2026, 12, 18, 15, 15),
                holdings=holdings,
                meta_map=meta,
                sell_fn=_sell,
                notify_fn=notes.append,
                host="host",
            )
        self.assertEqual(result, "ok")
        self.assertEqual(len(sold), 1)
        self.assertEqual(sold[0][0], "단타종목")
        self.assertIn("15:15", sold[0][2])
        blob = "\n".join(notes)
        self.assertIn("보유기간 검증 15:15", blob)
        self.assertIn("단타종목", blob)
        self.assertIn("사유:", blob)
        self.assertNotIn("111111", blob)

    def test_catchup_sells_overnight_danta_at_ten(self) -> None:
        from trading.hold_expiry_schedule import run_hold_period_schedule

        notes: list[str] = []
        sold: list[str] = []

        holdings = {"111111": {"qty": 2, "price": 900, "name": "남은단타"}}
        meta = {"111111": {"strategy_key": "단타", "bought_date": "2026-12-18"}}
        with mock.patch("utils.market_hours.is_trading_session", return_value=True):
            early = run_hold_period_schedule(
                "catchup",
                now=datetime(2026, 12, 21, 9, 10),
                holdings=holdings,
                meta_map=meta,
                sell_fn=lambda *args: sold.append(args[2]) or True,
                notify_fn=notes.append,
                host="host",
            )
            late = run_hold_period_schedule(
                "catchup",
                now=datetime(2026, 12, 21, 10, 0),
                holdings=holdings,
                meta_map=meta,
                sell_fn=lambda *args: sold.append(args[2]) or True,
                notify_fn=notes.append,
                host="host",
            )
        self.assertEqual(early, "ok")
        self.assertEqual(late, "ok")
        self.assertEqual(sold, ["남은단타"])
        self.assertTrue(any("10:00" in note and "남은단타" in note for note in notes))

    def test_dashboard_lists_hold_schedules(self) -> None:
        from dashboard.data_loader import _schedule_catalog

        specs = {row["key"]: row for row in _schedule_catalog(datetime(2026, 12, 28, 10, 0))}
        self.assertEqual(specs["hold_close"]["slots"], ["15:15"])
        self.assertEqual(specs["hold_catchup"]["slots"], ["10:00"])
        self.assertIn("15:15", specs["hold_close"]["schedule_text"])
        self.assertIn("10:00", specs["hold_catchup"]["schedule_text"])
