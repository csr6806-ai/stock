"""프리플라이트 방향성 드리프트 · 추격 국면 대칭 보정."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trading import buy_followup as bf
from trading.buy_followup import (
    _effective_followup_limits,
    evaluate_followup_action,
    format_followup_adaptive_summary,
    record_buy_followup_outcome,
    reset_followup_session_stats,
)
from trading.entry_guard import check_preflight


_EG = {
    "preflight_enabled": True,
    "preflight_max_drift_pct": 1.0,
    "preflight_asymmetric_drift": True,
    "preflight_max_drop_pct": 2.0,
    "preflight_keys": [],
}

_FU = {
    "enabled": True,
    "followup_max_age_sec": 300,
    "followup_max_chase_pct": 1.2,
    "max_chase_pct": 1.2,
    "followup_min_rr": 1.3,
    "followup_max_spread_ticks": 3,
    "max_spread_ticks": 3,
    "followup_vwap_max_premium_pct": 2.5,
    "followup_check_vi": False,
    "followup_fail_closed": False,
    "followup_high_score_min": 75.0,
    "followup_bull_chase_bonus_pct": 0.4,
    "followup_max_chase_hard_cap_pct": 2.0,
    "followup_bull_vwap_bonus_pct": 0.5,
    "followup_rest_on_max_chase": True,
    "followup_vwap_optional_on_miss": True,
    "followup_bear_chase_delta_pct": -0.4,
    "followup_bear_vwap_delta_pct": -0.5,
    "followup_bear_min_rr_bonus": 0.3,
    "followup_bear_max_spread_ticks": 2,
    "followup_chase_min_floor_pct": 0.5,
    "followup_panic_block_market": True,
    "allow_market_fallback": True,
}


def _drift(result):
    return next(c for c in result.checks if c.key == "drift")


class PreflightDriftTest(unittest.TestCase):
    def test_up_chase_blocks(self) -> None:
        with mock.patch("trading.entry_guard.get_entry_guard", return_value=_EG):
            r = check_preflight("h", "005930", 10000, 1, fresh_price=10120)
        chk = _drift(r)
        self.assertFalse(chk.ok)
        self.assertTrue(chk.severe)
        self.assertEqual(chk.tag, "PREFLIGHT_DRIFT_UP")

    def test_pullback_allowed(self) -> None:
        with mock.patch("trading.entry_guard.get_entry_guard", return_value=_EG):
            r = check_preflight("h", "005930", 10000, 1, fresh_price=9870)
        chk = _drift(r)
        self.assertTrue(chk.ok)
        self.assertFalse(chk.severe)
        self.assertIn("눌림", chk.detail)
        self.assertEqual(chk.tag, "PULLBACK_INFO")

    def test_sharp_drop_blocks(self) -> None:
        with mock.patch("trading.entry_guard.get_entry_guard", return_value=_EG):
            r = check_preflight("h", "005930", 10000, 1, fresh_price=9750)
        chk = _drift(r)
        self.assertFalse(chk.ok)
        self.assertTrue(chk.severe)
        self.assertEqual(chk.tag, "PREFLIGHT_DROP_SHARP")

    def test_symmetric_compat_blocks_pullback(self) -> None:
        cfg = {**_EG, "preflight_asymmetric_drift": False}
        with mock.patch("trading.entry_guard.get_entry_guard", return_value=cfg):
            r = check_preflight("h", "005930", 10000, 1, fresh_price=9870)
        chk = _drift(r)
        self.assertFalse(chk.ok)
        self.assertTrue(chk.severe)


class FollowupRegimeTest(unittest.TestCase):
    def test_regime_limits(self) -> None:
        bull = _effective_followup_limits({"entry_score": 80}, _FU, regime="BULL")
        self.assertAlmostEqual(bull[0], 1.6)
        self.assertAlmostEqual(bull[1], 3.0)
        side = _effective_followup_limits({"entry_score": 80}, _FU, regime="SIDEWAYS")
        self.assertAlmostEqual(side[0], 1.2)
        self.assertEqual(side.max_spread_ticks, 3)
        bear = _effective_followup_limits({"entry_score": 60}, _FU, regime="BEAR")
        self.assertAlmostEqual(bear[0], 0.8)
        self.assertAlmostEqual(bear[2], 1.6)
        self.assertEqual(bear.max_spread_ticks, 2)
        panic = _effective_followup_limits({"entry_score": 60}, _FU, regime="PANIC")
        self.assertAlmostEqual(panic[0], 0.5)
        self.assertFalse(panic.allow_market_fallback)
        none = _effective_followup_limits({"entry_score": None}, _FU, regime=None)
        self.assertAlmostEqual(none[0], 1.2)
        self.assertEqual(none.market_state, "SIDEWAYS")

    def test_bear_chase_holds_limit(self) -> None:
        with mock.patch("utils.trade_costs.roundtrip_cost_pct", return_value=0.3):
            ev = evaluate_followup_action(
                orig_order_price=10000,
                proposed_price=10100,  # +1.0% > BEAR 0.8%
                signal_ts=1000,
                now_ts=1010,
                stop_price=9000,
                target_price=13000,
                vwap_price=10000,
                best_bid=10090,
                best_ask=10100,
                tick_size=10,
                vi_hard_blocked=False,
                cfg=_FU,
                entry_score=60,
                regime="BEAR",
            )
        self.assertEqual(ev.action, "HOLD_MAX_CHASE")

    def test_outcome_records_drift_and_zero_anchor(self) -> None:
        reset_followup_session_stats()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "buy_followup.jsonl"
            with mock.patch.object(bf, "_OUTCOME_PATH", path):
                record_buy_followup_outcome(
                    status="filled",
                    code="005930",
                    orig_price=10000,
                    proposed_price=9800,
                    market_state="BEAR",
                    effective_max_chase_pct=0.8,
                    effective_min_rr=1.6,
                    effective_max_spread_ticks=2,
                )
                record_buy_followup_outcome(
                    status="amended",
                    orig_price=0,
                    proposed_price=10000,
                )
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[0]["drift_dir"], "down")
        self.assertAlmostEqual(rows[0]["drift_pct_vs_anchor"], -2.0)
        self.assertEqual(rows[0]["market_state"], "BEAR")
        self.assertEqual(rows[1]["drift_pct_vs_anchor"], 0.0)
        text = format_followup_adaptive_summary()
        self.assertNotRegex(text, r"[\U0001F300-\U0001FAFF]")


if __name__ == "__main__":
    unittest.main()
