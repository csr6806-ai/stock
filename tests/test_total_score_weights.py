"""종합 점수 가중치(합계 1.0)·유동성 항목 반영 검증.  python -m unittest tests.test_total_score_weights"""

import math
import unittest

from trading import total_score as ts
from trading.liquidity_score import pace_points, score_liquidity, spread_points, strength_points, value_points


class WeightSumTest(unittest.TestCase):
    def test_default_weights_sum_to_one(self) -> None:
        self.assertTrue(math.isclose(sum(ts.DEFAULT_WEIGHTS.values()), 1.0, abs_tol=1e-9))

    def test_active_weights_sum_to_one(self) -> None:
        total = ts.W_SUPPLY + ts.W_CHART + ts.W_SECTOR + ts.W_MARKET + ts.W_LIQUIDITY + ts.W_EVENT
        self.assertTrue(math.isclose(total, 1.0, abs_tol=1e-9))
        self.assertEqual(set(ts.WEIGHTS), set(ts.DEFAULT_WEIGHTS))

    def test_requested_ratio(self) -> None:
        self.assertEqual(
            ts.DEFAULT_WEIGHTS,
            {"supply": 0.55, "chart": 0.25, "sector": 0.05, "market": 0.05, "liquidity": 0.05, "event": 0.05},
        )

    def test_aux_group_is_twenty_percent(self) -> None:
        br = ts.calculate_total_score(80, 80, sector_100=60, market_100=40, liquidity=90, event_catalyst=70)
        self.assertAlmostEqual(br.aux_weight, 0.20)
        self.assertEqual(br.aux_100, round((60 + 40 + 90 + 70) / 4))
        self.assertAlmostEqual(br.weighted, 80 * 0.55 + 80 * 0.25 + br.aux_points)

    def test_validate_rejects_bad_sum(self) -> None:
        bad = {**ts.DEFAULT_WEIGHTS, "supply": 0.60}
        with self.assertRaises(ValueError):
            ts.validate_weights(bad)

    def test_validate_rejects_missing_or_extra_key(self) -> None:
        missing = {k: v for k, v in ts.DEFAULT_WEIGHTS.items() if k != "event"}
        with self.assertRaises(ValueError):
            ts.validate_weights(missing)
        with self.assertRaises(ValueError):
            ts.validate_weights({**ts.DEFAULT_WEIGHTS, "news": 0.0})

    def test_validate_rejects_out_of_range(self) -> None:
        with self.assertRaises(ValueError):
            ts.validate_weights({**ts.DEFAULT_WEIGHTS, "supply": 1.10, "chart": -0.30})

    def test_guard_redistribution_keeps_sum(self) -> None:
        br = ts.calculate_total_score(30, 30, sector_adj=15, liquidity=80)
        self.assertTrue(br.guard_applied)
        total_w = br.w_supply + br.w_chart + br.w_sector + br.w_market + br.w_liquidity + br.w_event
        self.assertTrue(math.isclose(total_w, 1.0, abs_tol=1e-9))


class TotalScoreFormulaTest(unittest.TestCase):
    def test_all_max_is_100(self) -> None:
        br = ts.calculate_total_score(100, 100, sector_100=100, market_100=100, liquidity=100, event_catalyst=100)
        self.assertEqual(br.total, 100)

    def test_missing_liquidity_is_neutral(self) -> None:
        br = ts.calculate_total_score(80, 80, sector_100=50, market_100=50, liquidity=None)
        self.assertEqual(br.liquidity_100, ts.NEUTRAL_100)

    def test_liquidity_moves_total_by_its_weight(self) -> None:
        kw = dict(sector_100=50, market_100=50)
        high = ts.calculate_total_score(80, 80, liquidity=100, **kw)
        low = ts.calculate_total_score(80, 80, liquidity=0, **kw)
        self.assertAlmostEqual(high.weighted - low.weighted, 100 * ts.W_LIQUIDITY)


class LiquidityPointsTest(unittest.TestCase):
    def test_component_points(self) -> None:
        self.assertEqual(value_points(5000, 5000), 50)
        self.assertEqual(value_points(50000, 5000), 100)
        self.assertEqual(value_points(500, 5000), 0)
        self.assertEqual(pace_points(1.0), 50)
        self.assertEqual(pace_points(4.0), 100)
        self.assertEqual(strength_points(100), 50)
        self.assertEqual(strength_points(140), 100)
        self.assertEqual(spread_points(1), 100)
        self.assertEqual(spread_points(7), 0)

    def test_no_data_is_neutral(self) -> None:
        self.assertEqual(score_liquidity(None, floor_mil=5000).total, 50)

    def test_live_only_components_renormalized(self) -> None:
        out = score_liquidity(None, floor_mil=5000, strength_values=[140.0], spread_ticks=1)
        self.assertEqual(out.total, 100)


if __name__ == "__main__":
    unittest.main()
