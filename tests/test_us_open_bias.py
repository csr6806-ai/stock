"""시초 미국 섹터 동조 갭 허용.
python -m unittest tests.test_us_open_bias
"""

from __future__ import annotations

import unittest
from datetime import datetime
from unittest import mock

import pandas as pd

from trading.entry_guard import check_chase
from types import SimpleNamespace

from trading.us_open_bias import (
    gap_allows_for_code,
    open_sort_adjust,
    set_lookup,
    sort_opening_candidates,
    tailwind_gap_allows,
)

_CFG = {
    "enabled": True,
    "window_until": "10:00",
    "tailwind_min_us_pct": 0.8,
    "tailwind_max_gap_pct": 7.0,
    "tailwind_gap_slack_pct": 3.0,
    "lead_confirm_enabled": False,
}


def _daily(prev: float, opened: float, close: float) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": ["20261230", "20261231"],
            "open": [prev, opened],
            "high": [prev, max(opened, close)],
            "low": [prev, min(opened, close)],
            "close": [prev, close],
        }
    )


class TailwindGapTest(unittest.TestCase):
    def tearDown(self) -> None:
        set_lookup(None)

    def test_aligned_gap_allows_before_ten(self) -> None:
        now = datetime(2026, 12, 31, 9, 20)
        self.assertTrue(tailwind_gap_allows(4.5, 2.0, now=now, cfg=_CFG))
        self.assertFalse(tailwind_gap_allows(6.2, 2.0, now=now, cfg=_CFG))
        self.assertFalse(tailwind_gap_allows(7.0, 5.0, now=now, cfg=_CFG))
        self.assertFalse(tailwind_gap_allows(4.5, None, now=now, cfg=_CFG))
        self.assertFalse(tailwind_gap_allows(4.5, 2.0, now=datetime(2026, 12, 31, 10, 0), cfg=_CFG))

    def test_missing_us_return_keeps_gap_wait(self) -> None:
        set_lookup(lambda code: None)
        now = datetime(2026, 12, 31, 9, 20)
        with mock.patch("trading.us_open_bias.load_cfg", return_value=_CFG):
            self.assertFalse(gap_allows_for_code("host", "000660", 4.5, now=now))

    def test_chase_skips_wait_when_sector_aligned(self) -> None:
        set_lookup(lambda code: 2.2)
        now = datetime(2026, 12, 31, 9, 20)
        daily = _daily(10000, 10450, 10480)
        cfg = {
            "max_change_pct": 8.0,
            "gap_pct": 4.0,
            "gap_wait_until": "10:00",
            "chase_hard_pct": 25.0,
        }
        with mock.patch("trading.us_open_bias.load_cfg", return_value=_CFG):
            chk = check_chase(daily, None, 10480, now, cfg, host="host", code="000660")
        self.assertTrue(chk.ok)
        self.assertIn("미국 섹터 동조", chk.detail)

        set_lookup(lambda code: None)
        with mock.patch("trading.us_open_bias.load_cfg", return_value=_CFG):
            blocked = check_chase(daily, None, 10480, now, cfg, host="host", code="000660")
        self.assertFalse(blocked.ok)
        self.assertTrue(blocked.severe)


class LeadTickerConfirmTest(unittest.TestCase):
    def tearDown(self) -> None:
        set_lookup(None)

    def test_weak_lead_ticker_keeps_gap_wait(self) -> None:
        set_lookup(lambda code: {"us_return_pct": 2.0, "lead_return_pct": -1.2})
        cfg = {**_CFG, "lead_confirm_enabled": True, "lead_ticker_floor_pct": -0.5}
        now = datetime(2026, 12, 31, 9, 20)
        with mock.patch("trading.us_open_bias.load_cfg", return_value=cfg):
            self.assertFalse(gap_allows_for_code("host", "000660", 4.5, now=now, us_return_pct=2.0))

    def test_missing_lead_ticker_uses_sector_only(self) -> None:
        set_lookup(lambda code: {"us_return_pct": 2.0})
        cfg = {**_CFG, "lead_confirm_enabled": True, "lead_ticker_floor_pct": -0.5}
        now = datetime(2026, 12, 31, 9, 20)
        with mock.patch("trading.us_open_bias.load_cfg", return_value=cfg):
            self.assertTrue(gap_allows_for_code("host", "000660", 4.5, now=now, us_return_pct=2.0))


