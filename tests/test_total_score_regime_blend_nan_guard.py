"""종합점수 NaN 방어, 국면 가중치 보간, 결측 재배분 상한, shadow 점수."""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trading.total_score import _water_fill_missing, calculate_total_score
from trading.weight_config import (
    DEFAULT_REGIME_WEIGHT_PROFILES,
    DEFAULT_WEIGHT_BOUNDS,
    DEFAULT_WEIGHTS,
    WeightConfigManager,
)


class NanGuardTest(unittest.TestCase):
    def test_non_finite_inputs_become_neutral(self) -> None:
        result = calculate_total_score(
            float("nan"),
            float("inf"),
            sector_100=float("nan"),
            market_100=70,
            liquidity="bad",
            event_catalyst=60,
        )
        self.assertTrue(math.isfinite(result.total))
        self.assertEqual(result.chart_100, 50)
        self.assertEqual(result.supply_100, 50)
        self.assertEqual(result.sector_100, 50)
        self.assertEqual(result.liquidity_100, 50)
        self.assertEqual(set(result.sanitized_keys), {"chart", "supply", "sector", "liquidity"})
        self.assertTrue(any("비유한값 중립화" in reason for reason in result.reasons))


class BlendTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        default = tmp / "settings-default.json"
        default.write_text(
            json.dumps(
                {
                    "total_score": {
                        "weights": DEFAULT_WEIGHTS,
                        "regime_weights_enabled": True,
                        "regime_weight_blend_band": 4.0,
                        "regime_weight_bull_market_100": 62,
                        "regime_weight_bear_market_100": 38,
                        "regime_weights": DEFAULT_REGIME_WEIGHT_PROFILES,
                        "weight_bounds_enabled": True,
                        "weight_bounds": {k: list(v) for k, v in DEFAULT_WEIGHT_BOUNDS.items()},
                    }
                }
            ),
            encoding="utf-8",
        )
        self.manager = WeightConfigManager.isolated(tmp / "settings.json", default)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_transition_points_are_continuous_and_bounded(self) -> None:
        prev = None
        for market in (34, 38, 42, 50, 58, 62, 66):
            weights, _profile, _alpha = self.manager.get_blended_for_regime("", market_100=market)
            self.assertTrue(math.isclose(sum(weights.values()), 1.0, abs_tol=1e-9))
            for key, value in weights.items():
                lo, hi = DEFAULT_WEIGHT_BOUNDS[key]
                self.assertGreaterEqual(value + 1e-9, lo)
                self.assertLessEqual(value - 1e-9, hi)
            if prev is not None:
                jump = max(abs(weights[k] - prev[k]) for k in weights)
                self.assertLess(jump, 0.08)
            prev = weights
        mid, _profile, alpha = self.manager.get_blended_for_regime("", market_100=62)
        self.assertAlmostEqual(alpha, 0.5)
        bull = DEFAULT_REGIME_WEIGHT_PROFILES["bull"]
        side = DEFAULT_REGIME_WEIGHT_PROFILES["sideways"]
        self.assertAlmostEqual(mid["supply"], 0.5 * side["supply"] + 0.5 * bull["supply"])

    def test_explicit_label_and_panic_skip_blend(self) -> None:
        bear, profile, alpha = self.manager.get_blended_for_regime("BEAR", market_100=62)
        self.assertEqual(profile, "bear")
        self.assertIsNone(alpha)
        self.assertEqual(bear, DEFAULT_REGIME_WEIGHT_PROFILES["bear"])
        panic, profile, alpha = self.manager.get_blended_for_regime("", market_100=62, panic=True)
        self.assertEqual(profile, "panic")
        self.assertEqual(panic, DEFAULT_REGIME_WEIGHT_PROFILES["panic"])

    def test_zero_band_keeps_cliff(self) -> None:
        self.manager.get()
        self.manager._cfg["regime_weight_blend_band"] = 0.0
        with mock.patch.object(self.manager, "get", return_value=self.manager._weights):
            low, profile, _alpha = self.manager.get_blended_for_regime("", market_100=61.9)
            high, profile_high, _alpha = self.manager.get_blended_for_regime("", market_100=62.0)
        self.assertEqual(profile, "sideways")
        self.assertEqual(profile_high, "bull")
        self.assertEqual(low, DEFAULT_REGIME_WEIGHT_PROFILES["sideways"])
        self.assertEqual(high, DEFAULT_REGIME_WEIGHT_PROFILES["bull"])


class RedistributeAndShadowTest(unittest.TestCase):
    def test_redistribute_respects_supply_cap(self) -> None:
        with mock.patch("trading.total_score.weight_manager") as factory:
            manager = factory.return_value
            manager.missing_factor_redistribute.return_value = True
            manager.regime_weights_enabled.return_value = False
            manager.source = "test"
            manager._active_bounds_locked.return_value = DEFAULT_WEIGHT_BOUNDS
            manager.get_blended_for_regime.return_value = (dict(DEFAULT_WEIGHTS), "sideways", 0.0)
            with mock.patch("trading.total_score.current_weights", return_value=dict(DEFAULT_WEIGHTS)):
                result = calculate_total_score(80, 80, market_100=50, sector_100=50, liquidity=None, event_catalyst=None)
        self.assertTrue(result.missing_redistributed)
        applied = result.w_chart + result.w_supply + result.w_sector + result.w_market + result.w_liquidity + result.w_event
        self.assertLessEqual(result.w_supply, 0.70 + 1e-6)
        self.assertEqual(result.w_liquidity, 0.0)
        self.assertEqual(result.w_event, 0.0)
        self.assertTrue(math.isclose(applied, 1.0, abs_tol=1e-6))

    def test_redistribute_rolls_back_when_caps_block_pool(self) -> None:
        tight = {k: (0.0, DEFAULT_WEIGHTS[k]) for k in DEFAULT_WEIGHTS}
        filled = _water_fill_missing(dict(DEFAULT_WEIGHTS), ["liquidity", "event"], tight)
        self.assertIsNone(filled)

    def test_shadow_delta_and_error_isolation(self) -> None:
        result = calculate_total_score(80, 70, market_100=30, sector_100=50, liquidity=50, event_catalyst=50)
        self.assertIsNotNone(result.shadow_regime_total)
        self.assertIsNotNone(result.shadow_delta)
        self.assertEqual(result.shadow_delta, round(result.shadow_regime_total - result.total, 2))
        with mock.patch(
            "trading.weight_config.WeightConfigManager.get_blended_for_regime",
            side_effect=RuntimeError("shadow boom"),
        ):
            safe = calculate_total_score(80, 70, market_100=30, sector_100=50, liquidity=50, event_catalyst=50)
        self.assertEqual(safe.total, result.total)
        self.assertIsNone(safe.shadow_delta)


if __name__ == "__main__":
    unittest.main()
