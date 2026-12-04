"""recmtotal R12 live · R11 session · R10 freshness."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from trading.recm_total import TotalResult
from trading.recm_total_rules import (
    apply_live_entry_check,
    apply_session_act_gate,
    apply_signal_freshness,
    session_act_phase,
)


def _item(
    code: str,
    *,
    total: int = 70,
    plan: dict | None = None,
    metrics: dict | None = None,
    log_action: str = "buy_ok",
) -> SimpleNamespace:
    ch = SimpleNamespace(
        code=code,
        name=code,
        plan=plan or {"entry": 10000, "stop": 9500, "target": 11000, "rr": 2.0},
        metrics=metrics or {"close": 10000, "gap_ma20": 0.5},
        liquidity=None,
    )
    return SimpleNamespace(
        chart=ch,
        data=SimpleNamespace(investor=[]),
        sd=SimpleNamespace(total=60),
        total=total,
        log_action=log_action,
        log_note="",
    )


class LiveEntryTest(unittest.TestCase):
    def test_premium_blocks(self) -> None:
        item = _item("A", plan={"entry": 10000, "stop": 9500, "target": 12000})
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"live_entry_check": True, "live_check_top_n": 5, "chase_gap_pct": 4.0},
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"plan_max_premium_pct": 2.0, "max_change_pct": 8.0, "gap_pct": 4.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "api.ka10001.fn_ka10001",
            return_value={"cur_prc": "10500", "flu_rt": "1.0"},
        ):
            apply_live_entry_check(result, host="h")
        self.assertEqual(item.log_action, "buy_block")
        self.assertIn("PREMIUM", result.rule_notes["A"])

    def test_live_ok_stamps(self) -> None:
        item = _item("B")
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"live_entry_check": True, "live_check_top_n": 5, "chase_gap_pct": 4.0},
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={"plan_max_premium_pct": 2.0, "max_change_pct": 8.0, "gap_pct": 4.0},
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "api.ka10001.fn_ka10001",
            return_value={"cur_prc": "10050", "flu_rt": "0.5"},
        ):
            apply_live_entry_check(result, host="h")
        self.assertEqual(item.log_action, "buy_ok")
        self.assertIn("live=", result.rule_notes["B"])


class SessionGateTest(unittest.TestCase):
    def test_phase_closed(self) -> None:
        with mock.patch("utils.market_hours.is_market_open", return_value=False):
            self.assertEqual(session_act_phase(datetime(2026, 12, 3, 18, 0)), "closed")

    def test_closed_demotes_buy_ok(self) -> None:
        item = _item("A")
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"session_act_gate": True, "close_guard_min": 20},
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={
                "start": "09:10",
                "end": "15:15",
                "gap_wait_until": "10:00",
                "early_until": "10:30",
                "min_value_pace": 0.5,
            },
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "trading.recm_total_rules.session_act_phase", return_value="closed"
        ):
            apply_session_act_gate(result)
        self.assertEqual(item.log_action, "observe")
        self.assertIn("NO_ACT", result.rule_notes["A"])
        self.assertEqual(result.timing_phase, "closed")

    def test_gap_wait_chase_blocks(self) -> None:
        item = _item("A")
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        result.rule_notes = {"A": "CHASE(gap_ma20=+5.0%)"}
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"session_act_gate": True, "close_guard_min": 20},
        ), mock.patch(
            "trading.recm_total_rules.get_entry_guard",
            return_value={
                "start": "09:10",
                "end": "15:15",
                "gap_wait_until": "10:00",
                "early_until": "10:30",
                "min_value_pace": 0.5,
            },
        ), mock.patch(
            "utils.settings.get_auto_buy_settings", return_value={"min_score": 50}
        ), mock.patch(
            "trading.recm_total_rules.session_act_phase", return_value="gap_wait"
        ):
            apply_session_act_gate(result)
        self.assertEqual(item.log_action, "buy_block")
        self.assertIn("GAP_WAIT", result.rule_notes["A"])


class FreshnessTest(unittest.TestCase):
    def test_stale_demotes(self) -> None:
        item = _item("A")
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        result.run_at = datetime.now() - timedelta(seconds=1200)
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"signal_max_age_sec": 900, "stale_demote": True},
        ):
            apply_signal_freshness(result)
        self.assertTrue(result.signal_stale)
        self.assertEqual(item.log_action, "observe")
        self.assertIn("STALE", result.rule_notes["A"])

    def test_fresh_keeps(self) -> None:
        item = _item("A")
        result = TotalResult("0", "c", 1, "pullback", {})
        result.ranked = [item]
        result.run_at = datetime.now() - timedelta(seconds=60)
        with mock.patch(
            "trading.recm_total_rules.get_recmtotal_settings",
            return_value={"signal_max_age_sec": 900, "stale_demote": True},
        ):
            apply_signal_freshness(result)
        self.assertFalse(result.signal_stale)
        self.assertEqual(item.log_action, "buy_ok")


if __name__ == "__main__":
    unittest.main()
