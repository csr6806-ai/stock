"""유예매도 신선도·비대칭 괴리·P0 예산 우회·복기 집계.  python -m unittest tests.test_deferred_sell_guard"""

from __future__ import annotations

import re
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from trading.auto_sell import PendingSell, apply_sell_pending_budget_detail
from trading.deferred_sell import (
    DeferEvalResult,
    evaluate_deferred_item,
    record_defer_outcome,
)
from trading.trade_review import format_deferred_sell_review_block, summarize_deferred_sell_outcomes


CFG = {
    "execute_freshness_sec": 180,
    "defer_invalidate_up_pct": 2.5,
    "defer_invalidate_down_pct": -2.0,
    "soft_exit_escalate_enabled": True,
}


class EvaluateMatrixTest(unittest.TestCase):
    def test_fresh_normal_execute(self) -> None:
        now = datetime(2026, 12, 14, 10, 0, 0)
        queued = now - timedelta(seconds=30)
        ev = evaluate_deferred_item(
            plan_ref_price=10000,
            current_price=10050,
            queued_ts=queued,
            reason="trailing",
            now_ts=now,
            cfg=CFG,
        )
        self.assertEqual(ev.action, "EXECUTE_SELL")
        self.assertEqual(ev.priority, "P1_NORMAL")

    def test_stale_rebound_invalidate(self) -> None:
        now = datetime(2026, 12, 14, 10, 0, 0)
        queued = now - timedelta(seconds=300)
        ev = evaluate_deferred_item(
            plan_ref_price=10000,
            current_price=10300,  # +3%
            queued_ts=queued,
            reason="trailing",
            now_ts=now,
            cfg=CFG,
        )
        self.assertEqual(ev.action, "INVALIDATE_REBOUND")

    def test_drop_escalates_even_when_stale(self) -> None:
        now = datetime(2026, 12, 14, 10, 0, 0)
        queued = now - timedelta(seconds=400)
        ev = evaluate_deferred_item(
            plan_ref_price=10000,
            current_price=9700,  # -3%
            queued_ts=queued,
            reason="trailing",
            now_ts=now,
            cfg=CFG,
        )
        self.assertEqual(ev.action, "ESCALATE_SELL")
        self.assertEqual(ev.priority, "P0_EMERGENCY")

    def test_hard_stop_always_p0(self) -> None:
        now = datetime(2026, 12, 14, 10, 0, 0)
        ev = evaluate_deferred_item(
            plan_ref_price=10000,
            current_price=10010,
            queued_ts=now,
            reason="hard_stop",
            now_ts=now,
            cfg=CFG,
        )
        self.assertEqual(ev.action, "ESCALATE_SELL")
        self.assertEqual(ev.priority, "P0_EMERGENCY")

    def test_legacy_defer_invalidate_pct_fallback(self) -> None:
        cfg = {"defer_invalidate_pct": 4.0, "execute_freshness_sec": 180}
        now = datetime(2026, 12, 14, 10, 0, 0)
        queued = now - timedelta(seconds=300)
        # +3% < 4% up → stale mid → RECHECK
        ev = evaluate_deferred_item(
            plan_ref_price=10000,
            current_price=10300,
            queued_ts=queued,
            reason="trailing",
            now_ts=now,
            cfg=cfg,
        )
        self.assertEqual(ev.action, "RECHECK_REQUIRED")
        # -5% <= -4 → escalate
        ev2 = evaluate_deferred_item(
            plan_ref_price=10000,
            current_price=9500,
            queued_ts=queued,
            reason="trailing",
            now_ts=now,
            cfg=cfg,
        )
        self.assertEqual(ev2.action, "ESCALATE_SELL")

    def test_failsafe_zero_plan(self) -> None:
        ev = evaluate_deferred_item(
            plan_ref_price=0,
            current_price=100,
            queued_ts=datetime.now(),
            reason="trailing",
            cfg=CFG,
        )
        self.assertEqual(ev.action, "RECHECK_REQUIRED")
        self.assertIsInstance(ev, DeferEvalResult)


