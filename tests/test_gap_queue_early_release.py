"""갭 대기큐 조기해제·만료 연장 단위 테스트."""

from __future__ import annotations

import re
import unittest
from datetime import datetime
from unittest import mock

from trading.entry_guard import GuardCheck
from trading.gap_queue import (
    STATUS_EXPIRED,
    STATUS_READY,
    STATUS_WAITING,
    evaluate_gap_queue_entry,
    format_gap_early_release_report,
    format_gap_filter_report,
)


CFG = {
    "gap_pct": 4.0,
    "gap_wait_until": "10:00",
    "gap_queue_expire": "11:30",
    "gap_early_release_enabled": True,
    "gap_early_release_from": "09:30",
    "gap_early_release_min_strength": 115.0,
    "vwap_max_premium_pct": 3.0,
    "min_strength": 100.0,
    "block_strength": 90.0,
}

_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def _at(hour: int, minute: int) -> datetime:
    return datetime(2026, 3, 6, hour, minute, 0)


class GapEarlyReleaseTest(unittest.TestCase):
    def _eval(self, now, *, vwap_ok, strength, cfg=None):
        cfg = cfg or CFG
        vwap = GuardCheck("vwap", "VWAP", vwap_ok, "vwap")
        if strength is None:
            st = GuardCheck("strength", "체결강도", None, "missing")
        else:
            val = float(strength if not isinstance(strength, list) else sum(strength) / len(strength))
            st = GuardCheck("strength", "체결강도", val >= 100.0, "strength")
        with mock.patch("trading.entry_guard.check_vwap", return_value=vwap), mock.patch(
            "trading.entry_guard.check_strength", return_value=st
        ):
            return evaluate_gap_queue_entry(
                now=now, price=10000, minutes=[{"close": 10000}], strength=strength, cfg=cfg
            )

    def test_before_0930_always_waits(self) -> None:
        status, detail = self._eval(_at(9, 15), vwap_ok=True, strength=150.0)
        self.assertEqual(status, STATUS_WAITING)
        self.assertIn("개장초반", detail)

    def test_early_release_0940_strong_vwap_and_strength(self) -> None:
        status, detail = self._eval(_at(9, 40), vwap_ok=True, strength=122.4)
        self.assertEqual(status, STATUS_READY)
        self.assertIn("조기해제", detail)

    def test_early_release_0940_weak_strength_stays_waiting(self) -> None:
        status, _ = self._eval(_at(9, 40), vwap_ok=True, strength=101.2)
        self.assertEqual(status, STATUS_WAITING)

    def test_early_release_0940_missing_vwap_or_strength_waits(self) -> None:
        missing_vwap, _ = self._eval(_at(9, 40), vwap_ok=None, strength=122.4)
        self.assertEqual(missing_vwap, STATUS_WAITING)
        bad_vwap, _ = self._eval(_at(9, 40), vwap_ok=False, strength=122.4)
        self.assertEqual(bad_vwap, STATUS_WAITING)
        missing_st, _ = self._eval(_at(9, 40), vwap_ok=True, strength=None)
        self.assertEqual(missing_st, STATUS_WAITING)

    def test_early_release_disabled_keeps_1000_wait(self) -> None:
        cfg = {**CFG, "gap_early_release_enabled": False}
        status, detail = self._eval(_at(9, 45), vwap_ok=True, strength=140.0, cfg=cfg)
        self.assertEqual(status, STATUS_WAITING)
        self.assertIn("10:00", detail)

    def test_expire_extended_to_1130(self) -> None:
        active, _ = self._eval(_at(11, 15), vwap_ok=True, strength=110.0)
        self.assertEqual(active, STATUS_READY)
        expired, detail = self._eval(_at(11, 35), vwap_ok=True, strength=110.0)
        self.assertEqual(expired, STATUS_EXPIRED)
        self.assertIn("만료", detail)

    def test_gap_report_emoji_free(self) -> None:
        text = format_gap_early_release_report(
            total=4,
            early_n=1,
            regular_n=1,
            waiting_n=1,
            expired_n=1,
            early_lines=["조기해제(09:40): 005930 (VWAP OK, 체결강도 122.4 >= 115.0 -> ready)"],
            wait_lines=["대기유지(09:40): 000660 (체결강도 101.2 < 115.0 -> waiting)"],
        )
        legacy = format_gap_filter_report(
            total=3, immediate_n=1, deferred=[("삼성전자(005930)", 5.2)], early_released=1
        )
        blob = text + "\n" + legacy
        self.assertIn("====================", text)
        self.assertIn("[1] 갭 대기큐 조기해제 현황", text)
        self.assertIn("* 대기큐 대상: 4종목", text)
        self.assertIn("- 조기해제(09:40):", text)
        self.assertIn("- 만료기준: 11:30", text)
        self.assertIn("> 요약:", text)
        self.assertIn("[1]", legacy)
        self.assertIn("*", legacy)
        self.assertIn("-", legacy)
        self.assertIn(">", legacy)
        self.assertIsNone(_EMOJI.search(blob))


if __name__ == "__main__":
    unittest.main()
