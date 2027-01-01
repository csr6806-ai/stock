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
        followed = hold_expiry_log.attach_followups(
            shown,
            fills=[
                {
                    "time": datetime(2026, 12, 18, 15, 16),
                    "name": "실패종목",
                    "code": "111111",
                    "side": "매도",
                    "qty": 4,
                    "price": 1200,
                    "strategy": "auto_stop",
                    "strategy_label": "자동손절",
                }
            ],
            holdings=[],
            attempts=rows,
        )
        self.assertEqual(followed[0]["follow_status"], "cleared")
        self.assertNotIn("_code", followed[0])
        self.assertNotIn("111111", str(followed[0]))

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

    def test_followup_tracks_later_fill_partial_and_still_held(self) -> None:
        from trading import hold_expiry_log

        failed = {
            "at": "2026-12-30 15:15:04",
            "name": "추적종목",
            "qty": 10,
            "_code": "222222",
            "fail_message": "거절",
        }
        later_sell = {
            "time": "2026-12-30 15:17:11",
            "name": "추적종목",
            "code": "222222",
            "side": "매도",
            "qty": 10,
            "price": 5000,
            "strategy_label": "자동손절",
        }
        cleared = hold_expiry_log.attach_followups(
            [dict(failed)],
            fills=[later_sell],
            holdings=[],
        )[0]
        self.assertEqual(cleared["follow_status"], "cleared")
        self.assertEqual(cleared["follow_sold_qty"], 10)
        self.assertEqual(cleared["follow_events"][0]["at"], "2026-12-30 15:17:11")
        self.assertIn("잔량이 없습니다", cleared["follow_summary"])
        self.assertNotIn("222222", str(cleared))

        partial = hold_expiry_log.attach_followups(
            [dict(failed)],
            fills=[{**later_sell, "qty": 4}],
            holdings=[{"name": "추적종목", "code": "222222", "qty": 6}],
        )[0]
        self.assertEqual(partial["follow_status"], "partial")
        self.assertEqual(partial["follow_held_qty"], 6)
        self.assertIn("6주", partial["follow_summary"])

        held = hold_expiry_log.attach_followups(
            [dict(failed)],
            fills=[],
            holdings=[{"name": "추적종목", "code": "222222", "qty": 10}],
            attempts=[
                {
                    "at": "2026-12-31T10:00:08+09:00",
                    "name": "추적종목",
                    "code": "222222",
                    "ok": False,
                    "phase": "catchup",
                    "fail_message": "다시 거절",
                }
            ],
        )[0]
        self.assertEqual(held["follow_status"], "still_held")
        self.assertEqual(held["follow_retries"][0]["phase_label"], "보유기간 미매도 청산 10:00")
        self.assertIn("다시 거절", held["follow_retries"][0]["fail_message"])

        missing = hold_expiry_log.attach_followups([dict(failed)], fills=[], holdings=[])[0]
        self.assertEqual(missing["follow_status"], "unknown")

        already = hold_expiry_log.attach_followups(
            [dict(failed)],
            fills=[
                {
                    "time": "2026-12-30 15:15:03",
                    "name": "추적종목",
                    "code": "222222",
                    "side": "매도",
                    "qty": 10,
                    "price": 5000,
                    "strategy_label": "자동손절",
                }
            ],
            holdings=[],
        )[0]
        self.assertEqual(already["follow_status"], "cleared")
        self.assertEqual(already["follow_sold_qty"], 0)
        self.assertEqual(already["follow_near_qty"], 10)
        self.assertEqual(already["follow_near_events"][0]["at"], "2026-12-30 15:15:03")
        self.assertIn("실패 이후 잔량이 없었습니다", already["follow_summary"])

    def test_hold_sell_skips_when_auto_stop_already_selling(self) -> None:
        from trading import hold_expiry_schedule, sell_claim

        sell_claim.reset_sell_claims()
        self.assertTrue(sell_claim.claim_sell("111111"))
        with mock.patch.object(hold_expiry_schedule, "_held_qty", return_value=4), mock.patch.object(
            hold_expiry_schedule, "_pending_sell", return_value=False
        ), mock.patch("trading.auto_stop._sell") as sell:
            ok, detail = hold_expiry_schedule._sell_one("host", "111111", "실패종목", 4, 1200, "만기")
        sell_claim.reset_sell_claims()
        self.assertTrue(ok)
        self.assertEqual(detail, "")
        sell.assert_not_called()

    def test_hold_sell_treats_shortage_as_done_when_qty_dropped(self) -> None:
        from trading import hold_expiry_schedule, sell_claim
        from trading.auto_stop import StopEntry

        sell_claim.reset_sell_claims()
        entry = StopEntry("111111", "실패종목", 4, 1200, 1300, "-", "", hard_floor=1100, tp1=1400, tp2=1500)

        def _fail(*_args, detail_out=None, **_kwargs):
            if detail_out is not None:
                detail_out.append("[2000](800033:모의투자 매도가능수량이 부족합니다.)")
            return False

        with mock.patch.object(hold_expiry_schedule, "_held_qty", side_effect=[4, 0]), mock.patch.object(
            hold_expiry_schedule, "_pending_sell", return_value=False
        ), mock.patch("trading.auto_stop.list_stops", return_value=[entry]), mock.patch(
            "trading.auto_stop._sell", side_effect=_fail
        ), mock.patch("trading.auto_stop.remove_stop"):
            ok, detail = hold_expiry_schedule._sell_one("host", "111111", "실패종목", 4, 1200, "만기")
        sell_claim.reset_sell_claims()
        self.assertTrue(ok)
        self.assertEqual(detail, "")

    def test_hold_sell_orders_tradeable_qty_when_held_is_higher(self) -> None:
        from trading import hold_expiry_schedule, sell_claim

        sell_claim.reset_sell_claims()
        placed: list[int] = []

        def _order(_host, _code, qty, fill_priority=True):
            placed.append(qty)
            return {"return_code": 0, "ord_no": "1"}

        with mock.patch.object(hold_expiry_schedule, "_held_qty", return_value=10), mock.patch(
            "trading.auto_stop.list_stops", return_value=[]
        ), mock.patch(
            "utils.sellable.resolve_order_qty", return_value=(4, "매매가능 4/10주")
        ), mock.patch("api.kt10001.fn_kt10001", side_effect=_order), mock.patch(
            "trading.trade_log.register_order"
        ):
            ok, detail = hold_expiry_schedule._sell_one("host", "111111", "실패종목", 10, 1200, "만기")
        sell_claim.reset_sell_claims()
        self.assertTrue(ok)
        self.assertEqual(detail, "")
        self.assertEqual(placed, [4])

    def test_hold_sell_retries_after_sellable_shortage(self) -> None:
        from trading import hold_expiry_schedule, sell_claim

        sell_claim.reset_sell_claims()
        calls = {"n": 0}
        placed: list[int] = []

        def _order(_host, _code, qty, fill_priority=True):
            calls["n"] += 1
            placed.append(qty)
            if calls["n"] == 1:
                return {
                    "return_code": 20,
                    "return_msg": "[2000](800033:모의투자 매도가능수량이 부족합니다.)",
                }
            return {"return_code": 0, "ord_no": "2"}

        with mock.patch.object(hold_expiry_schedule, "_held_qty", return_value=6), mock.patch(
            "trading.auto_stop.list_stops", return_value=[]
        ), mock.patch(
            "utils.sellable.resolve_order_qty", side_effect=[(6, ""), (3, "매도미체결 1/1건 취소")]
        ), mock.patch("api.kt10001.fn_kt10001", side_effect=_order), mock.patch(
            "trading.trade_log.register_order"
        ):
            ok, detail = hold_expiry_schedule._sell_one("host", "111111", "실패종목", 6, 1200, "만기")
        sell_claim.reset_sell_claims()
        self.assertTrue(ok)
        self.assertEqual(detail, "")
        self.assertEqual(placed, [6, 3])