class BudgetBypassTest(unittest.TestCase):
    def test_p0_bypasses_cap_p2_blocked(self) -> None:
        # equity 10_000_000 · cap 10% = 1_000_000
        holdings = []

        class H:
            price = 10000
            qty = 1000  # 10M

        holdings = [H()]
        p0 = PendingSell(
            "000001",
            "긴급",
            80,
            10000,
            10000,
            90,
            "최후 손절",
            3,
            80,
            escalate=True,
        )
        p2 = PendingSell(
            "000002",
            "리밸",
            50,
            10000,
            10000,
            50,
            "리밸런싱",
            1,
            50,
            kind="rebalance",
        )
        with mock.patch(
            "trading.auto_sell.get_auto_sell_settings",
            return_value={
                "sell_budget_gate": True,
                "sell_budget_pct": 10,
                "sell_budget_emergency_bypass": True,
                "sell_budget_exempt_max_tier": 0,
                "sell_budget_partial_slice": False,
                "sell_budget_min_slice_qty": 1,
                "urgency_sort": True,
            },
        ):
            detail = apply_sell_pending_budget_detail([p0, p2], holdings)
        codes_kept = {p.code for p in detail.kept}
        codes_def = {p.code for p in detail.deferred}
        self.assertIn("000001", codes_kept)
        self.assertIn("000002", codes_def)
        self.assertGreaterEqual(detail.exempt_n, 1)


class OutcomeSummaryTest(unittest.TestCase):
    def test_summarize_and_format_no_emoji(self) -> None:
        records = [
            {
                "status": "executed",
                "code": "A",
                "plan_ref_price": 100,
                "close_price": 99,
                "close_vs_plan_pct": -1.0,
            },
            {
                "status": "escalated_sell",
                "code": "B",
                "plan_ref_price": 100,
                "close_price": 97.6,
                "close_vs_plan_pct": -2.4,
            },
            {
                "status": "invalidated_rebound",
                "code": "C",
                "plan_ref_price": 100,
                "close_price": 103.1,
                "close_vs_plan_pct": 3.1,
            },
            {
                "status": "budget_deferred",
                "code": "D",
                "plan_ref_price": 100,
                "close_price": 99.4,
                "close_vs_plan_pct": -0.6,
            },
        ]
        summary = summarize_deferred_sell_outcomes(records)
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["executed"], 1)
        self.assertEqual(summary["escalated_sell"], 1)
        self.assertEqual(summary["invalidated_rebound"], 1)
        self.assertEqual(summary["budget_deferred"], 1)
        self.assertAlmostEqual(summary["avg_close_vs_plan"]["invalidated_rebound"], 3.1)
        block = "\n".join(format_deferred_sell_review_block(summary))
        self.assertIn("====================", block)
        self.assertIn("[1] 유예매도 및 매도비중 한도 복기", block)
        self.assertIn("매도한도 초과 보류", block)
        self.assertIn("예수금 부족이 아니라", block)
        self.assertIn("* 전체 이벤트: 4건", block)
        self.assertIn("- 긴급매도 전환(P0):", block)
        self.assertIn("> 요약:", block)
        self.assertIsNone(re.search(r"[\U0001F300-\U0001FAFF]", block))

    def test_record_outcome_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.jsonl"
            with mock.patch("trading.deferred_sell._OUTCOME_PATH", path):
                record_defer_outcome(
                    status="budget_deferred",
                    code="005930",
                    plan_ref_price=70000,
                    current_price=69000,
                    priority="P1_NORMAL",
                    budget_blocked_krw=100000,
                )
            text = path.read_text(encoding="utf-8")
            self.assertIn("budget_deferred", text)
            self.assertIn("005930", text)


if __name__ == "__main__":
    unittest.main()
