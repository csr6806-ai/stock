"""WR15 soft-exit freshness · WR16 ignore escalate · WR17 dwell."""

from __future__ import annotations

import time
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from trading.external_exit_pending import SoftExitItem, filter_soft_exit_freshness
from trading.external_watch_state import soft_exit_reoffer_gate
from trading.position_action import FULL_STOP, PARTIAL_TAKE, REDUCE, REBOUND_EXIT
from trading.watch_real_rules import (
    rebound_dwell_ready,
    soft_exit_age_stale,
    soft_exit_freshness_reason,
    soft_exit_in_exec_window,
)


class TestWR15Freshness(unittest.TestCase):
    def test_risk_recovery_invalidates(self) -> None:
        reason = soft_exit_freshness_reason(
            kind=REDUCE, tag="[비중축소]", seed_price=10000, live_price=10400, invalidate_pct=3.0
        )
        self.assertIn("반등", reason)

    def test_profit_fade_invalidates(self) -> None:
        reason = soft_exit_freshness_reason(
            kind=PARTIAL_TAKE, tag="[익절]", seed_price=10000, live_price=9600, invalidate_pct=3.0
        )
        self.assertIn("되돌림", reason)

    def test_critical_not_age_stale(self) -> None:
        self.assertFalse(soft_exit_age_stale(FULL_STOP, 2000, 900))
        self.assertTrue(soft_exit_age_stale(REDUCE, 2000, 900))

    def test_filter_drops_stale_mid(self) -> None:
        it = SoftExitItem("005930", "삼성", "[정체]", "x", -1.0, action_kind="stagnant_exit", seed_price=10000)
        with patch(
            "utils.settings.get_portfolio_advisor",
            return_value={
                "soft_exit_freshness": True,
                "soft_exit_invalidate_pct": 3.0,
                "soft_exit_max_age_sec": 60,
                "soft_exit_freshness_fail_open": True,
            },
        ):
            kept, notes = filter_soft_exit_freshness(
                [it], live_by_code={"005930": 10000}, pending_created_at=time.time() - 120
            )
        self.assertEqual(kept, [])
        self.assertTrue(any("STALE" in n for n in notes))


class TestWR16Escalate(unittest.TestCase):
    def test_cooldown_blocks(self) -> None:
        row = {
            "last_ignored_tag": "[정체]",
            "soft_exit_ignored_count": 1,
            "last_ignored_at": datetime.now().isoformat(timespec="seconds"),
            "last_ignored_pnl": 0.5,
        }
        cfg = {
            "soft_exit_escalate_enabled": True,
            "soft_exit_escalate_after": 1,
            "soft_exit_worsen_pct": 1.0,
            "soft_exit_reoffer_cooldown_min": 30,
            "soft_exit_critical_cooldown_min": 10,
        }
        allow, _ = soft_exit_reoffer_gate(row, tag="[정체]", kind="stagnant_exit", pnl_pct=0.4, cfg=cfg)
        self.assertFalse(allow)

    def test_worsen_allows_escalate(self) -> None:
        row = {
            "last_ignored_tag": "[정체]",
            "soft_exit_ignored_count": 2,
            "last_ignored_at": datetime.now().isoformat(timespec="seconds"),
            "last_ignored_pnl": 0.5,
        }
        cfg = {
            "soft_exit_escalate_enabled": True,
            "soft_exit_escalate_after": 1,
            "soft_exit_worsen_pct": 1.0,
            "soft_exit_reoffer_cooldown_min": 30,
            "soft_exit_critical_cooldown_min": 10,
        }
        allow, note = soft_exit_reoffer_gate(row, tag="[정체]", kind="stagnant_exit", pnl_pct=-1.0, cfg=cfg)
        self.assertTrue(allow)
        self.assertIn("재촉구", note)


class TestWR17Dwell(unittest.TestCase):
    def test_rebound_dwell(self) -> None:
        started = datetime.now() - timedelta(seconds=35)
        self.assertTrue(rebound_dwell_ready(started.isoformat(), confirm_sec=30))
        self.assertFalse(rebound_dwell_ready(datetime.now().isoformat(), confirm_sec=30))

    def test_rebound_exec_needs_dwell(self) -> None:
        row = {"rebound": 100000, "rebound_hit": False, "near_rebound_since": ""}
        with patch(
            "trading.watch_real_rules._pos_cfg",
            return_value={
                "exec_window_enabled": True,
                "rebound_approach_pct": 1.5,
                "pulse_rebound_dwell": True,
                "rebound_approach_confirm_sec": 30,
            },
        ):
            # approach band but no dwell timer
            self.assertFalse(soft_exit_in_exec_window(REBOUND_EXIT, price=99000, state_row=row))
            row["near_rebound_since"] = (datetime.now() - timedelta(seconds=40)).isoformat()
            self.assertTrue(soft_exit_in_exec_window(REBOUND_EXIT, price=99000, state_row=row))
            # hard touch
            self.assertTrue(soft_exit_in_exec_window(REBOUND_EXIT, price=100000, state_row={"rebound": 100000}))


if __name__ == "__main__":
    unittest.main()
