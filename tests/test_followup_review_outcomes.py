"""매수·매도 followup 영속 복기.  python -m unittest tests.test_followup_review_outcomes"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock


class BuyFollowupOutcomeLogTest(unittest.TestCase):
    def test_record_and_load(self) -> None:
        from trading import buy_followup as bf

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "buy_followup_outcomes.jsonl"
            with mock.patch.object(bf, "_OUTCOME_PATH", path):
                bf.record_buy_followup_outcome(
                    status="cancelled_rr",
                    code="005930",
                    name="삼성전자",
                    action="CANCEL_LOW_RR",
                    chase_pct=1.5,
                    effective_rr=0.9,
                    orig_price=70000,
                    proposed_price=71000,
                    blocked_notional=100_000,
                )
                bf.record_buy_followup_outcome(
                    status="amended",
                    code="005930",
                    name="삼성전자",
                    action="AMEND_LIMIT",
                    chase_pct=0.4,
                    effective_rr=1.8,
                    orig_price=70000,
                    proposed_price=70300,
                )
                rows = bf.load_buy_followup_outcomes(days=7)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["status"], "cancelled_rr")
            self.assertEqual(rows[1]["status"], "amended")


class SellFollowupOutcomeLogTest(unittest.TestCase):
    def test_record_and_load(self) -> None:
        from trading import sell_followup as sf

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sell_followup_outcomes.jsonl"
            with mock.patch.object(sf, "_OUTCOME_PATH", path):
                sf.record_sell_followup_outcome(
                    status="reordered",
                    code="005930",
                    name="삼성전자",
                    action="REORDER",
                    qty=10,
                    steps=1,
                )
                rows = sf.load_sell_followup_outcomes(days=7)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["status"], "reordered")


class FollowupReviewBlockTest(unittest.TestCase):
    def test_summarize_and_format(self) -> None:
        from trading.trade_review import (
            format_followup_review_block,
            summarize_buy_followup_outcomes,
            summarize_sell_followup_outcomes,
        )

        buy_rows = [
            {
                "status": "cancelled_rr",
                "chase_pct": 1.2,
                "effective_rr": 0.8,
                "blocked_notional": 50_000,
            },
            {
                "status": "amended",
                "chase_pct": 0.5,
                "effective_rr": 1.9,
                "blocked_notional": 0,
            },
            {"status": "filled", "blocked_notional": 0},
        ]
        sell_rows = [
            {"status": "reordered", "qty": 5},
            {"status": "filled", "qty": 3},
            {"status": "reorder_failed", "qty": 2},
        ]
        buy = summarize_buy_followup_outcomes(buy_rows)
        sell = summarize_sell_followup_outcomes(sell_rows)
        self.assertEqual(buy["total"], 3)
        self.assertEqual(buy["cancelled"], 1)
        self.assertEqual(buy["amended"], 1)
        self.assertEqual(buy["avg_chase_pct"], 0.5)
        self.assertEqual(sell["reordered"], 1)
        self.assertEqual(sell["reorder_failed"], 1)

        block = "\n".join(
            format_followup_review_block(buy_summary=buy, sell_summary=sell)
        )
        self.assertIn("[1] 미체결 추격·재주문 복기", block)
        self.assertIn("매수 추격", block)
        self.assertIn("매도 재주문", block)
        self.assertIn("가드취소", block)
        self.assertIn("소진 0", block)
        self.assertNotRegex(block, r"[\U0001F300-\U0001FAFF]")

    def test_empty_when_no_events(self) -> None:
        from trading.trade_review import format_followup_review_block

        self.assertEqual(
            format_followup_review_block(
                buy_summary={"total": 0},
                sell_summary={"total": 0},
            ),
            [],
        )


if __name__ == "__main__":
    unittest.main()
