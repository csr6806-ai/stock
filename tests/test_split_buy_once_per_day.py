"""분할 매수 하루 1회. 총점 70점 초과는 오전·오후 각 1회.

python -m unittest tests.test_split_buy_once_per_day
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from datetime import datetime

from trading.fractional_manager import FractionalState, split_buy_done_today, split_buy_skip_reason


class SplitBuyOncePerDayTest(unittest.TestCase):
    def test_last_buy_day_blocks_same_day(self) -> None:
        st = FractionalState(stock_code="005930", buy_step=1, last_buy_day="2026-12-21")
        with mock.patch("trading.fractional_manager._today_buy_times", return_value={}):
            self.assertTrue(split_buy_done_today("005930", st, today="2026-12-21"))
            self.assertFalse(split_buy_done_today("005930", st, today="2026-12-22"))

    def test_trade_log_blocks_when_state_has_no_day(self) -> None:
        with mock.patch(
            "trading.fractional_manager._today_buy_times",
            return_value={"003850": {"오후"}},
        ):
            self.assertTrue(split_buy_done_today("003850", None, today="2026-12-21"))
            self.assertFalse(split_buy_done_today("000660", None, today="2026-12-21"))

    def test_sold_out_does_not_block_same_day_reentry(self) -> None:
        st = FractionalState(stock_code="005930", buy_step=3, last_buy_day="2026-12-21")
        with mock.patch("trading.fractional_manager._today_buy_times", return_value={"005930": {"오후"}}):
            self.assertTrue(split_buy_done_today("005930", st, today="2026-12-21", held=True))
            self.assertFalse(split_buy_done_today("005930", st, today="2026-12-21", held=False))

    def test_csv_reader_picks_today_buys(self) -> None:
        from trading import fractional_manager as fm

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "20261221_paper.csv"
            path.write_text(
                "체결시간,종목명,매수매도,가격,수량,전략,남은주식수량,종목코드\n"
                "2026-12-21 13:08:14,보령,매수,9000,11,auto_buy,16,003850\n"
                "2026-12-21 13:20:00,보령,매도,9010,1,auto_sell,15,003850\n",
                encoding="utf-8",
            )
            with mock.patch(
                "utils.trade_log_paths.existing_logs_for_day", return_value=[path]
            ):
                codes = fm._today_buy_codes("2026-12-21")
        self.assertEqual(codes, {"003850"})

    def test_score_70_still_blocks_afternoon_after_morning_buy(self) -> None:
        st = FractionalState(
            stock_code="005930",
            buy_step=1,
            last_buy_day="2026-12-21",
            last_buy_at="2026-12-21T09:40:00",
        )
        with mock.patch("trading.fractional_manager._today_buy_times", return_value={}):
            self.assertTrue(
                split_buy_done_today(
                    "005930",
                    st,
                    today="2026-12-21",
                    held=True,
                    score=70,
                    now=datetime(2026, 12, 21, 13, 10),
                )
            )

    def test_score_over_70_allows_afternoon_after_morning_buy(self) -> None:
        st = FractionalState(
            stock_code="005930",
            buy_step=1,
            last_buy_day="2026-12-21",
            last_buy_at="2026-12-21T09:40:00",
        )
        morning = datetime(2026, 12, 21, 10, 30)
        afternoon = datetime(2026, 12, 21, 13, 10)
        with mock.patch(
            "trading.fractional_manager._today_buy_times",
            return_value={"005930": {"오전"}},
        ):
            self.assertIn(
                "오후 1회 추가",
                split_buy_skip_reason(
                    "005930", st, today="2026-12-21", held=True, score=71, now=morning
                ),
            )
            self.assertFalse(
                split_buy_done_today(
                    "005930", st, today="2026-12-21", held=True, score=71, now=afternoon
                )
            )

    def test_score_over_70_blocks_second_buy_in_same_afternoon(self) -> None:
        st = FractionalState(
            stock_code="005930",
            buy_step=2,
            last_buy_day="2026-12-21",
            last_buy_at="2026-12-21T13:05:00",
        )
        with mock.patch(
            "trading.fractional_manager._today_buy_times",
            return_value={"005930": {"오전", "오후"}},
        ):
            self.assertTrue(
                split_buy_done_today(
                    "005930",
                    st,
                    today="2026-12-21",
                    held=True,
                    score=80,
                    now=datetime(2026, 12, 21, 14, 30),
                )
            )


if __name__ == "__main__":
    unittest.main()
