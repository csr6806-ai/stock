"""시초가 갭 대기 큐 · 교체 매매 점수차.  python -m unittest tests.test_gap_queue_rebalance"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from trading import gap_queue as gq
from trading import swap_rebalance as sr
from trading.entry_guard import recheck_gap_queue_item


CFG = {
    "gap_pct": 4.0,
    "gap_wait_until": "10:00",
    "gap_queue_expire": "11:00",
    "vwap_max_premium_pct": 3.0,
    "min_strength": 100.0,
    "block_strength": 90.0,
}

RISK = {
    "rebalance_enabled": True,
    "rebalance_min_excess_pct": 2.0,
    "rebalance_min_score_diff": 10,
    "sector_hard_pct": 30.0,
}

NOW_WAIT = datetime(2026, 3, 6, 9, 40, 0)
NOW_READY = datetime(2026, 3, 6, 10, 15, 0)
NOW_EXPIRE = datetime(2026, 3, 6, 11, 5, 0)


class GapClassifyTest(unittest.TestCase):
    def test_gap_pct_and_defer(self) -> None:
        self.assertAlmostEqual(gq.gap_pct(10400, 10000), 4.0, places=2)
        self.assertTrue(gq.should_defer_gap(4.0, 4.0))
        self.assertFalse(gq.should_defer_gap(3.9, 4.0))

    def test_classify_split(self) -> None:
        items = [("A", 5.0), ("B", 1.0), ("C", 4.0)]
        with mock.patch("trading.gap_queue.get_entry_guard", return_value=dict(CFG)):
            split = gq.classify_by_gap(items, gap_of=lambda x: x[1], cut=4.0)
        self.assertEqual([x[0] for x in split.immediate], ["B"])
        self.assertEqual([(x[0], g) for x, g in split.deferred], [("A", 5.0), ("C", 4.0)])


class GapQueueLifecycleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            mock.patch.object(gq, "_STATE_FILE", Path(self.tmp.name) / "queue.json"),
            mock.patch("trading.gap_queue.get_entry_guard", return_value=dict(CFG)),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_enqueue_and_expire(self) -> None:
        gq.enqueue("005930", name="삼성전자", gap=5.2, score=70, now=NOW_WAIT)
        items = gq.list_items(now=NOW_WAIT)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].status, gq.STATUS_WAITING)

        expired = gq.expire_due(now=NOW_EXPIRE)
        self.assertEqual(len(expired), 1)
        self.assertEqual(expired[0].status, gq.STATUS_EXPIRED)
        self.assertEqual(gq.list_items(now=NOW_EXPIRE, active_only=True), [])

    def test_recheck_wait_ready_expire(self) -> None:
        with mock.patch("trading.entry_guard.get_entry_guard", return_value=dict(CFG)):
            st, _ = recheck_gap_queue_item(now=NOW_WAIT, price=10000, minutes=[], strength=[120])
            self.assertEqual(st, gq.STATUS_WAITING)

            minutes = [{"open": 10000, "high": 10100, "low": 9900, "close": 10050, "volume": 1000}] * 20
            # VWAP ≈ price → prem ~0 ok; strength ok
            with mock.patch("trading.entry_guard.check_vwap") as vw, mock.patch(
                "trading.entry_guard.check_strength"
            ) as stn:
                from trading.entry_guard import GuardCheck

                vw.return_value = GuardCheck("vwap", "VWAP", True, "ok")
                stn.return_value = GuardCheck("strength", "체결강도", True, "ok")
                st, detail = recheck_gap_queue_item(
                    now=NOW_READY, price=10000, minutes=minutes, strength=[110, 105, 100]
                )
            self.assertEqual(st, gq.STATUS_READY)
            self.assertIn("안착", detail)

            st, _ = recheck_gap_queue_item(now=NOW_EXPIRE, price=10000)
            self.assertEqual(st, gq.STATUS_EXPIRED)


class SwapRebalanceTest(unittest.TestCase):
    def test_score_diff_insufficient_keeps(self) -> None:
        holdings = [
            sr.HeldRow("H1", "보유약", sell_score=75, held_score=60, sector_excess_pct=0),
        ]
        buys = [sr.BuyRow("B1", "신규", buy_score=65)]  # +5 < 10
        with mock.patch("trading.swap_rebalance.get_portfolio_risk", return_value=dict(RISK)):
            plan = sr.propose_rebalance_swaps(holdings, buys)
        self.assertEqual(plan.pairs, [])
        self.assertIn("점수차", plan.skipped)

    def test_swap_when_diff_met(self) -> None:
        holdings = [
            sr.HeldRow("H1", "보유약", sell_score=75, held_score=60, sector_excess_pct=0),
        ]
        buys = [sr.BuyRow("B1", "신규강", buy_score=75)]  # +15 ≥ 10
        with mock.patch("trading.swap_rebalance.get_portfolio_risk", return_value=dict(RISK)):
            plan = sr.propose_rebalance_swaps(holdings, buys)
        self.assertEqual(len(plan.pairs), 1)
        self.assertEqual(plan.pairs[0].buy_code, "B1")
        self.assertIn("매도점수", plan.pairs[0].line)

    def test_sector_excess_sell_candidate(self) -> None:
        self.assertTrue(
            sr.is_sell_candidate(sell_score=40, sector_excess_pct=3.0, cfg=RISK)
        )
        self.assertFalse(
            sr.is_sell_candidate(sell_score=40, sector_excess_pct=1.0, cfg=RISK)
        )

    def test_disabled(self) -> None:
        cfg = {**RISK, "rebalance_enabled": False}
        with mock.patch("trading.swap_rebalance.get_portfolio_risk", return_value=cfg):
            plan = sr.propose_rebalance_swaps(
                [sr.HeldRow("H1", sell_score=80, held_score=50)],
                [sr.BuyRow("B1", buy_score=80)],
            )
        self.assertEqual(plan.pairs, [])
        self.assertIn("rebalance_enabled", plan.skipped)


class SettingsDefaultsTest(unittest.TestCase):
    def test_keys_present(self) -> None:
        from utils.settings import get_entry_guard, get_portfolio_risk

        eg = get_entry_guard()
        self.assertEqual(str(eg.get("gap_queue_expire", "11:00")), "11:00")
        risk = get_portfolio_risk()
        self.assertEqual(int(risk.get("rebalance_min_score_diff", 10)), 10)


if __name__ == "__main__":
    unittest.main()
