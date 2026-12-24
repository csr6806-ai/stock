"""갭 대기큐 ready 재검증, 최근 체결강도 하한, 원자적 저장."""

from __future__ import annotations

import json
import logging
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from trading.entry_guard import GuardCheck
from trading import gap_queue as gq


CFG = {
    "gap_wait_until": "10:00",
    "gap_queue_expire": "11:30",
    "gap_early_release_enabled": True,
    "gap_early_release_from": "09:30",
    "gap_early_release_min_strength": 115.0,
    "gap_early_release_last_min_strength": 100.0,
    "gap_ready_ttl_min": 20,
    "gap_ready_recheck_enabled": True,
    "gap_ready_recheck_min_strength": 95.0,
    "vwap_max_premium_pct": 3.0,
    "min_strength": 100.0,
    "block_strength": 90.0,
}


def _at(hour: int, minute: int) -> datetime:
    return datetime(2026, 3, 6, hour, minute, 0)


class GapRecheckTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "pending_gap_queue.json"
        self.patch = mock.patch.object(gq, "_STATE_FILE", self.path)
        self.patch.start()
        self.cfg_patch = mock.patch.object(gq, "get_entry_guard", return_value=CFG)
        self.cfg_patch.start()

    def tearDown(self) -> None:
        self.cfg_patch.stop()
        self.patch.stop()
        self.tmp.cleanup()

    def _eval(self, strength):
        vwap = GuardCheck("vwap", "VWAP", True, "vwap")
        series = strength if isinstance(strength, list) else [strength]
        avg = sum(series) / len(series)
        st = GuardCheck("strength", "체결강도", avg >= 100.0, "strength")
        with mock.patch("trading.entry_guard.check_vwap", return_value=vwap), mock.patch(
            "trading.entry_guard.check_strength", return_value=st
        ):
            return gq.evaluate_gap_queue_entry(
                now=_at(9, 40), price=10000, minutes=[{"close": 10000}], strength=strength, cfg=CFG
            )

    def test_latest_strength_floor_blocks_early_release(self) -> None:
        status, detail = self._eval([140, 130, 88])
        self.assertEqual(status, gq.STATUS_WAITING)
        self.assertIn("최근 체결강도 약화", detail)
        status, detail = self._eval([112, 118, 121])
        self.assertEqual(status, gq.STATUS_READY)

    def _seed_ready(self, ready_at: datetime) -> None:
        gq.enqueue("005930", name="삼성전자", gap=5.0, now=_at(9, 0))
        self.assertTrue(gq.mark_status("005930", gq.STATUS_READY, detail="ready", now=ready_at))

    def test_ready_within_ttl_skips_quote(self) -> None:
        ready_at = _at(9, 40)
        self._seed_ready(ready_at)
        calls = {"n": 0}

        def quote(_code):
            calls["n"] += 1
            return {"price": 10000, "minutes": [], "strength": [120]}

        gq.refresh_queue(now=ready_at + timedelta(minutes=10), quote_fn=quote)
        self.assertEqual(calls["n"], 0)
        item = gq.list_items(now=ready_at, active_only=False)[0]
        self.assertEqual(item.status, gq.STATUS_READY)

    def test_ready_ttl_vwap_break_demotes(self) -> None:
        ready_at = _at(9, 40)
        self._seed_ready(ready_at)
        vwap = GuardCheck("vwap", "VWAP", False, "below")
        with mock.patch("trading.entry_guard.check_vwap", return_value=vwap):
            gq.refresh_queue(
                now=ready_at + timedelta(minutes=25),
                quote_fn=lambda _c: {"price": 9000, "minutes": [{"close": 9000}], "strength": [120]},
            )
        item = gq.list_items(now=ready_at, active_only=False)[0]
        self.assertEqual(item.status, gq.STATUS_WAITING)
        self.assertEqual(item.demoted_count, 1)

    def test_ready_ttl_quote_failure_stays_ready(self) -> None:
        ready_at = _at(9, 40)
        self._seed_ready(ready_at)
        gq.refresh_queue(now=ready_at + timedelta(minutes=25), quote_fn=lambda _c: None)
        item = gq.list_items(now=ready_at, active_only=False)[0]
        self.assertEqual(item.status, gq.STATUS_READY)

    def test_ready_ttl_pass_refreshes_ready_at(self) -> None:
        ready_at = _at(9, 40)
        self._seed_ready(ready_at)
        later = ready_at + timedelta(minutes=25)
        vwap = GuardCheck("vwap", "VWAP", True, "ok")
        with mock.patch("trading.entry_guard.check_vwap", return_value=vwap):
            gq.refresh_queue(
                now=later,
                quote_fn=lambda _c: {"price": 10100, "minutes": [{"close": 10100}], "strength": [120]},
            )
        item = gq.list_items(now=later, active_only=False)[0]
        self.assertEqual(item.status, gq.STATUS_READY)
        self.assertEqual(item.ready_at, later.isoformat(timespec="seconds"))

    def test_cas_does_not_revive_consumed(self) -> None:
        gq.enqueue("005930", name="삼성전자", gap=5.0, now=_at(9, 0))
        gq.mark_status("005930", gq.STATUS_READY, now=_at(9, 40))
        gq.consume("005930", now=_at(9, 41))
        ok = gq.mark_status(
            "005930",
            gq.STATUS_WAITING,
            detail="강등",
            now=_at(9, 50),
            expected_status=gq.STATUS_READY,
        )
        self.assertFalse(ok)
        item = gq.list_items(now=_at(9, 50), active_only=False)[0]
        self.assertEqual(item.status, gq.STATUS_CONSUMED)

    def test_corrupt_state_warns_and_save_leaves_no_tmp(self) -> None:
        self.path.write_text("{bad", encoding="utf-8")
        with self.assertLogs(gq.logger, level="WARNING"):
            items = gq.list_items(now=_at(9, 0), active_only=False)
        self.assertEqual(items, [])
        gq.enqueue("005930", name="삼성전자", gap=5.0, now=_at(9, 0))
        leftovers = list(Path(self.tmp.name).glob("*.tmp")) + list(Path(self.tmp.name).glob(".gap_queue_*"))
        self.assertEqual(leftovers, [])
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["items"][0]["code"], "005930")

    def test_report_mentions_demotion_without_emoji(self) -> None:
        text = gq.format_gap_early_release_report(
            total=2, early_n=1, regular_n=0, waiting_n=1, expired_n=0, weak_latest_n=1, demoted_n=1
        )
        self.assertIn("최근 체결강도 약화 보류: 1종목", text)
        self.assertIn("ready 재검증 강등", text)
        self.assertFalse(any(ord(ch) > 0x1F300 for ch in text))


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    unittest.main()
