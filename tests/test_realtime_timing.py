"""실시간 디바운싱·MTF 역배열·데드크로스 선제 청산.  python -m unittest tests.test_realtime_timing"""

from __future__ import annotations

import unittest
from unittest import mock

import pandas as pd

from realtime.signal_debounce import SignalDebouncer
from trading.dead_cross import preempt_sell_qty, should_preempt_partial
from trading.mtf_filter import check_entry_timing, value_pace
from utils.ma import is_daily_reverse_align


class DebounceTest(unittest.TestCase):
    def test_cooldown_blocks_duplicate(self) -> None:
        d = SignalDebouncer(cooldown_sec=10.0, suppress_snapshot_sec=0.0)
        self.assertTrue(d.allow("005930", event="편입", now=100.0))
        self.assertFalse(d.allow("005930", event="편입", now=105.0))
        self.assertTrue(d.allow("005930", event="편입", now=111.0))
        self.assertEqual(d.stats.blocked, 1)
        self.assertEqual(d.stats.passed, 2)

    def test_snapshot_suppress_after_reconnect(self) -> None:
        d = SignalDebouncer(cooldown_sec=0.0, suppress_snapshot_sec=5.0)
        d.mark_reconnect(now=100.0)
        self.assertFalse(d.allow("005930", event="조회", is_snapshot=True, now=101.0))
        self.assertTrue(d.allow("005930", event="조회", is_snapshot=True, now=106.0))
        self.assertGreaterEqual(d.stats.snapshot_blocked, 1)


class MtfReverseTest(unittest.TestCase):
    def test_reverse_align_holds_entry(self) -> None:
        # 하락 추세: 종가가 점점 낮아져 MA5 < MA20 < MA60
        closes = [100 - i * 0.5 for i in range(80)]
        closes.reverse()  # 과거→최신 상승? wait — we want declining
        closes = [60 + i * 0.8 for i in range(80)]  # rising → not reverse
        self.assertFalse(is_daily_reverse_align(closes))

        declining = [120 - i * 0.7 for i in range(80)]  # past high → recent low
        self.assertTrue(is_daily_reverse_align(declining))

    def test_check_entry_timing_reverse_hold(self) -> None:
        declining = [120 - i * 0.7 for i in range(80)]
        dates = [f"202601{i+1:02d}" if i < 31 else f"202602{i-30:02d}" for i in range(80)]
        # simplify dates
        dates = [f"2026{(i // 28) + 1:02d}{(i % 28) + 1:02d}" for i in range(80)]
        daily = pd.DataFrame(
            {
                "date": dates,
                "close": declining,
                "trade_value": [1000.0] * 80,
                "open": declining,
                "high": declining,
                "low": declining,
                "volume": [1000] * 80,
            }
        )
        with mock.patch(
            "trading.mtf_filter.get_realtime_timing",
            return_value={"mtf_require_daily_align": True, "debounce_sec": 30, "dead_cross_preempt_ratio": 0.33},
        ), mock.patch(
            "trading.mtf_filter.get_entry_guard",
            return_value={"min_value_pace": 0.5},
        ):
            # no today row → pace None (ok), reverse True → hold
            r = check_entry_timing(daily, record_stats=False)
        self.assertTrue(r.reverse)
        self.assertFalse(r.ok)
        self.assertIn("역배열", r.reason)


class DeadCrossPreemptTest(unittest.TestCase):
    def test_preempt_qty_ratio(self) -> None:
        with mock.patch(
            "utils.settings.get_realtime_timing",
            return_value={"dead_cross_preempt_ratio": 0.33},
        ):
            self.assertEqual(preempt_sell_qty(100, 0.33), 33)
            self.assertEqual(preempt_sell_qty(2, 0.33), 1)
            self.assertEqual(preempt_sell_qty(0, 0.33), 0)

    def test_should_preempt_requires_supply_weak(self) -> None:
        with mock.patch("trading.jggs_stream.is_supply_weak", return_value=False):
            self.assertFalse(should_preempt_partial("005930"))
        with mock.patch("trading.jggs_stream.is_supply_weak", return_value=True):
            self.assertTrue(should_preempt_partial("005930"))


class SettingsTimingTest(unittest.TestCase):
    def test_defaults(self) -> None:
        from utils.settings import get_realtime_timing

        cfg = get_realtime_timing()
        self.assertEqual(int(cfg["debounce_sec"]), 30)
        self.assertTrue(cfg["mtf_require_daily_align"])
        self.assertAlmostEqual(float(cfg["dead_cross_preempt_ratio"]), 0.33, places=2)


if __name__ == "__main__":
    unittest.main()
