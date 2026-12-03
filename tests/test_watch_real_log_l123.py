"""watch real L1 pulse jsonl · L2 anal snapshot+review · L3 digest/log.  python -m unittest tests.test_watch_real_log_l123"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


class PulseLogTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.pulse = root / "external_pulse.jsonl"
        self._p = mock.patch("trading.external_review_log._PULSE", self.pulse)
        self._p.start()

    def tearDown(self) -> None:
        self._p.stop()
        self._tmp.cleanup()

    def test_log_pulse_alerts(self) -> None:
        from trading.external_review_log import log_pulse_alerts, read_pulses

        with mock.patch(
            "trading.external_review_log.get_watch_real_log",
            return_value={"pulse_jsonl": True},
        ):
            log_pulse_alerts("한투", "eval", [])
            self.assertFalse(self.pulse.exists())
            log_pulse_alerts("한투", "eval", ["[방어선] X", "[골든타임] Y"])
        rows = read_pulses(days=1, account="한투")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["alerts"], ["[방어선] X", "[골든타임] Y"])
        self.assertEqual(rows[0]["mode"], "eval")


class AnalSnapshotTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.snap = root / "external_snapshots.jsonl"
        self._p = mock.patch("trading.external_review_log._SNAPSHOTS", self.snap)
        self._p.start()

    def tearDown(self) -> None:
        self._p.stop()
        self._tmp.cleanup()

    def test_anal_enriched_snapshot(self) -> None:
        from trading.external_review_log import log_external_snapshot, read_snapshots
        from trading.position_action import PositionAction

        holding = SimpleNamespace(code="005930", name="삼성전자", qty=10, avg_price=70000.0)
        p = SimpleNamespace(holding=holding, price=68000, return_pct=-2.8)
        pf = SimpleNamespace(account="한투", evaluated=[p], weight_pct=lambda _p: 15.0)
        guide = SimpleNamespace(final_floor_price=67000, rebound_target_price=72000)
        row = SimpleNamespace(
            position=p,
            total_score=42,
            action=PositionAction("full_stop", "전량 손절", "y"),
            weight_pct=15.0,
            missed_guide=guide,
        )
        with mock.patch(
            "trading.external_review_log.get_watch_real_log",
            return_value={"intraday_jsonl": True},
        ):
            log_external_snapshot(pf, mode="anal", rows=[row])
        data = read_snapshots(days=1, account="한투")
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["mode"], "anal")
        self.assertEqual(data[0]["score"], 42)
        self.assertEqual(data[0]["floor"], 67000)
        self.assertIn("전량", data[0]["action"])


class DigestAndReviewTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.snap = root / "external_snapshots.jsonl"
        self.pulse = root / "external_pulse.jsonl"
        self.adv = root / "external_advisor.jsonl"
        self._patches = [
            mock.patch("trading.external_review_log._SNAPSHOTS", self.snap),
            mock.patch("trading.external_review_log._PULSE", self.pulse),
            mock.patch("trading.external_review_log._ADVISOR", self.adv),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def _seed(self) -> None:
        from datetime import datetime

        from trading.external_review_log import (
            log_advisor_result,
            log_external_snapshot,
            log_pulse_alerts,
        )
        from trading.portfolio_advisor import AdvisorResult

        holding = SimpleNamespace(code="005930", name="삼성전자", qty=10, avg_price=70000.0)
        p = SimpleNamespace(holding=holding, price=71000, return_pct=1.4)
        pf = SimpleNamespace(account="한투", evaluated=[p], weight_pct=lambda _p: 20.0)
        with mock.patch(
            "trading.external_review_log.get_watch_real_log",
            return_value={"intraday_jsonl": True, "advisor_jsonl": True, "pulse_jsonl": True},
        ):
            log_external_snapshot(pf, mode="eval")
            log_pulse_alerts("한투", "eval", ["[골든타임] 삼성전자(005930) -5.0%"])
            log_advisor_result("한투", "anal", AdvisorResult(bullets=["비중 축소 검토"], model="t"))
        # ensure date field present (already written)
        self.assertTrue(self.snap.is_file())
        _ = datetime.now()

    def test_digest_and_format_log(self) -> None:
        from trading.external_review_log import format_account_log, format_day_digest, format_recent_pulses

        self._seed()
        digest = format_day_digest(account="한투")
        self.assertIn("한투", digest)
        self.assertIn("펄스", digest)
        log = format_account_log("한투", days=1)
        self.assertIn("watch real 로그", log)
        pulse = format_recent_pulses("한투", limit=5)
        self.assertIn("골든타임", pulse)

    def test_trade_review_jsonl_section(self) -> None:
        from trading.trade_review import _external_trend_from_jsonl

        self._seed()
        lines = _external_trend_from_jsonl(days=3)
        self.assertTrue(any("한투" in ln for ln in lines))
        self.assertTrue(any("jsonl" in ln for ln in lines))


class SettingsWatchRealLogTest(unittest.TestCase):
    def test_defaults_include_pulse_eod(self) -> None:
        from utils.settings import get_watch_real_log

        cfg = get_watch_real_log()
        self.assertIn("pulse_jsonl", cfg)
        self.assertIn("eod_digest_time", cfg)
        self.assertTrue(cfg["pulse_jsonl"])
        self.assertEqual(cfg["eod_digest_time"], "15:40")


if __name__ == "__main__":
    unittest.main()
