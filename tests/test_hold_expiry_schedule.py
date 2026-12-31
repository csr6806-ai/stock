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
        with mock.patch("utils.market_hours.is_trading_session", return_value=True), mock.patch(
            "trading.hold_expiry_log.record_hold_sell"
        ):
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
        with mock.patch("utils.market_hours.is_trading_session", return_value=True), mock.patch(
            "trading.hold_expiry_log.record_hold_sell"
        ):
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

    def test_failed_sell_keeps_broker_reason(self) -> None:
        import tempfile

        from trading import hold_expiry_log
        from trading.hold_expiry_schedule import run_hold_period_schedule

        notes: list[str] = []
        holdings = {"111111": {"qty": 4, "price": 1200, "name": "실패종목"}}
        meta = {"111111": {"strategy_key": "단타", "bought_date": "2026-12-18"}}
        broker = "[2000](800033:모의투자 매도가능수량이 부족합니다.)"
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "hold_expiry_sells.jsonl"
            with mock.patch.object(hold_expiry_log, "LOG_PATH", log_path), mock.patch(
                "utils.market_hours.is_trading_session", return_value=True
            ):
                with self.assertRaises(RuntimeError) as raised:
                    run_hold_period_schedule(
                        "close",
                        now=datetime(2026, 12, 18, 15, 15),
                        holdings=holdings,
                        meta_map=meta,
                        sell_fn=lambda *args: (False, broker),
                        notify_fn=notes.append,
                        host="host",
                    )
                rows = hold_expiry_log.load_hold_sells(path=log_path)
        self.assertIn("실패종목", str(raised.exception))
        self.assertIn("800033", str(raised.exception))
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["ok"])
        self.assertEqual(rows[0]["fail_message"], broker)
        self.assertIn("팔 수 있는 수량", rows[0]["fail_explain"])
        self.assertNotIn("111111", "\n".join(notes))
        shown = hold_expiry_log.public_failure_rows(rows, days=7, now=datetime(2026, 12, 18, 16, 0))
        self.assertEqual(shown[0]["name"], "실패종목")
        self.assertNotIn("code", shown[0])
        self.assertIn("800033", shown[0]["fail_message"])

    def test_journal_backfill_skips_duplicate(self) -> None:
        import tempfile

        from trading.hold_expiry_log import backfill_from_journal, load_hold_sells

        text = (
            "Dec 30 15:15:03 instance run_ai_stock.sh[1]: [보유기간 매도] HLB제약\n"
            "Dec 30 15:15:03 instance run_ai_stock.sh[1]: 사유: 단타 당일 청산(15:15 도달)\n"
            "Dec 30 15:15:03 instance run_ai_stock.sh[1]: 수량: 3주\n"
            "Dec 30 15:15:04 instance run_ai_stock.sh[1]: [hold_expiry] HLB제약 매도 실패: "
            "[2000](800033:모의투자 매도가능수량이 부족합니다.)\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hold.jsonl"
            self.assertEqual(backfill_from_journal(text, year=2026, phase="close", path=path), 1)
            self.assertEqual(backfill_from_journal(text, year=2026, phase="close", path=path), 0)
            rows = load_hold_sells(path=path)
        self.assertEqual(rows[0]["name"], "HLB제약")
        self.assertEqual(rows[0]["at"], "2026-12-30T15:15:04+09:00")
        self.assertEqual(rows[0]["qty"], 3)
        self.assertIn("15:15", rows[0]["hold_reason"])
        self.assertIn("800033", rows[0]["fail_message"])

    def test_dashboard_lists_hold_schedules(self) -> None:
        from dashboard.data_loader import _schedule_catalog

        specs = {row["key"]: row for row in _schedule_catalog(datetime(2026, 12, 28, 10, 0))}
        self.assertEqual(specs["hold_close"]["slots"], ["15:15"])
        self.assertEqual(specs["hold_catchup"]["slots"], ["10:00"])
        self.assertIn("15:15", specs["hold_close"]["schedule_text"])
        self.assertIn("10:00", specs["hold_catchup"]["schedule_text"])
