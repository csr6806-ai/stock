"""국면별 가중치 프로필·상하한·결측 재배분 단위 테스트."""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trading.total_score import calculate_total_score
from trading.weight_config import (
    DEFAULT_REGIME_WEIGHT_PROFILES,
    DEFAULT_WEIGHT_BOUNDS,
    DEFAULT_WEIGHTS,
    REGIME_KEYS,
    WeightConfigManager,
    WeightValidationError,
    normalize_regime_key,
    validate_weights,
)


class RegimeProfileShapeTest(unittest.TestCase):
    def test_four_profiles_keys_bounds_and_sum(self) -> None:
        self.assertEqual(set(DEFAULT_REGIME_WEIGHT_PROFILES), set(REGIME_KEYS))
        for key in REGIME_KEYS:
            profile = DEFAULT_REGIME_WEIGHT_PROFILES[key]
            self.assertEqual(set(profile), set(DEFAULT_WEIGHTS))
            self.assertTrue(math.isclose(sum(profile.values()), 1.0, abs_tol=1e-9))
            checked = validate_weights(profile, bounds=DEFAULT_WEIGHT_BOUNDS)
            for name, value in checked.items():
                lo, hi = DEFAULT_WEIGHT_BOUNDS[name]
                self.assertGreaterEqual(value, lo)
                self.assertLessEqual(value, hi)


class NormalizeRegimeTest(unittest.TestCase):
    def test_panic_wins_over_label_and_market(self) -> None:
        self.assertEqual(normalize_regime_key("Strong Bull", market_100=90, panic=True), "panic")

    def test_label_mapping(self) -> None:
        self.assertEqual(normalize_regime_key("Strong Bull"), "bull")
        self.assertEqual(normalize_regime_key("BEAR"), "bear")
        self.assertEqual(normalize_regime_key("SIDEWAYS"), "sideways")
        self.assertEqual(normalize_regime_key("NEUTRAL"), "sideways")
        self.assertEqual(normalize_regime_key("PANIC sell"), "panic")

    def test_market_boundaries_and_invalid(self) -> None:
        self.assertEqual(normalize_regime_key("", market_100=62), "bull")
        self.assertEqual(normalize_regime_key("", market_100=38), "bear")
        self.assertEqual(normalize_regime_key("", market_100=50), "sideways")
        self.assertEqual(normalize_regime_key("", market_100=None), "default")
        self.assertEqual(normalize_regime_key("", market_100=float("nan")), "default")


class BoundsValidationTest(unittest.TestCase):
    def test_bounds_reject_extreme_and_none_keeps_legacy(self) -> None:
        extreme = {k: 0.0 for k in DEFAULT_WEIGHTS}
        extreme["supply"] = 1.0
        validate_weights(extreme)  # bounds 없으면 기존처럼 합계만 맞으면 통과
        with self.assertRaises(WeightValidationError) as ctx:
            validate_weights(extreme, bounds=DEFAULT_WEIGHT_BOUNDS)
        self.assertIn("허용 범위", str(ctx.exception))
        low = dict(DEFAULT_WEIGHTS)
        low["supply"] = 0.20
        low["chart"] = 0.60
        with self.assertRaises(WeightValidationError):
            validate_weights(low, bounds=DEFAULT_WEIGHT_BOUNDS)


class IsolatedRegimeManagerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.settings = tmp / "settings.json"
        self.default = tmp / "settings-default.json"
        self.default.write_text(
            json.dumps(
                {
                    "total_score": {
                        "weights": DEFAULT_WEIGHTS,
                        "regime_weights_enabled": False,
                        "regime_weights": DEFAULT_REGIME_WEIGHT_PROFILES,
                        "weight_bounds_enabled": True,
                        "weight_bounds": {k: list(v) for k, v in DEFAULT_WEIGHT_BOUNDS.items()},
                    }
                }
            ),
            encoding="utf-8",
        )
        self.manager = WeightConfigManager.isolated(self.settings, self.default)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_disabled_returns_single_weights(self) -> None:
        weights, profile, _source = self.manager.get_for_regime("bull")
        self.assertEqual(profile, "default")
        self.assertEqual(weights, self.manager.get())

    def test_enabled_returns_regime_profile(self) -> None:
        self.settings.write_text(
            json.dumps({"total_score": {"weights": DEFAULT_WEIGHTS, "regime_weights_enabled": True}}),
            encoding="utf-8",
        )
        self.manager._checked = 0.0
        self.manager._weights = None
        weights, profile, source = self.manager.get_for_regime("bull")
        self.assertEqual(profile, "bull")
        self.assertAlmostEqual(weights["sector"], 0.10)
        self.assertTrue(source)

    def test_broken_profile_falls_back(self) -> None:
        self.settings.write_text(
            json.dumps(
                {
                    "total_score": {
                        "weights": DEFAULT_WEIGHTS,
                        "regime_weights_enabled": True,
                        "regime_weights": {"bull": {"supply": 0.9}},
                    }
                }
            ),
            encoding="utf-8",
        )
        self.manager._checked = 0.0
        self.manager._weights = None
        weights, profile, _source = self.manager.get_for_regime("bull")
        self.assertEqual(profile, "bull")
        self.assertAlmostEqual(sum(weights.values()), 1.0)
        self.assertAlmostEqual(weights["supply"], DEFAULT_REGIME_WEIGHT_PROFILES["bull"]["supply"])


class TotalScoreRegimeTest(unittest.TestCase):
    def test_disabled_matches_legacy_total(self) -> None:
        kw = dict(sector_100=60, market_100=70, liquidity=80, event_catalyst=70)
        legacy = calculate_total_score(80, 75, use_regime_weights=False, **kw)
        again = calculate_total_score(80, 75, use_regime_weights=False, **kw)
        self.assertEqual(legacy.total, again.total)
        self.assertEqual(legacy.regime_profile, "default")
        self.assertAlmostEqual(legacy.weighted, again.weighted)
        self.assertIn("가중 수급", legacy.weight_line)
        self.assertNotIn("프로필", legacy.weight_line)

    def test_bull_and_bear_scores_differ_when_forced(self) -> None:
        kw = dict(sector_100=90, market_100=40, liquidity=30, event_catalyst=80, use_regime_weights=True)
        bull = calculate_total_score(70, 70, regime_label="BULL", **kw)
        bear = calculate_total_score(70, 70, regime_label="BEAR", **kw)
        self.assertEqual(bull.regime_profile, "bull")
        self.assertEqual(bear.regime_profile, "bear")
        self.assertNotEqual(bull.weighted, bear.weighted)

    def test_missing_factors_redistribute_when_enabled(self) -> None:
        mgr = __import__("trading.weight_config", fromlist=["weight_manager"]).weight_manager()
        with mock.patch.object(mgr, "missing_factor_redistribute", return_value=True):
            br = calculate_total_score(
                80, 80, sector_100=50, market_100=50, liquidity=None, event_catalyst=None, use_regime_weights=False
            )
        self.assertTrue(br.missing_redistributed)
        self.assertEqual(br.redistributed_keys, ("liquidity", "event"))
        total_w = br.w_supply + br.w_chart + br.w_sector + br.w_market + br.w_liquidity + br.w_event
        self.assertTrue(math.isclose(total_w, 1.0, abs_tol=1e-9))
        self.assertEqual(br.w_liquidity, 0.0)
        self.assertEqual(br.w_event, 0.0)
        self.assertIn("재배분", br.profile_summary)


if __name__ == "__main__":
    unittest.main()
