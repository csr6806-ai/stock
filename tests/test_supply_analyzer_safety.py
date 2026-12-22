"""수급 분석기 수치 방어·시각 정렬·TTL 캐시.  python -m unittest tests.test_supply_analyzer_safety"""

from __future__ import annotations

import math
import unittest
from unittest import mock

import pandas as pd

from trading import supply_analyzer as sa


class SignedAndTimeTest(unittest.TestCase):
    def test_signed_safe_values(self) -> None:
        cases = {
            None: 0,
            "": 0,
            "   ": 0,
            "inf": 0,
            "-inf": 0,
            "nan": 0,
            True: 0,
            False: 0,
            "1,234": 1234,
            "-567": -567,
        }
        for raw, expected in cases.items():
            self.assertEqual(sa._signed(raw), expected, raw)

    def test_time_property_rejects_broken_tm(self) -> None:
        for tm in ("93", "", None):
            est = sa.IntradayEstimate(tm or "", 1, 1)
            self.assertNotIn(":", est.time)
        normal = sa.IntradayEstimate("141300", 1, 2)
        self.assertEqual(normal.time, "14:13")


class IntradayLoadTest(unittest.TestCase):
    def setUp(self) -> None:
        sa.clear_intraday_estimate_cache()

    def tearDown(self) -> None:
        sa.clear_intraday_estimate_cache()

    def test_unpadded_time_picks_later_row(self) -> None:
        body = {
            "return_code": 0,
            "opmr_invsr_trde_chart": [
                {"tm": "93000", "frgnr_invsr": "10", "orgn": "1"},
                {"tm": "103000", "frgnr_invsr": "20", "orgn": "2"},
            ],
        }
        with mock.patch("trading.supply_analyzer.fn_ka10064", return_value=body) as fn:
            est = sa.load_intraday_estimate("http://host", "5930")
        self.assertIsNotNone(est)
        self.assertEqual(est.tm, "103000")
        self.assertEqual(est.foreign, 20)
        fn.assert_called_once()

    def test_ttl_cache_and_clear(self) -> None:
        body = {
            "return_code": 0,
            "opmr_invsr_trde_chart": [{"tm": "103000", "frgnr_invsr": "5", "orgn": "5"}],
        }
        with mock.patch("trading.supply_analyzer.fn_ka10064", return_value=body) as fn:
            first = sa.load_intraday_estimate("http://host", "005930")
            second = sa.load_intraday_estimate("http://host", "005930")
            self.assertEqual(fn.call_count, 1)
            self.assertEqual(first, second)
            sa.clear_intraday_estimate_cache()
            sa.load_intraday_estimate("http://host", "005930")
            self.assertEqual(fn.call_count, 2)

    def test_exception_and_non_dict_do_not_poison_cache(self) -> None:
        with mock.patch("trading.supply_analyzer.fn_ka10064", side_effect=RuntimeError("down")):
            self.assertIsNone(sa.load_intraday_estimate("http://host", "005930"))
        self.assertNotIn("005930", sa._est_cache)
        with mock.patch("trading.supply_analyzer.fn_ka10064", return_value=["bad"]):
            self.assertIsNone(sa.load_intraday_estimate("http://host", "005930"))
        self.assertNotIn("005930", sa._est_cache)

    def test_cache_cap(self) -> None:
        body = {
            "return_code": 0,
            "opmr_invsr_trde_chart": [{"tm": "103000", "frgnr_invsr": "1", "orgn": "1"}],
        }
        with mock.patch("trading.supply_analyzer.fn_ka10064", return_value=body):
            for i in range(260):
                sa.load_intraday_estimate("http://host", f"{i:06d}")
        self.assertLessEqual(len(sa._est_cache), sa._EST_CACHE_MAX)


class ComputeWindowsSafetyTest(unittest.TestCase):
    def test_nan_rows_do_not_crash_and_avg_is_finite(self) -> None:
        frame = pd.DataFrame(
            {
                "date": ["20261218", "20261219", "20261222"],
                "foreign": [10, None, float("nan")],
                "institution": [None, 4, ""],
                "trade_value": [1000, float("nan"), None],
                "provisional": [False, False, True],
            }
        )
        windows = sa.compute_windows(frame, None)
        self.assertIsNotNone(windows)
        self.assertTrue(math.isfinite(windows.avg_value))
        self.assertGreaterEqual(windows.avg_value, 0.0)


if __name__ == "__main__":
    unittest.main()
