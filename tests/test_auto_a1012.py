"""A10 preflight · A11 sell freshness · A12 tp_confirm_sec."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from trading.auto_sell import PendingSell, freshness_invalidate
from trading.auto_stop import StopEntry, decide
from trading.entry_guard import GuardCheck, GuardResult, check_preflight
from trading.exit_policy import tp_confirm_sec


class TestA10Preflight(unittest.TestCase):
    def test_drift_blocks(self) -> None:
        with patch("trading.entry_guard.get_entry_guard", return_value={
            "preflight_enabled": True,
            "preflight_max_drift_pct": 1.0,
            "preflight_keys": [],
        }):
            r = check_preflight("h", "005930", 10000, 1, fresh_price=10200, name="삼성")
        self.assertEqual(r.verdict, "block")
        self.assertTrue(any(c.key == "drift" and c.ok is False for c in r.checks))

    def test_disabled_pass(self) -> None:
        with patch("trading.entry_guard.get_entry_guard", return_value={"preflight_enabled": False}):
            r = check_preflight("h", "005930", 10000, 1, fresh_price=12000)
        self.assertTrue(r.disabled)
        self.assertEqual(r.verdict, "pass")

    def test_quote_fail_open(self) -> None:
        with patch("trading.entry_guard.get_entry_guard", return_value={
            "preflight_enabled": True,
            "preflight_max_drift_pct": 1.0,
            "preflight_keys": [],
        }):
            r = check_preflight("h", "005930", 10000, 1, fresh_price=0)
        self.assertEqual(r.verdict, "pass")


class TestA11Freshness(unittest.TestCase):
    def test_risk_recovery_invalidates(self) -> None:
        o = PendingSell("005930", "삼성", 10, 70000, 65000, 80, "위험 손절")
        reason = freshness_invalidate(o, 68000, invalidate_pct=3.0)
        self.assertIn("반등", reason)

    def test_risk_small_move_ok(self) -> None:
        o = PendingSell("005930", "삼성", 10, 70000, 65000, 80, "위험 손절")
        self.assertEqual(freshness_invalidate(o, 66000, invalidate_pct=3.0), "")

    def test_profit_fade_invalidates(self) -> None:
        o = PendingSell("005930", "삼성", 10, 70000, 80000, 80, "최종 익절")
        reason = freshness_invalidate(o, 76000, invalidate_pct=3.0)
        self.assertIn("되돌림", reason)

    def test_profit_hold_ok(self) -> None:
        o = PendingSell("005930", "삼성", 10, 70000, 80000, 80, "최종 익절")
        self.assertEqual(freshness_invalidate(o, 79000, invalidate_pct=3.0), "")


class TestA12TpConfirm(unittest.TestCase):
    def _entry(self, **kw) -> StopEntry:
        e = StopEntry(
            stk_cd="005930",
            stk_nm="삼성전자",
            qty=9,
            stop_price=65000,
            entry_price=70000,
            ord_no="1",
            registered_at="2026-01-01T00:00:00",
            status="held",
            tp1=72000,
            tp2=84000,
            stage=0,
            base_qty=9,
            atr_pct=3.0,
        )
        for k, v in kw.items():
            setattr(e, k, v)
        return e

    def test_tp_confirm_helper(self) -> None:
        self.assertEqual(tp_confirm_sec({"tp_confirm_sec": 15}), 15.0)
        self.assertEqual(tp_confirm_sec({"tp_confirm_sec": 0}), 0.0)

    def test_tp1_waits_confirm(self) -> None:
        e = self._entry()
        cfg = {"confirm_sec": 60, "tp_confirm_sec": 15, "final_take_mode": "partial_trail"}
        self.assertIsNone(decide(e, 73000, 9, now=100.0, opening=False, cfg=cfg))
        self.assertGreater(e.tp_breach_at, 0)
        self.assertIsNone(decide(e, 73000, 9, now=110.0, opening=False, cfg=cfg))
        reason, qty = decide(e, 73000, 9, now=116.0, opening=False, cfg=cfg)
        self.assertEqual(reason, "tp1")
        self.assertEqual(qty, 3)

    def test_tp_drop_clears_timer(self) -> None:
        e = self._entry()
        cfg = {"confirm_sec": 60, "tp_confirm_sec": 15}
        decide(e, 73000, 9, now=100.0, opening=False, cfg=cfg)
        self.assertGreater(e.tp_breach_at, 0)
        self.assertIsNone(decide(e, 71000, 9, now=105.0, opening=False, cfg=cfg))
        self.assertEqual(e.tp_breach_at, 0.0)

    def test_zero_confirm_immediate(self) -> None:
        e = self._entry(stage=1, high_water=80000)
        cfg = {
            "confirm_sec": 60,
            "tp_confirm_sec": 0,
            "final_take_mode": "full",
            "breakeven_pct": 0.3,
            "trail_k": [1.2, 1.0, 0.8],
            "trail_tiers_pct": [10.0, 20.0],
            "trail_min_pct": 2.0,
            "trail_max_pct": 6.0,
        }
        reason, qty = decide(e, 85000, 9, now=100.0, opening=False, cfg=cfg)
        self.assertEqual(reason, "tp2")
        self.assertEqual(qty, 9)


if __name__ == "__main__":
    unittest.main()