class HeadwindSizeTest(unittest.TestCase):
    def tearDown(self) -> None:
        set_lookup(None)

    def test_weak_sector_cuts_size_without_blocking(self) -> None:
        from trading.us_open_bias import headwind_size_mult

        cfg = {**_CFG, "headwind_us_pct": -1.5, "headwind_size_mult": 0.85}
        now = datetime(2026, 12, 31, 9, 20)
        set_lookup(lambda code: -2.0)
        with mock.patch("trading.us_open_bias.load_cfg", return_value=cfg):
            self.assertEqual(headwind_size_mult("host", "000660", now=now), 0.85)
            self.assertLessEqual(int(1_000_000 * headwind_size_mult("host", "000660", now=now)), 1_000_000)
        set_lookup(lambda code: 0.4)
        with mock.patch("trading.us_open_bias.load_cfg", return_value=cfg):
            self.assertEqual(headwind_size_mult("host", "000660", now=now), 1.0)
        set_lookup(lambda code: None)
        with mock.patch("trading.us_open_bias.load_cfg", return_value=cfg):
            self.assertEqual(headwind_size_mult("host", "000660", now=now), 1.0)
        set_lookup(lambda code: -3.0)
        with mock.patch("trading.us_open_bias.load_cfg", return_value=cfg):
            self.assertEqual(headwind_size_mult("host", "000660", now=now, held=True), 1.0)


class GapQueueReleaseTest(unittest.TestCase):
    def tearDown(self) -> None:
        set_lookup(None)

    def test_tailwind_lowers_early_release_strength(self) -> None:
        from trading.gap_queue import STATUS_READY, STATUS_WAITING, evaluate_gap_queue_entry
        from trading.entry_guard import GuardCheck

        cfg = {
            "gap_wait_until": "10:00",
            "gap_queue_expire": "11:30",
            "gap_early_release_enabled": True,
            "gap_early_release_from": "09:30",
            "gap_early_release_min_strength": 115.0,
            "gap_early_release_last_min_strength": 100.0,
            "vwap_max_premium_pct": 3.0,
            "min_strength": 100.0,
            "block_strength": 90.0,
        }
        now = datetime(2026, 12, 31, 9, 40)
        vwap = GuardCheck("vwap", "VWAP", True, "vwap")
        strength = GuardCheck("strength", "체결강도", True, "strength")
        set_lookup(lambda code: {"us_return_pct": 1.5, "lead_return_pct": 0.4})
        with mock.patch("trading.entry_guard.check_vwap", return_value=vwap), mock.patch(
            "trading.entry_guard.check_strength", return_value=strength
        ), mock.patch("trading.us_open_bias.load_cfg", return_value={**_CFG, "lead_confirm_enabled": True, "queue_release_min_strength": 100.0}):
            ready, _ = evaluate_gap_queue_entry(
                now=now, price=10000, minutes=[{"close": 10000}], strength=102.0, cfg=cfg, host="host", code="000660"
            )
        self.assertEqual(ready, STATUS_READY)

        set_lookup(lambda code: {"us_return_pct": -0.4, "lead_return_pct": 0.2})
        with mock.patch("trading.entry_guard.check_vwap", return_value=vwap), mock.patch(
            "trading.entry_guard.check_strength", return_value=strength
        ), mock.patch("trading.us_open_bias.load_cfg", return_value={**_CFG, "lead_confirm_enabled": True}):
            waiting, _ = evaluate_gap_queue_entry(
                now=now, price=10000, minutes=[{"close": 10000}], strength=102.0, cfg=cfg, host="host", code="000660"
            )
        self.assertEqual(waiting, STATUS_WAITING)


class OpeningSortTest(unittest.TestCase):
    def tearDown(self) -> None:
        set_lookup(None)

    def _cand(self, code: str, score: int) -> SimpleNamespace:
        return SimpleNamespace(code=code, score=score, sd_score=50, avg_value=1000.0, skip="", rank=0)

    def test_close_scores_follow_us_sector(self) -> None:
        set_lookup(lambda code: {"A": -1.0, "B": 2.0}[code])
        rows = [self._cand("A", 71), self._cand("B", 70)]
        now = datetime(2026, 12, 31, 9, 20)
        with mock.patch("trading.us_open_bias.load_cfg", return_value={**_CFG, "open_sort_score_band": 3}):
            sort_opening_candidates(rows, "host", now=now)
        self.assertEqual([c.code for c in rows], ["B", "A"])
        band = {**_CFG, "open_sort_score_band": 3}
        self.assertGreater(open_sort_adjust(70, 2.0, band), open_sort_adjust(71, -1.0, band))

    def test_wide_score_gap_keeps_domestic_score(self) -> None:
        set_lookup(lambda code: {"A": -2.0, "B": 4.0}[code])
        rows = [self._cand("A", 80), self._cand("B", 70)]
        with mock.patch("trading.us_open_bias.load_cfg", return_value={**_CFG, "open_sort_score_band": 3}):
            sort_opening_candidates(rows, "host", now=datetime(2026, 12, 31, 9, 20))
        self.assertEqual([c.code for c in rows], ["A", "B"])

    def test_missing_us_return_keeps_score_order(self) -> None:
        set_lookup(lambda code: None)
        rows = [self._cand("A", 71), self._cand("B", 70)]
        with mock.patch("trading.us_open_bias.load_cfg", return_value=_CFG):
            sort_opening_candidates(rows, "host", now=datetime(2026, 12, 31, 9, 20))
        self.assertEqual([c.code for c in rows], ["A", "B"])


if __name__ == "__main__":
    unittest.main()
